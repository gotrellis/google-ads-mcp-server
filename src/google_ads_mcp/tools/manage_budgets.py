"""Tool: manage_budgets — campaign budgets: change the amount (daily, or the total of a total budget), or create a shared budget.

A budget is its own Google object; several campaigns can use one. A change to a shared budget is shown with every
campaign on it before approval. Moving a campaign onto another budget is ``manage_campaigns`` (campaign_budget_id).
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from .. import settings
from . import _area
from ._engine import ItemChange

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {
    "CampaignBudget": frozenset({"amount_micros", "total_amount_micros", "name", "delivery_method", "explicitly_shared",
                                 "budget_network_settings.settings"})
}

TOOL = Tool(
    name="manage_budgets",
    description=(
        "Change a campaign budget (UPDATE: give campaign_id or budget_id, then amount in the account's currency, "
        "name, delivery_method, shared: true, channel_prioritization). A budget is daily or a total for the campaign's whole run; the amount is of the kind the budget "
        "already is, and the preview says which, so read the budget first and give a total for a total budget. Or create a budget (CREATE: name, amount, budget_type DAILY|TOTAL, shared, delivery_method), or REMOVE one no campaign uses (permanent). A budget shared by several campaigns is shown "
        "with all of them: ask whether they mean all of them; to change only one campaign, create a budget (CREATE with shared false: Performance Max can't use a shared one) and move the campaign onto it "
        "(manage_campaigns campaign_budget_id). A budget can't switch between daily and total, or become unshared, and a campaign can't move onto a budget of the other kind: only a new campaign can have it. Asked for a daily amount on a total budget (or the reverse), say so and offer to change the amount it has." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["UPDATE", "CREATE", "REMOVE"], "description": "Default UPDATE. REMOVE is permanent; a budget a campaign still uses is refused."},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "campaign_id": {"type": "string"},
                        "budget_id": {"type": "string"},
                        "amount": {"type": "number", "description": "In the account's currency: per day for a daily budget, for the whole run for a total budget."},
                        "name": {"type": "string", "description": "CREATE: required. UPDATE: renames."},
                        "budget_type": {"type": "string", "enum": ["DAILY", "TOTAL"], "description": "CREATE: default DAILY; TOTAL is one amount for the whole run. Can't change on an existing budget."},
                        "shared": {"type": "boolean", "description": "CREATE: default true. UPDATE: true shares the budget; Google can't unshare one."},
                        "delivery_method": {"type": "string", "enum": ["STANDARD", "ACCELERATED"]},
                        "channel_prioritization": {"type": "object", "description": "Same as the launch: {tier2: [OWNED_AND_OPERATED|SEARCH_PARTNER|GOOGLE_DISPLAY], caps: {channel: percent}}. Channels not in tier2 are tier 1; only tier 2 can be capped."},
                        "channel_type": {"type": "string", "description": "The campaigns' channel type (SEARCH, DEMAND_GEN...) for channel_prioritization on a budget no campaign uses yet; otherwise read from the campaigns."},
                    },
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _campaigns_on(client: Any, cid: str, budget: str) -> list[tuple[str, str]]:
    """(name, channel type) of every live campaign on the budget."""
    service = client.get_service("GoogleAdsService")
    query = (
        "SELECT campaign.resource_name, campaign.name, campaign.advertising_channel_type FROM campaign "
        f"WHERE campaign.campaign_budget = '{budget}' AND campaign.status != 'REMOVED'"
    )
    return sorted((str(r.campaign.name), getattr(getattr(r.campaign, "advertising_channel_type", ""), "name", "")) for r in service.search(customer_id=cid, query=query))


def _delivery(value: Any) -> str:
    value = str(value).strip().upper()
    if value not in ("STANDARD", "ACCELERATED"):
        raise ValueError("delivery_method must be STANDARD or ACCELERATED.")
    return value


def _period(item: dict[str, Any]) -> str:
    kind = str(item.get("budget_type") or "DAILY").upper()
    if kind not in ("DAILY", "TOTAL"):
        raise ValueError("budget_type must be DAILY or TOTAL.")
    return kind


def _prioritization(item: dict[str, Any], channel_type: str, cid: str) -> tuple[dict[str, Any], list[str]]:
    if not channel_type:
        raise ValueError("Channel prioritization needs the campaigns' channel type: no campaign uses this budget, so give channel_type.")
    return settings.fields(["channel_prioritization"], {"channel_prioritization": item["channel_prioritization"],
                                                         "advertising_channel_type": channel_type}, cid)


def budget_change(client: Any, cid: str, budget: str, item: dict[str, Any]) -> ItemChange:
    """The changes of an existing budget: an amount of the kind it is (daily, or one total for the whole run:
    CUSTOM_PERIOD; Google can't switch between the two), name, delivery, sharing (one way) and channel tiers.
    A shared budget names every campaign on it."""
    now = _area.current(client, cid, "campaign_budget", budget, ["period", "reference_count"])
    total = str(now.get("period") or "").endswith("CUSTOM_PERIOD")
    if item.get("budget_type") and (_period(item) == "TOTAL") != total:
        raise ValueError("A budget can't switch between daily and total: Google refuses it. Create a new budget and move the campaign onto it.")
    fields: dict[str, Any] = {}
    labels: dict[str, str] = {}
    hidden: list[str] = []
    shown: dict[str, str] = {}
    if item.get("amount") is not None:
        path, label = ("total_amount_micros", "total budget (whole run)") if total else ("amount_micros", "daily budget")
        fields[path], labels[path] = _area.micros(item["amount"]), label
    if item.get("name") is not None:
        name = str(item["name"]).strip()
        if not name:
            raise ValueError("A budget name can't be empty.")
        fields["name"], labels["name"] = name, "name"
    if item.get("delivery_method") is not None:
        fields["delivery_method"], labels["delivery_method"] = _delivery(item["delivery_method"]), "delivery"
    if item.get("shared") is not None:
        if not settings.switch(item["shared"], "shared"):
            raise ValueError("Google can't make a shared budget unshared.")
        fields["explicitly_shared"], labels["explicitly_shared"] = True, "shared by several campaigns"
        shown |= {"True": "yes", "False": "no"}
    campaigns = _campaigns_on(client, cid, budget) if (item.get("channel_prioritization") is not None or int(now.get("reference_count") or 0) > 1) else []
    if item.get("channel_prioritization") is not None:
        channel = str(item.get("channel_type") or next((t for _, t in campaigns if t), "")).upper()
        built, hidden = _prioritization(item, channel, cid)
        fields.update(built)
        labels["budget_network_settings.settings"] = "channel priority"
    if not fields:
        raise ValueError("Nothing to change: give amount, name, delivery_method, shared or channel_prioritization.")
    change = ItemChange(resource="campaign_budget", key=budget, operation="UPDATE", fields=fields, entity="Campaign budget",
                        name_field="name", labels=labels, write_only=hidden, shown_as=shown)
    if int(now.get("reference_count") or 0) > 1:
        names = [n for n, _ in campaigns]
        change.warnings.append(f"Shared by {len(names)} campaigns, all affected: {', '.join(names)}.")
    return change


def _create(cid: str, index: int, item: dict[str, Any]) -> ItemChange:
    name = str(item.get("name") or "").strip()
    if not name:
        raise ValueError("A new budget needs a name.")
    amount = _area.micros(item.get("amount"))
    fields: dict[str, Any] = {"name": name, "explicitly_shared": settings.switch(item.get("shared", True), "shared")}
    if _period(item) == "TOTAL":
        fields.update(total_amount_micros=amount, period="CUSTOM_PERIOD")
    else:
        fields["amount_micros"] = amount
    if item.get("delivery_method") is not None:
        fields["delivery_method"] = _delivery(item["delivery_method"])
    hidden: list[str] = []
    if item.get("channel_prioritization") is not None:
        built, hidden = _prioritization(item, str(item.get("channel_type") or "").upper(), cid)
        fields.update(built)
    return ItemChange(resource="campaign_budget", key=f"customers/{cid}/campaignBudgets/-{index + 1}", operation="CREATE",
                      fields=fields, entity="Shared budget" if fields["explicitly_shared"] else "Budget", name=name,
                      write_only=hidden)


def _remove(client: Any, cid: str, budget: str) -> ItemChange:
    if users := _campaigns_on(client, cid, budget):
        raise ValueError(f"Google won't remove a budget a campaign still uses. On this budget: {', '.join(n for n, _ in users)}. "
                         "Move them onto another budget first (manage_campaigns campaign_budget_id).")
    return _area.removal(client, cid, budget, "budget")


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "UPDATE").upper()
    if operation not in ("UPDATE", "CREATE", "REMOVE"):
        raise ValueError("operation must be UPDATE, CREATE or REMOVE.")
    changes: list[ItemChange] = []
    for index, item in enumerate(_area.items_of(arguments)):
        if operation == "CREATE":
            changes.append(_create(cid, index, item))
            continue
        if item.get("budget_id"):
            budget = f"customers/{cid}/campaignBudgets/{_area.digits(item['budget_id'], 'budget_id')}"
        elif operation == "REMOVE":
            raise ValueError("REMOVE takes budget_id, not campaign_id: a campaign's own budget is in use by it, and Google "
                             "won't remove a budget a campaign uses. Move the campaign onto another budget first "
                             "(manage_campaigns campaign_budget_id), then remove this one by its budget_id.")
        else:
            campaign = f"customers/{cid}/campaigns/{_area.digits(item.get('campaign_id'), 'campaign_id')}"
            budget = str(_area.current(client, cid, "campaign", campaign, ["campaign_budget"]).get("campaign_budget") or "")
            if not budget:
                raise ValueError(f"Campaign {campaign} was not found in this account.")
        changes.append(_remove(client, cid, budget) if operation == "REMOVE" else budget_change(client, cid, budget, item))
    return _area.respond(client, arguments, cid, changes)
