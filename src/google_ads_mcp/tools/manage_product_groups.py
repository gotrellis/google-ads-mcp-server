"""Tool: manage_product_groups — Shopping product group bids.

Excluding a product group (or bringing one back) means rebuilding that branch of the product group tree; it isn't
offered here, so a bid on an excluded group is refused. Do exclusions in Google Ads.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area, _engine
from ._engine import ItemChange

TOOL = Tool(
    name="manage_product_groups",
    description=(
        "Shopping product group bids: items [{ad_group_id, criterion_id, cpc_bid}] (account currency). Find product "
        "groups with search on ad_group_criterion where type = LISTING_GROUP. Excluding a product group isn't offered."
        + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"ad_group_id": {"type": "string"}, "criterion_id": {"type": "string"}, "cpc_bid": {"type": "number"}},
                    "required": ["ad_group_id", "criterion_id", "cpc_bid"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    changes = []
    seen: dict[str, tuple[str, int]] = {}
    for item in _area.items_of(arguments):
        ad_group = _area.digits(item.get("ad_group_id"), "ad_group_id")
        criterion = _area.digits(item.get("criterion_id"), "criterion_id")
        key = f"customers/{cid}/adGroupCriteria/{ad_group}~{criterion}"
        change = ItemChange(resource="ad_group_criterion", key=key, operation="UPDATE",
                            fields={"cpc_bid_micros": _area.micros(item.get("cpc_bid"), "cpc_bid")}, entity="Product group",
                            name=f"Product group {criterion}", name_field="display_name", labels={"cpc_bid_micros": "max CPC"})
        now = _engine.read_current(client, cid, [ItemChange(resource="ad_group_criterion", key=key, operation="UPDATE",
                                                            fields={"negative": None})]).get(key)
        if now is None:
            raise ValueError(f"Product group {criterion} was not found in ad group {ad_group}.")
        if now.get("negative") is True:
            raise ValueError(f"Product group {criterion} is excluded, so it has no bid; include it again in Google Ads first.")
        note = _area.bid_note(_area.bidding_of(client, cid, ad_group=f"customers/{cid}/adGroups/{ad_group}", seen=seen)[0])
        if note:
            change.warnings.append(note)
        changes.append(change)
    return _area.respond(client, arguments, cid, changes)
