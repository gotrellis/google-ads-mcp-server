"""Tool: manage_labels — create, update or remove a label. Inputs as Google's own Ads MCP server (``labels.py``)."""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area
from ._engine import ItemChange

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {"Label": frozenset({"name", "text_label.background_color", "text_label.description"})}

TOOL = Tool(
    name="manage_labels",
    description=(
        "Labels, as Google's Ads MCP server: operation CREATE (name, optional background_color like #FF5733, "
        "description), UPDATE (label_id + fields), REMOVE (label_id). Put labels on items with manage_label_associations."
        + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["CREATE", "UPDATE", "REMOVE"]},
            "name": {"type": "string"},
            "background_color": {"type": "string"},
            "description": {"type": "string"},
            "label_id": {"type": "string"},
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "operation"],
    },
)

LABELS = {"text_label.background_color": "colour", "text_label.description": "description"}


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "").upper()
    fields: dict[str, Any] = {}
    if arguments.get("name"):
        fields["name"] = str(arguments["name"]).strip()
    if arguments.get("background_color"):
        color = str(arguments["background_color"]).strip()
        if not (len(color) == 7 and color.startswith("#")):
            raise ValueError("background_color must look like #FF5733.")
        fields["text_label.background_color"] = color
    if arguments.get("description") is not None:
        fields["text_label.description"] = str(arguments["description"])
    if operation == "CREATE":
        if "name" not in fields:
            raise ValueError("A new label needs a name.")
        change = ItemChange(resource="label", key=f"customers/{cid}/labels/-1", operation="CREATE", fields=fields, entity="Label",
                            name=fields["name"], labels=LABELS)
    elif operation in ("UPDATE", "REMOVE"):
        key = f"customers/{cid}/labels/{_area.digits(arguments.get('label_id'), 'label_id')}"
        if operation == "UPDATE" and not fields:
            raise ValueError("Give the label's new name, colour or description.")
        change = ItemChange(resource="label", key=key, operation=operation, fields=fields if operation == "UPDATE" else {},
                            entity="Label", name_field="name", labels=LABELS, reads=["status"] if operation == "REMOVE" else [])
    else:
        raise ValueError("operation must be CREATE, UPDATE or REMOVE.")
    return _area.respond(client, arguments, cid, [change])
