"""Tool: create_search_campaign_tree — a whole Search campaign, checked and created in one request.

One call carries one tree: a new campaign (with its budget, targeting and negatives), its ad groups,
their responsive search ads and keywords. Alternatively the root is an existing campaign (new ad
groups beneath it) or an existing ad group (new ads and keywords beneath it).

The tree is sent as **one** ``GoogleAdsService.mutate`` with temporary (negative-id) resource names
and ``partial_failure=false``, so Google validates the entire tree together and applies it all or
not at all. ``validate_only`` defaults to **true**: a create is checked unless the caller says
otherwise. A new campaign is created PAUSED unless ``status: "ENABLED"`` is passed explicitly, with
everything beneath it enabled, so one campaign-level change makes it live.

Results are JSON, never an error, for anything Google or this tool refuses — ``status: "invalid"``
with one entry per refused entity path — because the caller stages from them. ``status:
"unknown"`` means the request may have reached Google and no answer came back: it is never retried.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections import Counter
from typing import Any

from google.ads.googleads.errors import GoogleAdsException
from google.api_core import exceptions as api_exceptions
from mcp.types import TextContent, Tool

from ._errors import google_ads_error_message
from ._limits import max_budget_micros, max_cpc_bid_micros

logger = logging.getLogger(__name__)

NAME = "create_search_campaign_tree"

MATCH_TYPES = ("EXACT", "PHRASE", "BROAD")
NETWORKS = ("SEARCH", "SEARCH_AND_PARTNERS")
STATUSES = ("ENABLED", "PAUSED")
BIDDING_STRATEGIES = (
    "MANUAL_CPC",
    "MAXIMIZE_CONVERSIONS",
    "MAXIMIZE_CONVERSION_VALUE",
    "TARGET_SPEND",
)
EU_VALUES = (
    "CONTAINS_EU_POLITICAL_ADVERTISING",
    "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
)
ROOTS = ("campaign", "existing_campaign_id", "existing_ad_group_id")

HEADLINES = (3, 15, 30)  # min count, max count, max chars
DESCRIPTIONS = (2, 4, 90)
PATH_CHARS = 15
KEYWORD_CHARS = 80
KEYWORD_WORDS = 10

_KEYWORD = {
    "type": "object",
    "properties": {
        "text": {
            "type": "string",
            "description": f"Keyword text (max {KEYWORD_CHARS} chars / {KEYWORD_WORDS} words).",
        },
        "match_type": {"type": "string", "enum": list(MATCH_TYPES)},
        "cpc_bid_micros": {
            "type": "integer",
            "description": "Optional keyword max CPC, micros.",
        },
    },
    "required": ["text", "match_type"],
}
_NEGATIVE = {
    "type": "object",
    "properties": {
        "text": {"type": "string"},
        "match_type": {"type": "string", "enum": list(MATCH_TYPES)},
    },
    "required": ["text", "match_type"],
}
_TEXT_ASSET = {
    "anyOf": [
        {"type": "string"},
        {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "pinned_field": {"type": "string"},
            },
            "required": ["text"],
        },
    ]
}
_AD = {
    "type": "object",
    "description": "Responsive search ad.",
    "properties": {
        "headlines": {
            "type": "array",
            "items": _TEXT_ASSET,
            "description": "3-15, max 30 chars each.",
        },
        "descriptions": {
            "type": "array",
            "items": _TEXT_ASSET,
            "description": "2-4, max 90 chars each.",
        },
        "final_url": {"type": "string"},
        "path1": {
            "type": "string",
            "description": f"Display path, max {PATH_CHARS} chars.",
        },
        "path2": {
            "type": "string",
            "description": f"Display path, max {PATH_CHARS} chars.",
        },
    },
    "required": ["headlines", "descriptions", "final_url"],
}
_AD_GROUP = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "cpc_bid_micros": {
            "type": "integer",
            "description": "Default max CPC, micros.",
        },
        "status": {
            "type": "string",
            "enum": list(STATUSES),
            "description": "Default ENABLED.",
        },
        "ads": {"type": "array", "items": _AD},
        "keywords": {"type": "array", "items": _KEYWORD},
        "negative_keywords": {"type": "array", "items": _NEGATIVE},
    },
    "required": ["name"],
}

TOOL = Tool(
    name=NAME,
    description=(
        "Create a Google Ads Search campaign tree in ONE atomic request: a new campaign (budget, "
        "bidding, network, locations, languages, negatives) with its ad groups, responsive search ads "
        "and keywords; or new ad groups under existing_campaign_id; or new ads/keywords under "
        "existing_ad_group_id. validate_only defaults to TRUE (Google checks the whole tree, nothing "
        "is created). A new campaign is created PAUSED unless status ENABLED is passed. Refusals come "
        "back as status 'invalid' with one entry per entity path; status 'unknown' means the request "
        "may have been applied and must not be retried — look the campaign up first."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "customer_id": {"type": "string", "description": "Customer ID, no dashes."},
            "validate_only": {"type": "boolean", "default": True},
            "campaign": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "daily_budget_micros": {"type": "integer"},
                    "bidding_strategy": {
                        "type": "string",
                        "enum": list(BIDDING_STRATEGIES),
                    },
                    "target_cpa_micros": {"type": "integer"},
                    "target_roas": {"type": "number"},
                    "cpc_bid_ceiling_micros": {"type": "integer"},
                    "network": {"type": "string", "enum": list(NETWORKS)},
                    "locations": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Geo target constant ids.",
                    },
                    "languages": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Language constant ids.",
                    },
                    "start_date": {"type": "string"},
                    "end_date": {"type": "string"},
                    "contains_eu_political_advertising": {
                        "type": "string",
                        "enum": list(EU_VALUES),
                    },
                    "status": {
                        "type": "string",
                        "enum": list(STATUSES),
                        "description": "Default PAUSED.",
                    },
                    "negative_keywords": {"type": "array", "items": _NEGATIVE},
                },
                "required": [
                    "name",
                    "daily_budget_micros",
                    "bidding_strategy",
                    "contains_eu_political_advertising",
                ],
            },
            "existing_campaign_id": {"type": "string"},
            "existing_ad_group_id": {"type": "string"},
            "ad_groups": {"type": "array", "items": _AD_GROUP},
            "ads": {
                "type": "array",
                "items": _AD,
                "description": "Only with existing_ad_group_id.",
            },
            "keywords": {
                "type": "array",
                "items": _KEYWORD,
                "description": "Only with existing_ad_group_id.",
            },
            "negative_keywords": {
                "type": "array",
                "items": _NEGATIVE,
                "description": "Only with existing_ad_group_id.",
            },
        },
        "required": ["customer_id"],
    },
)


def asset_text(asset: Any) -> str:
    """A headline or description may be a string or ``{"text", "pinned_field"}``."""
    return str(asset.get("text", "")) if isinstance(asset, dict) else str(asset)


def root_of(arguments: dict[str, Any]) -> str | None:
    present = [root for root in ROOTS if arguments.get(root)]
    return present[0] if len(present) == 1 else None


class _Problems:
    def __init__(self) -> None:
        self.entries: list[dict[str, str]] = []

    def add(self, path: str, reason: str) -> None:
        self.entries.append({"path": path, "reason": reason})


def _micros(
    problems: _Problems, path: str, value: Any, ceiling: int, *, required: bool = False
) -> None:
    if value is None:
        if required:
            problems.add(path, "is required")
        return
    try:
        micros = int(value)
    except (TypeError, ValueError):
        problems.add(path, f"must be a whole number of micros, got {value!r}")
        return
    if micros <= 0:
        problems.add(path, "must be greater than zero")
    elif micros > ceiling:
        problems.add(
            path,
            f"{micros} exceeds the safety ceiling {ceiling} (~{ceiling // 1_000_000:,} in account currency)",
        )


def _keyword(problems: _Problems, path: str, keyword: Any, *, bid: bool) -> None:
    if not isinstance(keyword, dict):
        problems.add(path, "must be an object with text and match_type")
        return
    text = str(keyword.get("text") or "").strip()
    if not text:
        problems.add(f"{path}.text", "is required")
    elif len(text) > KEYWORD_CHARS or len(text.split()) > KEYWORD_WORDS:
        problems.add(
            f"{path}.text",
            f"must be at most {KEYWORD_CHARS} characters and {KEYWORD_WORDS} words",
        )
    if str(keyword.get("match_type") or "").upper() not in MATCH_TYPES:
        problems.add(f"{path}.match_type", f"must be one of {list(MATCH_TYPES)}")
    if bid:
        _micros(
            problems,
            f"{path}.cpc_bid_micros",
            keyword.get("cpc_bid_micros"),
            max_cpc_bid_micros(),
        )


def _text_assets(
    problems: _Problems, path: str, assets: Any, limits: tuple[int, int, int], noun: str
) -> None:
    low, high, chars = limits
    if not isinstance(assets, list) or not low <= len(assets) <= high:
        problems.add(path, f"needs {low}-{high} {noun}")
        return
    for index, asset in enumerate(assets):
        text = asset_text(asset).strip()
        if not text or len(text) > chars:
            problems.add(f"{path}[{index}]", f"must be 1-{chars} characters")


def _ad(problems: _Problems, path: str, ad: Any) -> None:
    if not isinstance(ad, dict):
        problems.add(path, "must be an object")
        return
    _text_assets(
        problems, f"{path}.headlines", ad.get("headlines"), HEADLINES, "headlines"
    )
    _text_assets(
        problems,
        f"{path}.descriptions",
        ad.get("descriptions"),
        DESCRIPTIONS,
        "descriptions",
    )
    if not str(ad.get("final_url") or "").strip():
        problems.add(f"{path}.final_url", "is required")
    for key in ("path1", "path2"):
        if ad.get(key) is not None and len(str(ad[key])) > PATH_CHARS:
            problems.add(f"{path}.{key}", f"must be at most {PATH_CHARS} characters")


def _children(problems: _Problems, prefix: str, node: dict[str, Any]) -> None:
    for index, ad in enumerate(node.get("ads") or []):
        _ad(problems, f"{prefix}ads[{index}]", ad)
    for index, keyword in enumerate(node.get("keywords") or []):
        _keyword(problems, f"{prefix}keywords[{index}]", keyword, bid=True)
    for index, keyword in enumerate(node.get("negative_keywords") or []):
        _keyword(problems, f"{prefix}negative_keywords[{index}]", keyword, bid=False)


def _ad_groups(problems: _Problems, ad_groups: Any) -> None:
    if not isinstance(ad_groups, list) or not ad_groups:
        problems.add("ad_groups", "needs at least one ad group")
        return
    names = Counter(
        str(group.get("name") or "").strip().lower()
        for group in ad_groups
        if isinstance(group, dict)
    )
    for index, group in enumerate(ad_groups):
        path = f"ad_groups[{index}]"
        if not isinstance(group, dict):
            problems.add(path, "must be an object")
            continue
        name = str(group.get("name") or "").strip()
        if not name:
            problems.add(f"{path}.name", "is required")
        elif names[name.lower()] > 1:
            problems.add(
                f"{path}.name",
                f"duplicates another ad group named {name!r} in this tree",
            )
        _micros(
            problems,
            f"{path}.cpc_bid_micros",
            group.get("cpc_bid_micros"),
            max_cpc_bid_micros(),
        )
        if (
            group.get("status") is not None
            and str(group["status"]).upper() not in STATUSES
        ):
            problems.add(f"{path}.status", f"must be one of {list(STATUSES)}")
        _children(problems, f"{path}.", group)


def _campaign(problems: _Problems, campaign: dict[str, Any]) -> None:
    if not str(campaign.get("name") or "").strip():
        problems.add("campaign.name", "is required")
    _micros(
        problems,
        "campaign.daily_budget_micros",
        campaign.get("daily_budget_micros"),
        max_budget_micros(),
        required=True,
    )
    strategy = str(campaign.get("bidding_strategy") or "").upper()
    if strategy not in BIDDING_STRATEGIES:
        problems.add(
            "campaign.bidding_strategy", f"must be one of {list(BIDDING_STRATEGIES)}"
        )
    if campaign.get("target_cpa_micros") is not None:
        if strategy != "MAXIMIZE_CONVERSIONS":
            problems.add(
                "campaign.target_cpa_micros", "is only valid with MAXIMIZE_CONVERSIONS"
            )
        else:
            _micros(
                problems,
                "campaign.target_cpa_micros",
                campaign["target_cpa_micros"],
                max_budget_micros(),
            )
    if (
        campaign.get("target_roas") is not None
        and strategy != "MAXIMIZE_CONVERSION_VALUE"
    ):
        problems.add(
            "campaign.target_roas", "is only valid with MAXIMIZE_CONVERSION_VALUE"
        )
    if campaign.get("cpc_bid_ceiling_micros") is not None:
        if strategy != "TARGET_SPEND":
            problems.add(
                "campaign.cpc_bid_ceiling_micros", "is only valid with TARGET_SPEND"
            )
        else:
            _micros(
                problems,
                "campaign.cpc_bid_ceiling_micros",
                campaign["cpc_bid_ceiling_micros"],
                max_cpc_bid_micros(),
            )
    if str(campaign.get("network") or "SEARCH").upper() not in NETWORKS:
        problems.add("campaign.network", f"must be one of {list(NETWORKS)}")
    if (
        str(campaign.get("contains_eu_political_advertising") or "").upper()
        not in EU_VALUES
    ):
        problems.add(
            "campaign.contains_eu_political_advertising",
            f"is required: one of {list(EU_VALUES)}",
        )
    if (
        campaign.get("status") is not None
        and str(campaign["status"]).upper() not in STATUSES
    ):
        problems.add("campaign.status", f"must be one of {list(STATUSES)}")
    for index, keyword in enumerate(campaign.get("negative_keywords") or []):
        _keyword(problems, f"campaign.negative_keywords[{index}]", keyword, bid=False)


def validate_tree(arguments: dict[str, Any]) -> list[dict[str, str]]:
    """Every problem this tool can see without calling Google, one entry per entity path."""
    problems = _Problems()
    if not str(arguments.get("customer_id") or "").replace("-", "").isdigit():
        problems.add("customer_id", "must be the numeric customer id")
    root = root_of(arguments)
    if root is None:
        problems.add("root", f"pass exactly one of {list(ROOTS)}")
        return problems.entries
    if root == "existing_ad_group_id":
        if arguments.get("ad_groups") is not None:
            problems.add(
                "ad_groups",
                "is not allowed under existing_ad_group_id; pass ads and keywords at the top level",
            )
        if not (
            arguments.get("ads")
            or arguments.get("keywords")
            or arguments.get("negative_keywords")
        ):
            problems.add(
                "root",
                "existing_ad_group_id needs at least one ad, keyword or negative keyword",
            )
        _children(problems, "", arguments)
        return problems.entries
    for key in ("ads", "keywords", "negative_keywords"):
        if arguments.get(key):
            problems.add(
                key,
                "is only allowed with existing_ad_group_id; put it inside a campaign or ad group",
            )
    if root == "campaign":
        campaign = arguments.get("campaign")
        if not isinstance(campaign, dict):
            problems.add("campaign", "must be an object")
            return problems.entries
        _campaign(problems, campaign)
    _ad_groups(problems, arguments.get("ad_groups"))
    return problems.entries


# ── Operations ──────────────────────────────────────────────────────────────────────────────


class _Builder:
    """Accumulates MutateOperations in dependency order, one entity path per operation."""

    def __init__(self, client: Any, customer_id: str) -> None:
        self.client = client
        self.customer_id = customer_id
        self.service = client.get_service("GoogleAdsService")
        self.enums = client.enums
        self.operations: list[Any] = []
        self.paths: list[str] = []
        self._next_temp = -1

    def temp_id(self) -> str:
        value = self._next_temp
        self._next_temp -= 1
        return str(value)

    def add(self, path: str, field: str) -> Any:
        operation = self.client.get_type("MutateOperation")
        self.operations.append(operation)
        self.paths.append(path)
        return getattr(operation, field).create

    def keyword(self, entity: Any, keyword: dict[str, Any]) -> None:
        entity.keyword.text = str(keyword["text"]).strip()
        entity.keyword.match_type = self.enums.KeywordMatchTypeEnum[
            str(keyword["match_type"]).upper()
        ]


def _set_bidding(builder: _Builder, campaign: Any, spec: dict[str, Any]) -> None:
    strategy = str(spec["bidding_strategy"]).upper()
    if strategy == "MANUAL_CPC":
        campaign.manual_cpc.enhanced_cpc_enabled = False
    elif strategy == "MAXIMIZE_CONVERSIONS":
        builder.client.copy_from(
            campaign.maximize_conversions,
            builder.client.get_type("MaximizeConversions"),
        )
        if spec.get("target_cpa_micros") is not None:
            campaign.maximize_conversions.target_cpa_micros = int(
                spec["target_cpa_micros"]
            )
    elif strategy == "MAXIMIZE_CONVERSION_VALUE":
        builder.client.copy_from(
            campaign.maximize_conversion_value,
            builder.client.get_type("MaximizeConversionValue"),
        )
        if spec.get("target_roas") is not None:
            campaign.maximize_conversion_value.target_roas = float(spec["target_roas"])
    elif strategy == "TARGET_SPEND":
        builder.client.copy_from(
            campaign.target_spend, builder.client.get_type("TargetSpend")
        )
        if spec.get("cpc_bid_ceiling_micros") is not None:
            campaign.target_spend.cpc_bid_ceiling_micros = int(
                spec["cpc_bid_ceiling_micros"]
            )


def _date_time(value: Any, *, end: bool) -> str:
    """Google Ads v24 takes campaign dates as ``YYYY-MM-DD HH:MM:SS`` in the account's time zone."""
    day = str(value).strip().replace("/", "-")
    if len(day) == 8 and day.isdigit():
        day = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    return f"{day} {'23:59:59' if end else '00:00:00'}"


def _add_campaign(builder: _Builder, spec: dict[str, Any]) -> str:
    budget = builder.add("campaign.budget", "campaign_budget_operation")
    budget.resource_name = builder.service.campaign_budget_path(
        builder.customer_id, builder.temp_id()
    )
    # Budget names are unique per account, and a removed campaign's budget is not removed with it,
    # so relaunching a former name would collide on a name the user never chose.
    budget.name = f"{str(spec['name']).strip()} budget {uuid.uuid4().hex[:8]}"
    budget.amount_micros = int(spec["daily_budget_micros"])
    budget.delivery_method = builder.enums.BudgetDeliveryMethodEnum.STANDARD
    budget.explicitly_shared = False

    campaign = builder.add("campaign", "campaign_operation")
    campaign.resource_name = builder.service.campaign_path(
        builder.customer_id, builder.temp_id()
    )
    campaign.name = str(spec["name"]).strip()
    campaign.campaign_budget = budget.resource_name
    campaign.advertising_channel_type = builder.enums.AdvertisingChannelTypeEnum.SEARCH
    # Created paused unless the caller explicitly asked for it live (ADR 0002 in clio-idx).
    campaign.status = builder.enums.CampaignStatusEnum[
        str(spec.get("status") or "PAUSED").upper()
    ]
    partners = str(spec.get("network") or "SEARCH").upper() == "SEARCH_AND_PARTNERS"
    campaign.network_settings.target_google_search = True
    campaign.network_settings.target_search_network = partners
    campaign.network_settings.target_content_network = False
    campaign.network_settings.target_partner_search_network = False
    campaign.contains_eu_political_advertising = (
        builder.enums.EuPoliticalAdvertisingStatusEnum[
            str(spec["contains_eu_political_advertising"]).upper()
        ]
    )
    _set_bidding(builder, campaign, spec)
    if spec.get("start_date"):
        campaign.start_date_time = _date_time(spec["start_date"], end=False)
    if spec.get("end_date"):
        campaign.end_date_time = _date_time(spec["end_date"], end=True)

    for index, geo in enumerate(spec.get("locations") or []):
        criterion = builder.add(
            f"campaign.locations[{index}]", "campaign_criterion_operation"
        )
        criterion.campaign = campaign.resource_name
        criterion.location.geo_target_constant = (
            builder.service.geo_target_constant_path(str(geo).split("/")[-1])
        )
    for index, language in enumerate(spec.get("languages") or []):
        criterion = builder.add(
            f"campaign.languages[{index}]", "campaign_criterion_operation"
        )
        criterion.campaign = campaign.resource_name
        criterion.language.language_constant = builder.service.language_constant_path(
            str(language).split("/")[-1]
        )
    for index, negative in enumerate(spec.get("negative_keywords") or []):
        criterion = builder.add(
            f"campaign.negative_keywords[{index}]", "campaign_criterion_operation"
        )
        criterion.campaign = campaign.resource_name
        criterion.negative = True
        builder.keyword(criterion, negative)
    return campaign.resource_name


def _add_ad(builder: _Builder, path: str, ad_group: str, spec: dict[str, Any]) -> None:
    entity = builder.add(path, "ad_group_ad_operation")
    entity.ad_group = ad_group
    entity.status = builder.enums.AdGroupAdStatusEnum.ENABLED
    entity.ad.final_urls.append(str(spec["final_url"]).strip())
    rsa = entity.ad.responsive_search_ad
    for field, assets in (
        ("headlines", spec["headlines"]),
        ("descriptions", spec["descriptions"]),
    ):
        for asset in assets:
            text_asset = builder.client.get_type("AdTextAsset")
            text_asset.text = asset_text(asset).strip()
            if isinstance(asset, dict) and asset.get("pinned_field"):
                text_asset.pinned_field = builder.enums.ServedAssetFieldTypeEnum[
                    str(asset["pinned_field"]).upper()
                ]
            getattr(rsa, field).append(text_asset)
    for key in ("path1", "path2"):
        if spec.get(key):
            setattr(rsa, key, str(spec[key]).strip())


def _add_ad_group_children(
    builder: _Builder, prefix: str, ad_group: str, node: dict[str, Any]
) -> None:
    for index, ad in enumerate(node.get("ads") or []):
        _add_ad(builder, f"{prefix}ads[{index}]", ad_group, ad)
    for index, keyword in enumerate(node.get("keywords") or []):
        criterion = builder.add(
            f"{prefix}keywords[{index}]", "ad_group_criterion_operation"
        )
        criterion.ad_group = ad_group
        criterion.status = builder.enums.AdGroupCriterionStatusEnum.ENABLED
        builder.keyword(criterion, keyword)
        if keyword.get("cpc_bid_micros") is not None:
            criterion.cpc_bid_micros = int(keyword["cpc_bid_micros"])
    for index, negative in enumerate(node.get("negative_keywords") or []):
        criterion = builder.add(
            f"{prefix}negative_keywords[{index}]", "ad_group_criterion_operation"
        )
        criterion.ad_group = ad_group
        criterion.negative = True
        builder.keyword(criterion, negative)


def _add_ad_groups(
    builder: _Builder, campaign: str, ad_groups: list[dict[str, Any]]
) -> None:
    for index, spec in enumerate(ad_groups):
        path = f"ad_groups[{index}]"
        group = builder.add(path, "ad_group_operation")
        group.resource_name = builder.service.ad_group_path(
            builder.customer_id, builder.temp_id()
        )
        group.name = str(spec["name"]).strip()
        group.campaign = campaign
        group.type_ = builder.enums.AdGroupTypeEnum.SEARCH_STANDARD
        group.status = builder.enums.AdGroupStatusEnum[
            str(spec.get("status") or "ENABLED").upper()
        ]
        if spec.get("cpc_bid_micros") is not None:
            group.cpc_bid_micros = int(spec["cpc_bid_micros"])
        _add_ad_group_children(builder, f"{path}.", group.resource_name, spec)


def build_operations(
    client: Any, customer_id: str, tree: dict[str, Any]
) -> tuple[list[Any], list[str]]:
    """The tree as MutateOperations, parents before children, and each operation's entity path.

    Call only on a tree ``validate_tree`` accepted.
    """
    builder = _Builder(client, customer_id)
    root = root_of(tree)
    if root == "existing_ad_group_id":
        ad_group = builder.service.ad_group_path(
            customer_id, str(tree["existing_ad_group_id"]).split("/")[-1]
        )
        _add_ad_group_children(builder, "", ad_group, tree)
    else:
        if root == "campaign":
            campaign = _add_campaign(builder, tree["campaign"])
        else:
            campaign = builder.service.campaign_path(
                customer_id, str(tree["existing_campaign_id"]).split("/")[-1]
            )
        _add_ad_groups(builder, campaign, tree.get("ad_groups") or [])
    return builder.operations, builder.paths


# ── Sending ─────────────────────────────────────────────────────────────────────────────────

#: A request that may have reached Google and got no answer. Retrying one could create the tree twice.
_NO_ANSWER = (
    api_exceptions.DeadlineExceeded,
    api_exceptions.ServiceUnavailable,
    api_exceptions.Aborted,
    api_exceptions.InternalServerError,
    api_exceptions.Unknown,
    api_exceptions.Cancelled,
)

_KINDS = {
    "campaign": "campaign",
    "budget": "campaign_budget",
    "locations": "location",
    "languages": "language",
    "negative_keywords": "negative_keyword",
    "keywords": "keyword",
    "ads": "ad",
    "ad_groups": "ad_group",
}


def kind_of(path: str) -> str:
    """``ad_groups[0].ads[1]`` → ``ad``: the last segment names what the entity is."""
    last = path.rsplit(".", 1)[-1].split("[", 1)[0]
    return _KINDS.get(last, last)


def _payload(**fields: Any) -> list[TextContent]:
    return [TextContent(type="text", text=json.dumps(fields))]


def _located(exc: GoogleAdsException, paths: list[str]) -> list[dict[str, str]] | None:
    """Each Google error on its entity path, or None when an error names no operation."""
    located: list[dict[str, str]] = []
    for error in getattr(getattr(exc, "failure", None), "errors", []) or []:
        elements = (
            getattr(getattr(error, "location", None), "field_path_elements", None) or []
        )
        index = next(
            (
                getattr(e, "index", None)
                for e in elements
                if getattr(e, "field_name", "") == "mutate_operations"
            ),
            None,
        )
        if index is None or not 0 <= int(index) < len(paths):
            return None
        located.append(
            {
                "path": paths[int(index)],
                "reason": str(getattr(error, "message", "") or "Refused."),
            }
        )
    return located or None


def _created(responses: Any, paths: list[str]) -> list[dict[str, str]]:
    """Each entity's new id. Google has already applied the tree here, so this never raises:
    an answer it cannot read still reports the tree as created, with the ids left blank."""
    try:
        responses = list(responses)
    except TypeError:
        responses = []
    created: list[dict[str, str]] = []
    for index, path in enumerate(paths):
        resource_name = ""
        try:
            response = responses[index]
            field = type(response).pb(response).WhichOneof("response")
            resource_name = (
                str(getattr(getattr(response, field), "resource_name", "") or "")
                if field
                else ""
            )
        except Exception:
            logger.warning(
                "create_search_campaign_tree: could not read the id for %s",
                path,
                exc_info=True,
            )
        entity_id = (
            resource_name.rsplit("/", 1)[-1].split("~")[-1] if resource_name else ""
        )
        created.append(
            {
                "path": path,
                "kind": kind_of(path),
                "id": entity_id,
                "resource_name": resource_name,
            }
        )
    return created


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    customer_id = str(arguments.get("customer_id", "")).replace("-", "")
    validate_only = arguments.get("validate_only", True) is not False
    problems = validate_tree(arguments)
    if problems:
        return _payload(status="invalid", validate_only=validate_only, invalid=problems)

    operations, paths = build_operations(client, customer_id, arguments)
    request = client.get_type("MutateGoogleAdsRequest")
    request.customer_id = customer_id
    request.mutate_operations.extend(operations)
    request.partial_failure = False
    request.validate_only = validate_only
    service = client.get_service("GoogleAdsService")
    try:
        # retry=None: the SDK's own retry would resend a create that may already have been applied.
        response = service.mutate(request=request, retry=None)
    except GoogleAdsException as exc:
        located = _located(exc, paths)
        if located is None:
            raise RuntimeError(google_ads_error_message(exc)) from exc
        return _payload(status="invalid", validate_only=validate_only, invalid=located)
    except _NO_ANSWER as exc:
        if validate_only:
            raise RuntimeError(
                f"Google Ads did not answer the validation request: {exc}"
            ) from exc
        logger.warning(
            "create_search_campaign_tree: no answer after send for customer %s",
            customer_id,
        )
        return _payload(
            status="unknown",
            validate_only=False,
            message=(
                "Google Ads did not answer, so the campaign tree may or may not have been created. "
                "Do not send it again: look the campaign up by name first."
            ),
        )

    if validate_only:
        return _payload(
            status="valid",
            validate_only=True,
            entities=[{"path": p, "kind": kind_of(p)} for p in paths],
        )
    return _payload(
        status="created",
        validate_only=False,
        created=_created(response.mutate_operation_responses, paths),
    )
