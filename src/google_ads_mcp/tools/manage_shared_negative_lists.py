"""Tool: manage_shared_negative_lists — shared negative keyword lists: create one, attach it to or detach it from
campaigns. The keywords in a list are ``manage_negative_keywords`` with level SHARED_SET."""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area
from ._engine import ItemChange

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {}  # creates lists and links them to campaigns or takes them off

TOOL = Tool(
    name="manage_shared_negative_lists",
    description=(
        "Shared negative keyword lists. CREATE: items [{name}]. ATTACH / DETACH: items [{shared_set_id, campaign_id}] "
        "links or unlinks a list and a campaign. Add keywords to a list with manage_negative_keywords level SHARED_SET."
        + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["CREATE", "ATTACH", "DETACH"]},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "shared_set_id": {"type": "string"}, "campaign_id": {"type": "string"}},
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "operation", "items"],
    },
)


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "").upper()
    changes: list[ItemChange] = []
    pending: list[tuple[ItemChange, _area.Parts]] = []
    for index, item in enumerate(_area.items_of(arguments)):
        if operation == "CREATE":
            name = str(item.get("name") or "").strip()
            if not name:
                raise ValueError("A new list needs a name.")
            changes.append(ItemChange(resource="shared_set", key=f"customers/{cid}/sharedSets/-{index + 1}", operation="CREATE",
                                      fields={"name": name, "type": "NEGATIVE_KEYWORDS"}, entity="Shared negative list", name=name,
                                      labels={"type": ""}))
            continue
        if operation not in ("ATTACH", "DETACH"):
            raise ValueError("operation must be CREATE, ATTACH or DETACH.")
        shared = _area.digits(item.get("shared_set_id"), "shared_set_id")
        campaign = _area.digits(item.get("campaign_id"), "campaign_id")
        link = f"customers/{cid}/campaignSharedSets/{campaign}~{shared}"
        name = f"List {shared} on campaign {campaign}"  # named by name_all below
        if operation == "ATTACH":
            changes.append(ItemChange(resource="campaign_shared_set", key=link, operation="CREATE", entity="Shared list link",
                                      name=name, fields={"campaign": f"customers/{cid}/campaigns/{campaign}",
                                                         "shared_set": f"customers/{cid}/sharedSets/{shared}"}))
        else:
            changes.append(ItemChange(resource="campaign_shared_set", key=link, operation="REMOVE", entity="Shared list link",
                                      name=name, reads=["status"]))
        pending.append((changes[-1], [(f"customers/{cid}/sharedSets/{shared}", "List"), " on ",
                                      (f"customers/{cid}/campaigns/{campaign}", "campaign")]))
    _area.name_all(client, cid, pending)
    return _area.respond(client, arguments, cid, changes)
