"""Tool: manage_ad_groups — an ad group's status, name and default max CPC."""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area
from ._engine import ItemChange

LABELS = {"cpc_bid_micros": "default max CPC"}

TOOL = Tool(
    name="manage_ad_groups",
    description=(
        "Change ad groups: status (ENABLED/PAUSED), name, cpc_bid (default max CPC in the account's currency; "
        "keywords without their own bid use it). Only the fields given change." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["UPDATE"]},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "ad_group_id": {"type": "string"},
                        "status": {"type": "string", "enum": ["ENABLED", "PAUSED"]},
                        "name": {"type": "string"},
                        "cpc_bid": {"type": "number"},
                    },
                    "required": ["ad_group_id"],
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
        ad_group_id = _area.digits(item.get("ad_group_id"), "ad_group_id")
        fields: dict[str, Any] = {}
        if item.get("status") is not None:
            fields["status"] = _area.status(item["status"])
        if item.get("name"):
            fields["name"] = str(item["name"]).strip()
        if item.get("cpc_bid") is not None:
            fields["cpc_bid_micros"] = _area.micros(item["cpc_bid"], "cpc_bid")
        if not fields:
            raise ValueError(f"Ad group {ad_group_id}: nothing to change.")
        key = f"customers/{cid}/adGroups/{ad_group_id}"
        note = _area.bid_note(_area.bidding_of(client, cid, ad_group=key, seen=seen)[0]) if "cpc_bid_micros" in fields else None
        changes.append(
            ItemChange(resource="ad_group", key=key, operation="UPDATE",
                       fields=fields, entity="Ad group", name_field="name", labels=LABELS, warnings=[note] if note else [])
        )
    return _area.respond(client, arguments, cid, changes)
