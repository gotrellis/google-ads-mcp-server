"""Tool: manage_shared_negative_lists — shared exclusion lists: create one (keywords, placements, or the account's own
negative keywords), rename it, remove it, attach it to or detach it from campaigns or the account. What is in a list is
``manage_negative_keywords`` with level SHARED_SET (or ACCOUNT)."""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area
from ._engine import ItemChange
from .manage_negative_keywords import _attached, _search

#: Input type -> Google's shared set type.
LIST_TYPES = {"KEYWORD": "NEGATIVE_KEYWORDS", "PLACEMENT": "NEGATIVE_PLACEMENTS", "ACCOUNT_KEYWORD": "ACCOUNT_LEVEL_NEGATIVE_KEYWORDS"}
BRAND_REFUSAL = ("A brand list is filled from Google's brand suggestions, which this server has no tool for, so one can't be built "
                 "here; attach an existing brand list with manage_targeting (BRAND_LIST). (unproven live; Part L)")
#: List type -> the account-level link's field (``customer_negative_criterion``).
ACCOUNT_LINK = {"ACCOUNT_LEVEL_NEGATIVE_KEYWORDS": "negative_keyword_list", "NEGATIVE_PLACEMENTS": "placement_list"}

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {"SharedSet": frozenset({"name"})}

TOOL = Tool(
    name="manage_shared_negative_lists",
    description=(
        "Shared exclusion lists. CREATE: items [{name, type KEYWORD (default) | PLACEMENT | ACCOUNT_KEYWORD}]; "
        "ACCOUNT_KEYWORD is the account's own negative list (one per account; add keywords with manage_negative_keywords "
        "level ACCOUNT). Brand lists can't be created here. RENAME: items [{shared_set_id, name}]. REMOVE: items "
        "[{shared_set_id}], permanent. ATTACH / DETACH: items [{shared_set_id, campaign_id}] links or unlinks a list and a "
        "campaign; leave campaign_id out to attach the account's negative list or a placement list to the whole account. "
        "Add keywords or placements to a list with manage_negative_keywords level SHARED_SET." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["CREATE", "RENAME", "REMOVE", "ATTACH", "DETACH"]},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "type": {"type": "string", "enum": [*LIST_TYPES, "BRAND"]},
                                   "shared_set_id": {"type": "string"}, "campaign_id": {"type": "string"}},
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "operation", "items"],
    },
)


def _account_links(client: Any, cid: str, shared_set: str) -> list[str]:
    """The account-level links (``customer_negative_criterion``) that carry this list."""
    rows = _search(client, cid, (
        "SELECT customer_negative_criterion.resource_name, customer_negative_criterion.negative_keyword_list.shared_set, "
        "customer_negative_criterion.placement_list.shared_set FROM customer_negative_criterion "
        "WHERE customer_negative_criterion.type IN ('NEGATIVE_KEYWORD_LIST', 'PLACEMENT_LIST')"))
    out = []
    for row in rows:
        link = row.customer_negative_criterion
        if shared_set in (str(link.negative_keyword_list.shared_set), str(link.placement_list.shared_set)):
            out.append(str(link.resource_name))
    return out


def _account_change(client: Any, cid: str, operation: str, shared: str, index: int) -> ItemChange:
    rn = f"customers/{cid}/sharedSets/{shared}"
    now = _area.current(client, cid, "shared_set", rn, ["name", "type"])
    name = str(now.get("name") or f"List {shared}")
    if operation == "DETACH":
        links = _account_links(client, cid, rn)
        if not links:
            raise ValueError(f'"{name}" is not attached to the account.')
        return ItemChange(resource="customer_negative_criterion", key=links[0], operation="REMOVE", entity="Account exclusion list",
                          name=f'List "{name}" on the account')
    kind = str(now.get("type") or "")
    if kind not in ACCOUNT_LINK:
        raise ValueError(f'"{name}" is a list for campaigns: give campaign_id. Only the account negative list (ACCOUNT_KEYWORD) '
                         "and placement lists attach to the whole account.")
    return ItemChange(resource="customer_negative_criterion", key=f"customers/{cid}/customerNegativeCriteria/-{index + 1}",
                      operation="CREATE", fields={f"{ACCOUNT_LINK[kind]}.shared_set": rn}, entity="Account exclusion list",
                      name=f'List "{name}" on the account', labels={f"{ACCOUNT_LINK[kind]}.shared_set": "list"},
                      shown_as={rn: name})


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "").upper()
    if operation not in ("CREATE", "RENAME", "REMOVE", "ATTACH", "DETACH"):
        raise ValueError("operation must be CREATE, RENAME, REMOVE, ATTACH or DETACH.")
    changes: list[ItemChange] = []
    pending: list[tuple[ItemChange, _area.Parts]] = []
    for index, item in enumerate(_area.items_of(arguments)):
        if operation == "CREATE":
            name = str(item.get("name") or "").strip()
            if not name:
                raise ValueError("A new list needs a name.")
            kind = str(item.get("type") or "KEYWORD").upper()
            if kind == "BRAND":
                raise ValueError(BRAND_REFUSAL)
            if kind not in LIST_TYPES:
                raise ValueError(f"type must be {', '.join(LIST_TYPES)}.")
            changes.append(ItemChange(resource="shared_set", key=f"customers/{cid}/sharedSets/-{index + 1}", operation="CREATE",
                                      fields={"name": name, "type": LIST_TYPES[kind]}, entity="Shared exclusion list", name=name,
                                      labels={"type": ""}))
            continue
        shared = _area.digits(item.get("shared_set_id"), "shared_set_id")
        rn = f"customers/{cid}/sharedSets/{shared}"
        if operation == "RENAME":
            name = str(item.get("name") or "").strip()
            if not name:
                raise ValueError("RENAME needs the new name.")
            changes.append(ItemChange(resource="shared_set", key=rn, operation="UPDATE", fields={"name": name},
                                      entity="Shared exclusion list", name_field="name"))
            continue
        if operation == "REMOVE":
            change = _area.removal(client, cid, rn, "list")
            reach = [campaign for _, campaign in _attached(client, cid, rn)]
            if reach:
                change.warnings.append(f"It is attached to {len(reach)} campaign{'' if len(reach) == 1 else 's'} "
                                       f"({', '.join(reach[:5])}), which stop using it.")
            changes.append(change)
            continue
        if not item.get("campaign_id"):
            changes.append(_account_change(client, cid, operation, shared, index))
            continue
        campaign = _area.digits(item.get("campaign_id"), "campaign_id")
        link = f"customers/{cid}/campaignSharedSets/{campaign}~{shared}"
        name = f"List {shared} on campaign {campaign}"  # named by name_all below
        if operation == "ATTACH":
            changes.append(ItemChange(resource="campaign_shared_set", key=link, operation="CREATE", entity="Shared list link",
                                      name=name, fields={"campaign": f"customers/{cid}/campaigns/{campaign}",
                                                         "shared_set": rn}))
        else:
            changes.append(ItemChange(resource="campaign_shared_set", key=link, operation="REMOVE", entity="Shared list link",
                                      name=name, reads=["status"]))
        pending.append((changes[-1], [(rn, "List"), " on ", (f"customers/{cid}/campaigns/{campaign}", "campaign")]))
    _area.name_all(client, cid, pending)
    return _area.respond(client, arguments, cid, changes)
