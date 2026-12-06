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

from collections import Counter
from typing import Any

from mcp.types import Tool

from ._limits import max_budget_micros, max_cpc_bid_micros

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
