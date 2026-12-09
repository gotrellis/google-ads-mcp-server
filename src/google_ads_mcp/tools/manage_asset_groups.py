"""Tool: manage_asset_groups — Performance Max asset groups: status, and adding or removing their assets."""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area
from ._engine import ItemChange

TOOL = Tool(
    name="manage_asset_groups",
    description=(
        "Performance Max asset groups. items: [{asset_group_id, status?}] to pause/enable; [{asset_group_id, "
        "add_asset_id, field_type}] or [{asset_group_id, remove_asset_id, field_type}] to link or unlink an existing "
        "asset (field_type e.g. HEADLINE, DESCRIPTION, MARKETING_IMAGE, LOGO)." + _area.PREVIEW_NOTE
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
                        "add_asset_id": {"type": "string"},
                        "remove_asset_id": {"type": "string"},
                        "field_type": {"type": "string"},
                    },
                    "required": ["asset_group_id"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _field_type(value: Any) -> str:
    text = str(value or "").upper()
    if not text.replace("_", "").isalpha():
        raise ValueError("field_type must be Google's asset field type, e.g. HEADLINE.")
    return text


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    changes: list[ItemChange] = []
    pending: list[tuple[ItemChange, _area.Parts]] = []
    for index, item in enumerate(_area.items_of(arguments)):
        group_id = _area.digits(item.get("asset_group_id"), "asset_group_id")
        group = f"customers/{cid}/assetGroups/{group_id}"
        if item.get("status") is not None:
            changes.append(ItemChange(resource="asset_group", key=group, operation="UPDATE", fields={"status": _area.status(item["status"])},
                                      entity="Asset group", name_field="name"))
        if item.get("add_asset_id"):
            asset = _area.digits(item["add_asset_id"], "add_asset_id")
            field_type = _field_type(item.get("field_type"))
            changes.append(ItemChange(resource="asset_group_asset", key=f"{group}/new-{index}", operation="CREATE",
                                      fields={"asset_group": group, "asset": f"customers/{cid}/assets/{asset}", "field_type": field_type},
                                      entity="Asset group asset", name=f"Asset {asset}", labels={"field_type": ""}))
            pending.append((changes[-1], [(f"customers/{cid}/assets/{asset}", "Asset"), f" as {field_type.lower()} in ",
                                          (group, "asset group")]))
        if item.get("remove_asset_id"):
            asset = _area.digits(item["remove_asset_id"], "remove_asset_id")
            field_type = _field_type(item.get("field_type"))
            changes.append(ItemChange(resource="asset_group_asset", key=f"customers/{cid}/assetGroupAssets/{group_id}~{asset}~{field_type}",
                                      operation="REMOVE", entity="Asset group asset", name=f"Asset {asset}", reads=["status"]))
            pending.append((changes[-1], [(f"customers/{cid}/assets/{asset}", "Asset"), f" ({field_type.lower()}) in ",
                                          (group, "asset group")]))
        if item.get("status") is None and not item.get("add_asset_id") and not item.get("remove_asset_id"):
            raise ValueError(f"Asset group {group_id}: nothing to change.")
    _area.name_all(client, cid, pending)
    return _area.respond(client, arguments, cid, changes)
