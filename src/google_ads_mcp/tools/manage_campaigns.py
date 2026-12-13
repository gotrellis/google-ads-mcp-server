"""Tool: manage_campaigns — a campaign's status, name, dates, bidding, budget link, networks and conversion goals.

Bidding: a target CPA / target ROAS change goes to the field of the strategy the campaign already uses; switching
strategy never silently drops an existing target, max CPC limit or portfolio strategy (refused unless the call gives
the new value or ``clear_existing_targets``). Languages and brand exclusions are campaign criteria:
``manage_targeting``.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from mcp.types import TextContent, Tool

from . import _area
from ._engine import ItemChange

STATUSES = ("ENABLED", "PAUSED")
STRATEGIES = ("MANUAL_CPC", "MAXIMIZE_CONVERSIONS", "MAXIMIZE_CONVERSION_VALUE", "TARGET_SPEND")
#: Where each strategy keeps its target: (target CPA path, target ROAS path).
TARGET_PATHS = {
    "MAXIMIZE_CONVERSIONS": ("maximize_conversions.target_cpa_micros", None),
    "TARGET_CPA": ("target_cpa.target_cpa_micros", None),
    "MAXIMIZE_CONVERSION_VALUE": (None, "maximize_conversion_value.target_roas"),
    "TARGET_ROAS": (None, "target_roas.target_roas"),
}
LABELS = {
    "start_date_time": "start date",
    "end_date_time": "end date",
    "campaign_budget": "budget",
    "contains_eu_political_advertising": "EU political ads declaration",
    "network_settings.target_search_network": "search partners",
    "network_settings.target_content_network": "Display network",
    "manual_cpc.enhanced_cpc_enabled": "bid strategy: manual CPC (enhanced CPC)",
    "maximize_conversions.target_cpa_micros": "target CPA",
    "target_cpa.target_cpa_micros": "target CPA",
    "maximize_conversion_value.target_roas": "target ROAS",
    "target_roas.target_roas": "target ROAS",
    "target_spend.cpc_bid_ceiling_micros": "max CPC limit (maximize clicks)",
}
_BIDDING_READ = [
    "bidding_strategy_type",
    "bidding_strategy",
    "maximize_conversions.target_cpa_micros",
    "target_cpa.target_cpa_micros",
    "maximize_conversion_value.target_roas",
    "target_roas.target_roas",
    "target_spend.cpc_bid_ceiling_micros",
]

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {
    "Campaign": frozenset({
        "status", "name", "start_date_time", "end_date_time", "campaign_budget", "network_settings.target_search_network",
        "network_settings.target_content_network", "contains_eu_political_advertising", "manual_cpc.enhanced_cpc_enabled",
        "maximize_conversions.target_cpa_micros", "target_cpa.target_cpa_micros", "maximize_conversion_value.target_roas",
        "target_roas.target_roas", "target_spend.cpc_bid_ceiling_micros",
    }),
    "CampaignConversionGoal": frozenset({"biddable"}),
}

TOOL = Tool(
    name="manage_campaigns",
    description=(
        "Change campaigns: status (ENABLED/PAUSED), name, start_date/end_date (YYYY-MM-DD), target_cpa or target_roas "
        "(on the strategy the campaign uses), bidding_strategy switch (MANUAL_CPC, MAXIMIZE_CONVERSIONS, "
        "MAXIMIZE_CONVERSION_VALUE, TARGET_SPEND; with target_cpa / target_roas / max_cpc_limit), campaign_budget_id "
        "(move onto another budget), search_partners / display_network, conversion_goals (biddable on/off). Only the "
        "fields given change. Money in the account's currency. A started campaign's start date can't move, and a "
        "portfolio bid strategy can't be changed here: say so."
        " A campaign without an EU political ads declaration takes no location change: ask the person whether it has EU political ads, set eu_political_ads (manage_campaigns), then add the location." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["UPDATE"], "description": "Default UPDATE."},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "campaign_id": {"type": "string"},
                        "status": {"type": "string", "enum": list(STATUSES)},
                        "name": {"type": "string"},
                        "start_date": {"type": "string"},
                        "end_date": {"type": "string"},
                        "bidding_strategy": {"type": "string", "enum": list(STRATEGIES)},
                        "target_cpa": {"type": "number"},
                        "target_roas": {"type": "number", "description": "A ratio, e.g. 4.0 for 400%."},
                        "max_cpc_limit": {"type": "number", "description": "TARGET_SPEND bid ceiling."},
                        "clear_existing_targets": {"type": "boolean"},
                        "campaign_budget_id": {"type": "string"},
                        "search_partners": {"type": "boolean"},
                        "display_network": {"type": "boolean"},
                        "eu_political_ads": {
                            "type": "boolean",
                            "description": "Declare whether the campaign has EU political ads; Google requires it before "
                            "some targeting changes.",
                        },
                        "conversion_goals": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "category": {"type": "string"},
                                    "origin": {"type": "string"},
                                    "biddable": {"type": "boolean"},
                                },
                                "required": ["category", "origin", "biddable"],
                            },
                        },
                    },
                    "required": ["campaign_id"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _day(value: Any, what: str) -> str:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ValueError(f"{what} must be YYYY-MM-DD.") from None


def _roas(value: Any) -> float:
    try:
        ratio = float(value)
    except (TypeError, ValueError):
        raise ValueError("target_roas must be a ratio, e.g. 4.0 for 400%.") from None
    if ratio <= 0:
        raise ValueError("target_roas must be more than 0.")
    return ratio


def _bidding(client: Any, cid: str, key: str, item: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    now = _area.current(client, cid, "campaign", key, _BIDDING_READ)
    kind = str(now.get("bidding_strategy_type") or "")
    strategy = item.get("bidding_strategy")
    if not strategy:
        cpa_path, roas_path = TARGET_PATHS.get(kind, (None, None))
        fields: dict[str, Any] = {}
        if item.get("target_cpa") is not None:
            if not cpa_path:
                raise ValueError(f"This campaign bids with {kind or 'no strategy'}, which has no target CPA; switch bidding_strategy.")
            fields[cpa_path] = _area.micros(item["target_cpa"], "target_cpa")
        if item.get("target_roas") is not None:
            if not roas_path:
                raise ValueError(f"This campaign bids with {kind or 'no strategy'}, which has no target ROAS; switch bidding_strategy.")
            fields[roas_path] = _roas(item["target_roas"])
        if item.get("max_cpc_limit") is not None:
            if kind != "TARGET_SPEND":
                raise ValueError(f"A max CPC limit is only for Maximize clicks (TARGET_SPEND); this campaign bids with "
                                 f"{kind or 'no strategy'}. Switch bidding_strategy to TARGET_SPEND to set one.")
            fields["target_spend.cpc_bid_ceiling_micros"] = _area.micros(item["max_cpc_limit"], "max_cpc_limit")
        return fields, []

    strategy = str(strategy).upper()
    if strategy not in STRATEGIES:
        raise ValueError(f"bidding_strategy must be one of {', '.join(STRATEGIES)}.")
    if now.get("bidding_strategy"):
        raise ValueError("This campaign uses a portfolio bid strategy shared with other campaigns: "
                         "change it on the portfolio strategy in Google Ads (Tools > Bid strategies), which changes "
                         "every campaign on it.")
    # Only the new strategy's own input is written; another one is refused rather than dropped.
    takes = {"MAXIMIZE_CONVERSIONS": "target_cpa", "MAXIMIZE_CONVERSION_VALUE": "target_roas", "TARGET_SPEND": "max_cpc_limit"}
    names = {"target_cpa": "target CPA", "target_roas": "target ROAS", "max_cpc_limit": "max CPC limit"}
    for given in ("target_cpa", "target_roas", "max_cpc_limit"):
        if item.get(given) is not None and takes.get(strategy) != given:
            raise ValueError(f"{strategy} has no {names[given]}; leave it out, or pick the strategy that takes it.")
    new = {
        "MANUAL_CPC": {"manual_cpc.enhanced_cpc_enabled": False},
        "MAXIMIZE_CONVERSIONS": {
            "maximize_conversions.target_cpa_micros": _area.micros(item["target_cpa"], "target_cpa") if item.get("target_cpa") else 0
        },
        "MAXIMIZE_CONVERSION_VALUE": {
            "maximize_conversion_value.target_roas": _roas(item["target_roas"]) if item.get("target_roas") else 0.0
        },
        "TARGET_SPEND": {
            "target_spend.cpc_bid_ceiling_micros": _area.micros(item["max_cpc_limit"], "max_cpc_limit") if item.get("max_cpc_limit") else 0
        },
    }[strategy]
    dropped = []
    cpa = now.get("maximize_conversions.target_cpa_micros") or now.get("target_cpa.target_cpa_micros")
    roas = now.get("maximize_conversion_value.target_roas") or now.get("target_roas.target_roas")
    if cpa and not (strategy == "MAXIMIZE_CONVERSIONS" and item.get("target_cpa")):
        dropped.append("target CPA")
    if roas and not (strategy == "MAXIMIZE_CONVERSION_VALUE" and item.get("target_roas")):
        dropped.append("target ROAS")
    if now.get("target_spend.cpc_bid_ceiling_micros") and not (strategy == "TARGET_SPEND" and item.get("max_cpc_limit")):
        dropped.append("max CPC limit")
    if dropped and not item.get("clear_existing_targets"):
        raise ValueError(
            f"Switching to {strategy} would drop the campaign's {', '.join(dropped)}; give the new value or "
            "clear_existing_targets=true."
        )
    warnings = [f"Switches the bid strategy from {kind or 'unknown'} to {strategy}; Google relearns for up to 7 days."]
    if dropped:
        warnings.append(f"Removes the campaign's {', '.join(dropped)}.")
    return new, warnings


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    if str(arguments.get("operation") or "UPDATE").upper() != "UPDATE":
        raise ValueError("operation must be UPDATE: this tool changes existing campaigns; a new campaign is created in "
                         "Google Ads (Campaigns > New campaign).")
    changes: list[ItemChange] = []
    for item in _area.items_of(arguments):
        campaign_id = _area.digits(item.get("campaign_id"), "campaign_id")
        key = f"customers/{cid}/campaigns/{campaign_id}"
        fields: dict[str, Any] = {}
        warnings: list[str] = []
        if item.get("status") is not None:
            status = str(item["status"]).upper()
            if status not in STATUSES:
                raise ValueError("status must be ENABLED or PAUSED.")
            fields["status"] = status
        if item.get("name"):
            fields["name"] = str(item["name"]).strip()
        if item.get("start_date"):
            fields["start_date_time"] = f"{_day(item['start_date'], 'start_date')} 00:00:00"
        if item.get("end_date"):
            fields["end_date_time"] = f"{_day(item['end_date'], 'end_date')} 23:59:59"
        if item.get("bidding_strategy") or any(item.get(k) is not None for k in ("target_cpa", "target_roas", "max_cpc_limit")):
            bidding, notes = _bidding(client, cid, key, item)
            fields.update(bidding)
            warnings += notes
        if item.get("campaign_budget_id"):
            fields["campaign_budget"] = f"customers/{cid}/campaignBudgets/{_area.digits(item['campaign_budget_id'], 'campaign_budget_id')}"
            warnings.append("Moves the campaign onto another budget; check who else uses it with manage_budgets.")
        if item.get("search_partners") is not None:
            fields["network_settings.target_search_network"] = bool(item["search_partners"])
        if item.get("display_network") is not None:
            fields["network_settings.target_content_network"] = bool(item["display_network"])
        if item.get("eu_political_ads") is not None:
            fields["contains_eu_political_advertising"] = (
                "CONTAINS_EU_POLITICAL_ADVERTISING" if item["eu_political_ads"] else "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING"
            )
        goals = item.get("conversion_goals") or []
        if not fields and not goals:
            raise ValueError(f"Campaign {campaign_id}: nothing to change.")
        if fields:
            changes.append(ItemChange(resource="campaign", key=key, operation="UPDATE", fields=fields,
                                      entity="Campaign", name_field="name", warnings=warnings, labels=LABELS))
        for goal in goals:
            category, origin = str(goal["category"]).upper(), str(goal["origin"]).upper()
            if not (category.replace("_", "").isalpha() and origin.replace("_", "").isalpha()):
                raise ValueError("conversion goal category and origin must be Google's names, e.g. PURCHASE / WEBSITE.")
            changes.append(
                ItemChange(
                    resource="campaign_conversion_goal",
                    key=f"customers/{cid}/campaignConversionGoals/{campaign_id}~{category}~{origin}",
                    operation="UPDATE",
                    fields={"biddable": bool(goal["biddable"])},
                    entity="Campaign conversion goal",
                    name=f"{category} / {origin}",
                    warnings=["Changes what the bid strategy optimises for; Google may relearn for up to 7 days."],
                )
            )
    return _area.respond(client, arguments, cid, changes)
