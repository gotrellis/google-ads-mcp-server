"""Tool: manage_customer_goals — customer acquisition and retention on a campaign that exists.

A campaign is pointed at the account's new-customer or retention goal (a ``goal``, made once per account in Google
Ads) by a CampaignGoalConfig. Google takes those only through CampaignGoalConfigService, not GoogleAdsService.Mutate,
so they go through the engine's ``OWN_SERVICE`` and can't share a call with other kinds of change: that is why this is
its own tool and not part of manage_campaigns, whose items mix campaign fields and conversion goals. A launch can't set
them either (``launch.tree.refuse_lifecycle``); this is where they are set once the campaign exists.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area, _engine
from ._engine import ItemChange
from ._planning import with_retry

OPTIONS = ("TARGET_ALL", "TARGET_SPECIFIC")
#: answer -> (the account goal's type, its config setting, what people call it, the goal in words)
GOALS = {
    "customer_acquisition": ("NEW_CUSTOMER_ACQUISITION", "campaign_new_customer_acquisition_settings", "New customers",
                             "new customer acquisition"),
    "retention": ("CUSTOMER_RETENTION", "campaign_retention_settings", "Retention", "customer retention"),
}
MEANS = {
    ("customer_acquisition", "TARGET_ALL"): "Reaches new and existing customers, bidding higher for new ones.",
    ("customer_acquisition", "TARGET_SPECIFIC"): "Bids for new customers only; existing customers are not bid for.",
    ("retention", "TARGET_ALL"): "Keeps reaching everyone and also optimises for the account's customer retention goal.",
    ("retention", "TARGET_SPECIFIC"): "Bids only for the customers the retention goal targets (Google allows this only "
                                      "for allowlisted accounts).",
}

TOOL = Tool(
    name="manage_customer_goals",
    description=(
        "Set customer acquisition or retention on a campaign that exists (Performance Max, Shopping, Demand Gen, "
        "Search). items: [{campaign_id, customer_acquisition?, retention?}], each TARGET_ALL or TARGET_SPECIFIC. "
        "customer_acquisition TARGET_ALL: reach new and existing customers, bidding higher for new ones; TARGET_SPECIFIC: "
        "bid for new customers only. retention TARGET_ALL: keep reaching everyone and also optimise for the customer "
        "retention goal; TARGET_SPECIFIC: only the customers that goal targets (allowlisted accounts). The account needs "
        "its new customer acquisition (or customer retention) goal, set up once in Google Ads; without it the change is refused. A new campaign is launched "
        "without these, then changed here." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "campaign_id": {"type": "string"},
                        "customer_acquisition": {"type": "string", "enum": list(OPTIONS)},
                        "retention": {"type": "string", "enum": list(OPTIONS)},
                    },
                    "required": ["campaign_id"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _account_goals(client: Any, cid: str) -> dict[str, str]:
    """Goal type -> the account goal's resource name."""
    query = ("SELECT goal.resource_name, goal.goal_type FROM goal "
             "WHERE goal.goal_type IN ('NEW_CUSTOMER_ACQUISITION', 'CUSTOMER_RETENTION')")
    service = client.get_service("GoogleAdsService")
    rows = with_retry(lambda: list(service.search(customer_id=cid, query=query)))
    return {str(_engine._plain(row.goal.goal_type)): row.goal.resource_name for row in rows}


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    items = _area.items_of(arguments)
    goals: dict[str, str] | None = None
    changes: list[ItemChange] = []
    pending: list[tuple[ItemChange, _area.Parts]] = []
    for item in items:
        campaign_id = _area.digits(item.get("campaign_id"), "campaign_id")
        campaign = f"customers/{cid}/campaigns/{campaign_id}"
        asked = {answer: str(item[answer]).upper() for answer in GOALS if item.get(answer) is not None}
        if not asked:
            raise ValueError(f"Campaign {campaign_id}: nothing to change; give customer_acquisition or retention.")
        for answer, option in asked.items():
            if option not in OPTIONS:
                raise ValueError(f"{answer} is TARGET_ALL or TARGET_SPECIFIC.")
            goal_type, setting, title, words = GOALS[answer]
            goals = _account_goals(client, cid) if goals is None else goals
            if goal_type not in goals:
                raise ValueError(f"This account has no {words} goal, so a campaign can't be pointed at it. Create the "
                                 f"{words} goal in Google Ads first, then try again.")
            goal = goals[goal_type]
            key = f"customers/{cid}/campaignGoalConfigs/{campaign_id}~{goal.rsplit('/', 1)[-1]}"
            path = f"{setting}.target_option"
            exists = bool(_area.current(client, cid, "campaign_goal_config", key, ["goal"]))
            fields = {path: option} if exists else {"campaign": campaign, "goal": goal, path: option}
            changes.append(ItemChange(resource="campaign_goal_config", key=key, operation="UPDATE" if exists else "CREATE",
                                      fields=fields, entity=title, warnings=[MEANS[(answer, option)]],
                                      labels={path: answer.replace("_", " ")}))
            pending.append((changes[-1], [f"{title}, ", (campaign, "campaign")]))
    _area.name_all(client, cid, pending)
    return _area.respond(client, arguments, cid, changes)
