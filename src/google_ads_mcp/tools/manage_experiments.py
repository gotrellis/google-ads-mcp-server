"""Tool: manage_experiments — campaign experiments: create, schedule, end, promote, graduate.

CREATE makes the experiment, its original (control) arm and its test arm; Google then makes a test copy of the
campaign, and the changes asked for are applied to that copy, with the campaign tool's own keys (``manage_campaigns``
builds them, so there is one definition). SCHEDULE starts it. Google runs schedule, end, promote and graduate in the
background, so the answer can't confirm the result at once; the errors Google reports so far are read back in words,
and the experiment's status is read later with search.
"""

from __future__ import annotations

import json
from typing import Any

from google.ads.googleads.v26.enums.types.asset_field_type import AssetFieldTypeEnum
from google.ads.googleads.v26.enums.types.experiment_metric import ExperimentMetricEnum
from google.ads.googleads.v26.enums.types.experiment_metric_direction import ExperimentMetricDirectionEnum
from google.ads.googleads.v26.enums.types.experiment_type import ExperimentTypeEnum
from google.ads.googleads.v26.enums.types.optimize_assets_experiment_subtype import OptimizeAssetsExperimentSubtypeEnum
from google.ads.googleads.errors import GoogleAdsException
from mcp.types import TextContent, Tool

from .. import settings
from . import _area, _engine, manage_campaigns
from ._engine import ItemChange
from ._errors import google_ads_error_message

#: v26 resource -> the fields this tool changes (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {
    "Experiment": frozenset({"name", "description", "suffix", "type_", "status", "start_date", "end_date", "goals.metric",
                             "goals.direction"}),
    "ExperimentArm": frozenset({"name", "control", "traffic_split", "campaigns", "asset_groups.asset_group",
                                "asset_groups.asset_group_assets", "asset_testing_info.asset_variation_infos"}),
}

OPERATIONS = ("CREATE", "SCHEDULE", "END", "PROMOTE", "GRADUATE")
#: The base campaign's channel -> the experiment type Google needs for it.
TYPES = {"SEARCH": "SEARCH_CUSTOM", "DISPLAY": "DISPLAY_CUSTOM", "DEMAND_GEN": "DISPLAY_CUSTOM"}
#: Accepted experiment type -> the base campaign's channel it needs (None: any). Everything else Google has in v26 is
#: refused in words: video, hotel, 360, the legacy ad-variation and bidding-strategy experiments (custom experiments
#: cover a bidding change) and the deprecated smart matching one.
ACCEPTED = {"SEARCH_CUSTOM": "SEARCH", "DISPLAY_CUSTOM": None, "COMPARE_CAMPAIGNS": None, "OPTIMIZE_ASSETS": None,
            "PMAX_REPLACEMENT_SHOPPING": "SHOPPING", "PMAX_TEXT_CUSTOMIZATION_FINAL_URL_EXPANSION": "PERFORMANCE_MAX",
            "ADOPT_AI_MAX": "SEARCH", "ADOPT_BROAD_MATCH_KEYWORDS": "SEARCH"}
#: Types whose test copy is the one Google makes of the campaign, so the campaign tool's changes go onto it.
COPIES = ("SEARCH_CUSTOM", "DISPLAY_CUSTOM")
#: Types where Google decides the change itself: there are no changes to give.
GOOGLE_DECIDES = ("ADOPT_AI_MAX", "ADOPT_BROAD_MATCH_KEYWORDS", "PMAX_TEXT_CUSTOMIZATION_FINAL_URL_EXPANSION")
ALL_TYPES = settings._names(ExperimentTypeEnum.ExperimentType)
FIELD_TYPES = settings._names(AssetFieldTypeEnum.AssetFieldType)
SUBTYPES = settings._names(OptimizeAssetsExperimentSubtypeEnum.OptimizeAssetsExperimentSubtype)
PMAX_BIDDING = ("MAXIMIZE_CONVERSION_VALUE", "MAXIMIZE_CONVERSIONS")
METRICS = settings._names(ExperimentMetricEnum.ExperimentMetric)
DIRECTIONS = settings._names(ExperimentMetricDirectionEnum.ExperimentMetricDirection)

TOOL = Tool(
    name="manage_experiments",
    description=(
        "Campaign experiments. CREATE items [{name, campaign_id (the original campaign), traffic_split_percent (share of "
        "traffic the test copy gets, 1-99), start_date, end_date (YYYY-MM-DD), changes (the test copy's changes, with "
        "manage_campaigns' keys: budget, bidding, tracking_template...), suffix, description, goal_metric, "
        "goal_direction, experiment_type}]: it is made in setup, not running; read it back with search, then SCHEDULE "
        "it (items [{experiment_id}]). experiment_type is " + ", ".join(ACCEPTED) + " (default from the campaign: "
        "Search, Display, Demand Gen). Each type needs: SEARCH_CUSTOM/DISPLAY_CUSTOM the changes; COMPARE_CAMPAIGNS "
        "compare_campaign_id (the other campaign); PMAX_REPLACEMENT_SHOPPING (campaign_id a Shopping campaign) pmax "
        "{budget, bidding_strategy_type MAXIMIZE_CONVERSION_VALUE|MAXIMIZE_CONVERSIONS, target_roas (percent) or "
        "target_cpa}; OPTIMIZE_ASSETS (campaign_id a Performance Max campaign) asset_group_id + assets "
        "[{asset_id, field_type}] (assets the test adds; subtype COMPARE_ASSETS, ADD_ASSETS_TO_ASSETLESS_RETAIL or "
        "ADD_VIDEO_ASSETS_TO_VIDEOLESS), or ad_variations [{ad_group_id, ad_id, assets: [{asset_id, field_type, "
        "action ADD|REMOVE}]}]; ADOPT_AI_MAX, ADOPT_BROAD_MATCH_KEYWORDS (Search campaign) and "
        "PMAX_TEXT_CUSTOMIZATION_FINAL_URL_EXPANSION (Performance Max campaign) need nothing more: Google sets "
        "their change. Video, hotel and the older ad-variation and bidding-strategy experiments are made in Google Ads. END stops it and keeps the original campaign; PROMOTE applies the test copy's "
        "changes to the original; GRADUATE turns the test copy into its own campaigns (items [{experiment_id, "
        "budgets: [{campaign_id (the test campaign), budget_id}]}]; each needs a budget of its own). Google runs "
        "schedule, end, promote and graduate in the background; check the experiment's status with search afterwards."
        + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": list(OPERATIONS)},
            "items": {"type": "array", "items": {"type": "object", "properties": {
                "experiment_id": {"type": "string"},
                "name": {"type": "string"},
                "campaign_id": {"type": "string"},
                "traffic_split_percent": {"type": "integer"},
                "start_date": {"type": "string"},
                "end_date": {"type": "string"},
                "changes": {"type": "object", "description": "manage_campaigns' keys (without campaign_id), applied to the test copy."},
                "suffix": {"type": "string", "description": "Added to the test copy's campaign name; default ' [experiment]'."},
                "description": {"type": "string"},
                "goal_metric": {"type": "string", "enum": list(METRICS)},
                "goal_direction": {"type": "string", "enum": list(DIRECTIONS)},
                "experiment_type": {"type": "string", "enum": list(ACCEPTED), "description": "Default from the campaign: SEARCH_CUSTOM for Search, DISPLAY_CUSTOM for Display and Demand Gen; give it for other campaigns."},
                "compare_campaign_id": {"type": "string"},
                "pmax": {"type": "object"},
                "asset_group_id": {"type": "string"},
                "subtype": {"type": "string", "enum": list(SUBTYPES)},
                "assets": {"type": "array", "items": {"type": "object"}},
                "ad_variations": {"type": "array", "items": {"type": "object"}},
                "budgets": {"type": "array", "items": {"type": "object", "properties": {"campaign_id": {"type": "string"}, "budget_id": {"type": "string"}}}},
            }}},
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "operation", "items"],
    },
)


def _create(client: Any, cid: str, index: int, item: dict[str, Any], currency: str) -> tuple[list[ItemChange], dict[str, Any]]:
    """The experiment and its two arms, and the changes for the test copy (validated against the original campaign)."""
    name = str(item.get("name") or "").strip()
    if not name:
        raise ValueError("A new experiment needs a name.")
    split = item.get("traffic_split_percent")
    if isinstance(split, bool) or not isinstance(split, int) or not 1 <= split <= 99:
        raise ValueError("traffic_split_percent is the test copy's share of traffic, a whole number from 1 to 99.")
    start, end = settings.date(item.get("start_date"), "start_date"), settings.date(item.get("end_date"), "end_date")
    if end <= start:
        raise ValueError("The experiment must end after it starts.")
    base = f"customers/{cid}/campaigns/{_area.digits(item.get('campaign_id'), 'campaign_id')}"
    now = _area.current(client, cid, "campaign", base, ["name", "advertising_channel_type"])
    if not now:
        raise ValueError(f"Campaign {base.rsplit('/', 1)[-1]} was not found in this account.")
    channel = str(now.get("advertising_channel_type") or "")
    kind = str(item.get("experiment_type") or TYPES.get(channel, "")).upper()
    if not kind:
        raise ValueError(f"Give experiment_type ({', '.join(ACCEPTED)}) for this kind of campaign.")
    if kind not in ACCEPTED:
        known = "" if kind in ALL_TYPES else f"'{kind}' is not a Google experiment type. "
        raise ValueError(f"{known}Experiments of this type are made in Google Ads. Here: {', '.join(ACCEPTED)}.")
    if ACCEPTED[kind] and channel != ACCEPTED[kind]:
        raise ValueError(f"A {kind} experiment is made on a {ACCEPTED[kind].replace('_', ' ').title()} campaign; "
                         f"campaign {base.rsplit('/', 1)[-1]} is {channel.replace('_', ' ').title() or 'of another kind'}.")
    fields: dict[str, Any] = {"name": name, "suffix": str(item.get("suffix") or " [experiment]"), "type_": kind, "status": "SETUP",
                              "start_date": start, "end_date": end}
    if item.get("description"):
        fields["description"] = str(item["description"])
    if item.get("goal_metric"):
        metric = str(item["goal_metric"]).upper()
        direction = str(item.get("goal_direction") or "INCREASE").upper()
        if metric not in METRICS or direction not in DIRECTIONS:
            raise ValueError(f"goal_metric is one of {', '.join(METRICS)}; goal_direction one of {', '.join(DIRECTIONS)}.")
        fields["goals"] = [{"metric": metric, "direction": direction}]
    # The test copy's changes, built by manage_campaigns on the original just to check them and show them.
    arm_changes = item.get("changes") or {}
    if arm_changes and kind not in COPIES:
        raise ValueError(f"A {kind} experiment takes no changes: " + ("Google sets what it tests." if kind in GOOGLE_DECIDES
                         else "give the data it needs (see the tool description)."))
    if not isinstance(arm_changes, dict):
        raise ValueError("changes is an object of manage_campaigns' keys, e.g. {\"bidding_strategy\": ...}.")
    shown = []
    if arm_changes:
        built = manage_campaigns._campaign(client, cid, {"campaign_id": base.rsplit("/", 1)[-1], **arm_changes})
        if any(c.resource != "campaign" for c in built):
            raise ValueError("An experiment's changes are campaign settings; conversion goals, filters and brand lists are changed on the campaign itself.")
        shown = [f"{_engine._field_label(p)} {_engine._readable(p, v, currency)}" for c in built for p, v in c.fields.items()]
    own_experiment, own_control, own_test, hidden, mentioned, warnings = _type_data(kind, item, cid, base, now)
    fields.update(own_experiment)
    found = _area.names(client, cid, [base, *mentioned])
    n = index * 3
    experiment = ItemChange(resource="experiment", key=f"customers/{cid}/experiments/-{n + 1}", operation="CREATE", fields=fields,
                            entity="Experiment", name=name, temp_id=True, write_only=[p for p in hidden if p in own_experiment],
                            warnings=[*warnings,
                                      f"The test copy of the campaign gets: {'; '.join(shown)}." if shown else
                                      "The test copy starts as an exact copy of the campaign." if kind in COPIES else
                                      f"Original: {_area.called(found, base, 'campaign')}.",
                                      "Made in setup, not running: schedule it to start it."])
    arms = [ItemChange(resource="experiment_arm", key=f"customers/{cid}/experimentArms/-{n + 2 + i}", operation="CREATE", temp_id=True,
                       entity="Experiment arm", name=label, write_only=[p for p in hidden if p in extra], shown_as=_named(found),
                       fields={"experiment": experiment.key, "name": label, "control": control, "traffic_split": share, **extra})
            for i, (label, control, share, extra) in enumerate((("Original", True, 100 - split, {"campaigns": [base], **own_control}),
                                                                ("Test", False, split, own_test)))]
    return [experiment, *arms], {"changes": arm_changes, "base": base}


def _named(found: dict[str, str]) -> dict[str, str]:
    return {rn: f'"{name}"' for rn, name in found.items()}


def _list(value: Any, what: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value or not all(isinstance(v, dict) for v in value):
        raise ValueError(f"{what} is a list of objects.")
    return value


def _asset(cid: str, entry: dict[str, Any], ops: bool = False) -> dict[str, str]:
    field_type = str(entry.get("field_type") or "").upper()
    if field_type not in FIELD_TYPES:
        raise ValueError(f"Each asset needs a field_type, one of {', '.join(FIELD_TYPES)}.")
    out = {"asset": f"customers/{cid}/assets/{_area.digits(entry.get('asset_id'), 'asset_id')}", "field_type": field_type}
    if ops:
        action = str(entry.get("action") or "").upper()
        if action not in ("ADD", "REMOVE"):
            raise ValueError("Each asset in ad_variations needs action ADD or REMOVE.")
        out["asset_detail_operation"] = action
    return out


def _type_data(kind: str, item: dict[str, Any], cid: str, base: str, now: dict[str, Any]
               ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[str], list[str], list[str]]:
    """What each experiment type needs beyond the common fields, refused in words when missing: (experiment fields,
    control arm fields, test arm fields, paths Google never returns, resource names the card names, warnings)."""
    if kind == "COMPARE_CAMPAIGNS":
        other = f"customers/{cid}/campaigns/{_area.digits(item.get('compare_campaign_id'), 'compare_campaign_id (the campaign to compare with)')}"
        if other == base:
            raise ValueError("compare_campaign_id must be another campaign than the original.")
        return {}, {}, {"campaigns": [other]}, [], [other], []
    if kind == "PMAX_REPLACEMENT_SHOPPING":
        pmax = item.get("pmax")
        if not isinstance(pmax, dict) or pmax.get("budget") is None:
            raise ValueError("A PMAX_REPLACEMENT_SHOPPING experiment needs pmax: {budget, bidding_strategy_type, target_roas or target_cpa}.")
        strategy = str(pmax.get("bidding_strategy_type") or "").upper()
        if strategy not in PMAX_BIDDING:
            raise ValueError(f"pmax.bidding_strategy_type is one of {', '.join(PMAX_BIDDING)}.")
        if pmax.get("target_roas") is not None and pmax.get("target_cpa") is not None:
            raise ValueError("Give pmax.target_roas or pmax.target_cpa, not both.")
        if pmax.get("target_roas") is not None and strategy != "MAXIMIZE_CONVERSION_VALUE":
            raise ValueError("A target ROAS goes with MAXIMIZE_CONVERSION_VALUE; a target CPA with MAXIMIZE_CONVERSIONS.")
        if pmax.get("target_cpa") is not None and strategy != "MAXIMIZE_CONVERSIONS":
            raise ValueError("A target CPA goes with MAXIMIZE_CONVERSIONS; a target ROAS with MAXIMIZE_CONVERSION_VALUE.")
        settings_ = {"budget_amount_micros": _area.micros(pmax["budget"]), "bidding_strategy_type": strategy}
        if pmax.get("target_roas") is not None:
            settings_["target_roas"] = settings.target_roas(pmax["target_roas"])
        if pmax.get("target_cpa") is not None:
            settings_["target_cpa_micros"] = _area.micros(pmax["target_cpa"])
        info = {"performance_max_experiment_arm_info": {"experimental_performance_max_campaign_settings": settings_}}
        return {}, {}, info, list(info), [], [f"Google makes the Performance Max test campaign from this Shopping campaign, with a daily budget of {pmax['budget']}."]
    if kind == "OPTIMIZE_ASSETS":
        subtype = str(item.get("subtype") or "COMPARE_ASSETS").upper()
        if subtype not in SUBTYPES:
            raise ValueError(f"subtype is one of {', '.join(SUBTYPES)}.")
        experiment = {"optimize_assets_experiment": {"optimize_assets_experiment_subtype": subtype}}
        if item.get("ad_variations") is not None:
            infos, mentioned = [], []
            for v in _list(item["ad_variations"], "ad_variations"):
                group = f"customers/{cid}/adGroups/{_area.digits(v.get('ad_group_id'), 'ad_group_id')}"
                ad = f"customers/{cid}/adGroupAds/{group.rsplit('/', 1)[-1]}~{_area.digits(v.get('ad_id'), 'ad_id')}"
                details = [_asset(cid, a, ops=True) for a in _list(v.get("assets"), "Each ad variation's assets")]
                infos.append({"base_ad_group": group, "base_ad": ad, "asset_details": details})
                mentioned += [group, *(d["asset"] for d in details)]
            return experiment, {}, {"asset_testing_info": {"asset_variation_infos": infos}}, ["asset_testing_info", *experiment], mentioned, []
        if not item.get("asset_group_id") or not item.get("assets"):
            raise ValueError("An OPTIMIZE_ASSETS experiment needs asset_group_id and assets [{asset_id, field_type}] "
                             "(the assets the test adds), or ad_variations for ads.")
        group = f"customers/{cid}/assetGroups/{_area.digits(item['asset_group_id'], 'asset_group_id')}"
        assets = [_asset(cid, a) for a in _list(item["assets"], "assets")]
        return (experiment, {"asset_groups": [{"asset_group": group}]},
                {"asset_groups": [{"asset_group": group, "asset_group_assets": assets}]},
                ["asset_groups", *experiment], [group, *(a["asset"] for a in assets)], [])
    return {}, {}, {}, [], [], []  # custom copies, and the types Google sets itself: nothing more is asked


def _apply_changes(client: Any, cid: str, arm: str, changes: dict[str, Any], currency: str) -> list[dict[str, Any]]:
    """Once the experiment exists: the same changes, on the test copy Google made for the treatment arm."""
    copies = _area.current(client, cid, "experiment_arm", arm, ["in_design_campaigns"]).get("in_design_campaigns") or []
    if not copies:
        return [{"name": "Test copy", "outcome": "unknown", "reason": "Google has not made the test copy yet; apply the changes to it with manage_campaigns."}]
    built = manage_campaigns._campaign(client, cid, {"campaign_id": copies[0].rsplit("/", 1)[-1], **changes})
    previewed = _engine.run(client, cid, built, validate_only=True, checksum=None, currency=currency, atomic=True)
    done = _engine.run(client, cid, built, validate_only=False, checksum=previewed["checksum"], currency=currency, atomic=True)
    return done["results"]


ACTIONS = {"END": ("end", "end_experiment", "experiment"), "PROMOTE": ("promote into the original campaign", "promote_experiment", "resource_name"),
           "SCHEDULE": ("schedule to start", "schedule_experiment", "resource_name"),
           "GRADUATE": ("graduate into its own campaigns", "graduate_experiment", "experiment")}


def _async_errors(service: Any, rn: str) -> list[str]:
    try:
        return [str(getattr(e, "message", e))[:300] for e in service.list_experiment_async_errors(request={"resource_name": rn})]
    except Exception:  # the errors are a courtesy: never worth failing a sent change
        return []


def _action(client: Any, cid: str, arguments: dict[str, Any], operation: str) -> dict[str, Any]:
    verb, method, param = ACTIONS[operation]
    items = _area.items_of(arguments)
    names = [f"customers/{cid}/experiments/{_area.digits(i.get('experiment_id'), 'experiment_id')}" for i in items]
    mappings = []
    for item in items:
        maps = [{"experiment_campaign": f"customers/{cid}/campaigns/{_area.digits(b.get('campaign_id'), 'campaign_id')}",
                 "campaign_budget": f"customers/{cid}/campaignBudgets/{_area.digits(b.get('budget_id'), 'budget_id')}"}
                for b in item.get("budgets") or []]
        if maps and operation != "GRADUATE":
            raise ValueError("budgets only go with GRADUATE.")
        if operation == "GRADUATE" and not maps:
            raise ValueError("GRADUATE needs budgets: [{campaign_id, budget_id}]")
        mappings.append(maps)
    changes = [ItemChange(resource="experiment", key=rn, operation="UPDATE", fields={"status": f"({verb})"}, entity="Experiment",
                          name_field="name", labels={"status": "experiment"},
                          warnings=["Google runs this in the background; the status changes within minutes."]) for rn in names]
    refused: dict[int, str] = {}
    # Only SCHEDULE and GRADUATE report problems later; an error already listed before this send is an old attempt's.
    watch = operation in ("SCHEDULE", "GRADUATE")
    before: dict[int, list[str]] = {}

    def send() -> tuple[dict[int, str], list[Any]]:
        service = client.get_service("ExperimentService")
        for index, rn in enumerate(names):
            if watch:
                before[index] = _async_errors(service, rn)
            request: dict[str, Any] = {param: rn}
            if operation == "GRADUATE":
                request["campaign_budget_mappings"] = mappings[index]
            try:
                getattr(service, method)(request=request)
            except Exception as exc:  # each experiment is its own call
                refused[index] = (google_ads_error_message(exc) if isinstance(exc, GoogleAdsException) else str(exc))[:300]
        return refused, []

    answer = _engine.run(client, cid, changes, validate_only=arguments.get("validate_only", True) is not False,
                         checksum=arguments.get("checksum"), currency="", send=send)
    service = client.get_service("ExperimentService")
    for index, result in enumerate(answer.get("results", [])):
        if index in refused:
            continue
        result.pop("now", None)  # sent: the read-back can't show a background job's result yet
        errors = [e for e in _async_errors(service, names[index]) if e not in before.get(index, [])] if watch else []
        if errors:
            result.update(outcome="not_applied", reason=f"Google took the request but reported: {' | '.join(errors)}")
        else:
            result.update(outcome="unknown", reason="Sent to Google, which runs it in the background; read the experiment's "
                          "status with search in a few minutes.")
    if answer.get("results"):
        outcomes = {r["outcome"] for r in answer["results"]}
        answer["status"] = "UNKNOWN" if "unknown" in outcomes else "NOT_APPLIED" if outcomes == {"not_applied"} else "PARTIAL" if "not_applied" in outcomes else answer["status"]
    return answer


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "").upper()
    if operation not in OPERATIONS:
        raise ValueError("operation must be CREATE, SCHEDULE, END, PROMOTE or GRADUATE.")
    if operation != "CREATE":
        return [TextContent(type="text", text=json.dumps(_action(client, cid, arguments, operation)))]
    currency = str(arguments.get("_account_currency") or "")
    changes: list[ItemChange] = []
    later: list[dict[str, Any]] = []
    for index, item in enumerate(_area.items_of(arguments)):
        made, extra = _create(client, cid, index, item, currency)
        changes += made
        later.append(extra)
    confirming = arguments.get("validate_only", True) is False
    answer = _engine.run(client, cid, changes, validate_only=not confirming, checksum=arguments.get("checksum"), currency=currency,
                         atomic=True)
    if answer.get("status") == "REFUSED":
        raise ValueError("Google refused this change: " + "; ".join(f"{r['name']}: {r['reason']}" if r["name"] else r["reason"] for r in answer["refusals"]))
    if confirming and answer.get("status") == "APPLIED":
        results = answer["results"]
        for index, extra in enumerate(later):
            if extra["changes"]:
                arm = results[index * 3 + 2].get("item_key", "")
                try:
                    answer["results"] += [{**r, "name": f"Test copy: {r.get('name', '')}"} for r in _apply_changes(client, cid, arm, extra["changes"], currency)]
                except Exception as exc:  # the experiment exists: say what is missing, never hide it
                    answer["results"].append({"name": "Test copy", "outcome": "not_applied", "reason": f"The experiment was made, but its changes were not applied to the test copy: {exc}"})
        outcomes = {r["outcome"] for r in answer["results"]}
        answer["status"] = "APPLIED" if outcomes == {"applied"} else "PARTIAL" if "applied" in outcomes else answer["status"]
    if arguments.get("compact"):
        answer = _engine.compact(answer)
    return [TextContent(type="text", text=json.dumps(answer))]
