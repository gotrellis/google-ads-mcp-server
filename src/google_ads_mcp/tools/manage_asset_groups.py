"""Tool: manage_asset_groups — Performance Max asset groups: pause or enable. Their assets are placed with manage_assets."""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area
from ._engine import ItemChange

TOOL = Tool(
    name="manage_asset_groups",
    description=(
        "Performance Max asset groups: pause or enable. items: [{asset_group_id, status ENABLED/PAUSED}]. To place or "
        "remove an asset group's images, logos, videos or text, use manage_assets (level ASSET_GROUP)." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "asset_group_id": {"type": "string"},
                        "status": {"type": "string", "enum": ["ENABLED", "PAUSED"]},
                    },
                    "required": ["asset_group_id", "status"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)

MOVED = ("manage_asset_groups only pauses and enables asset groups now; place or remove assets with manage_assets "
         "(level ASSET_GROUP).")


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    changes: list[ItemChange] = []
    for item in _area.items_of(arguments):
        if item.get("add_asset_id") or item.get("remove_asset_id"):
            raise ValueError(MOVED)
        group = f"customers/{cid}/assetGroups/{_area.digits(item.get('asset_group_id'), 'asset_group_id')}"
        if item.get("status") is None:
            raise ValueError(f"Asset group {group.rsplit('/', 1)[-1]}: nothing to change.")
        changes.append(ItemChange(resource="asset_group", key=group, operation="UPDATE", fields={"status": _area.status(item["status"])},
                                  entity="Asset group", name_field="name"))
    return _area.respond(client, arguments, cid, changes)
