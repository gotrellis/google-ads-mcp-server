"""Tool: manage_budgets — campaign budgets: change the amount (daily, or the total of a total budget), or create a shared budget.

A budget is its own Google object; several campaigns can use one. A change to a shared budget is shown with every
campaign on it before approval. Moving a campaign onto another budget is ``manage_campaigns`` (campaign_budget_id).
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area
from ._engine import ItemChange

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {"CampaignBudget": frozenset({"amount_micros", "total_amount_micros"})}

TOOL = Tool(
    name="manage_budgets",
    description=(
        "Change a campaign budget's amount (UPDATE: give campaign_id or budget_id, and amount in the account's "
        "currency). A budget is daily or a total for the campaign's whole run; the amount is of the kind the budget "
        "already is, and the preview says which, so read the budget first and give a total for a total budget. Or create a shared budget (CREATE: name, amount). A budget shared by several campaigns is shown "
        "with all of them: ask whether they mean all of them; to change only one campaign, create a budget (CREATE) and move the campaign onto it "
        "(manage_campaigns campaign_budget_id). A budget can't switch between daily and total." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["UPDATE", "CREATE"], "description": "Default UPDATE."},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "campaign_id": {"type": "string"},
                        "budget_id": {"type": "string"},
                        "amount": {"type": "number", "description": "In the account's currency: per day for a daily budget, for the whole run for a total budget."},
                        "name": {"type": "string", "description": "CREATE only."},
                    },
                    "required": ["amount"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _sharing(client: Any, cid: str, budget: str) -> list[str]:
    service = client.get_service("GoogleAdsService")
    query = (
        "SELECT campaign.resource_name, campaign.name FROM campaign "
        f"WHERE campaign.campaign_budget = '{budget}' AND campaign.status != 'REMOVED'"
    )
    return sorted(str(row.campaign.name) for row in service.search(customer_id=cid, query=query))


def budget_change(client: Any, cid: str, budget: str, amount: int) -> ItemChange:
    """A new amount for an existing budget, of the kind it is: daily, or one total for the campaign's whole run
    (CUSTOM_PERIOD; Google can't switch a campaign between the two). A shared budget names every campaign on it."""
    now = _area.current(client, cid, "campaign_budget", budget, ["period", "reference_count"])
    path, label = (
        ("total_amount_micros", "total budget (whole run)") if str(now.get("period") or "").endswith("CUSTOM_PERIOD")
        else ("amount_micros", "daily budget")
    )
    change = ItemChange(resource="campaign_budget", key=budget, operation="UPDATE", fields={path: amount},
                        entity="Campaign budget", name_field="name", labels={path: label})
    if int(now.get("reference_count") or 0) > 1:
        names = _sharing(client, cid, budget)
        change.warnings.append(f"Shared by {len(names)} campaigns, all affected: {', '.join(names)}.")
    return change


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "UPDATE").upper()
    changes: list[ItemChange] = []
    for index, item in enumerate(_area.items_of(arguments)):
        amount = _area.micros(item.get("amount"))
        if operation == "CREATE":
            name = str(item.get("name") or "").strip()
            if not name:
                raise ValueError("A new budget needs a name.")
            changes.append(
                ItemChange(
                    resource="campaign_budget",
                    key=f"customers/{cid}/campaignBudgets/-{index + 1}",
                    operation="CREATE",
                    fields={"name": name, "amount_micros": amount, "explicitly_shared": True},
                    entity="Shared budget",
                    name=name,
                )
            )
            continue
        if operation != "UPDATE":
            raise ValueError("operation must be UPDATE or CREATE.")
        if item.get("budget_id"):
            budget = f"customers/{cid}/campaignBudgets/{_area.digits(item['budget_id'], 'budget_id')}"
        else:
            campaign = f"customers/{cid}/campaigns/{_area.digits(item.get('campaign_id'), 'campaign_id')}"
            budget = str(_area.current(client, cid, "campaign", campaign, ["campaign_budget"]).get("campaign_budget") or "")
            if not budget:
                raise ValueError(f"Campaign {campaign} was not found in this account.")
        changes.append(budget_change(client, cid, budget, amount))
    return _area.respond(client, arguments, cid, changes)
