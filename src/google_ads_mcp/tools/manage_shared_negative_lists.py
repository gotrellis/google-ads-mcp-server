"""Tool: manage_shared_negative_lists — shared exclusion lists: create one (keywords, placements, or the account's own
negative keywords), rename it, remove it, attach it to or detach it from campaigns or the account. What is in a list is
``manage_negative_keywords`` with level SHARED_SET (or ACCOUNT)."""

from __future__ import annotations

import re

from typing import Any

from mcp.types import TextContent, Tool

from . import _area, _engine
from ._engine import ItemChange
from .manage_negative_keywords import _attached, _search

#: Input type -> Google's shared set type.
LIST_TYPES = {"KEYWORD": "NEGATIVE_KEYWORDS", "BRAND": "BRANDS", "PLACEMENT": "NEGATIVE_PLACEMENTS", "ACCOUNT_KEYWORD": "ACCOUNT_LEVEL_NEGATIVE_KEYWORDS"}
#: List type -> the account-level link's field (``customer_negative_criterion``).
ACCOUNT_LINK = {"ACCOUNT_LEVEL_NEGATIVE_KEYWORDS": "negative_keyword_list", "NEGATIVE_PLACEMENTS": "placement_list"}

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {"SharedSet": frozenset({"name"})}

TOOL = Tool(
    name="manage_shared_negative_lists",
    description=(
        "Shared exclusion lists. CREATE: items [{name, type KEYWORD (default) | PLACEMENT | ACCOUNT_KEYWORD | BRAND}]; "
        "ACCOUNT_KEYWORD is the account's own negative list (one per account; add keywords with manage_negative_keywords "
        "level ACCOUNT). CREATE type BRAND with brands [{id, name}] from find_brands makes a brand list; ADD_BRANDS / "
        "REMOVE_BRANDS: items [{shared_set_id, brands}] change one. RENAME: items [{shared_set_id, name}]. REMOVE: items "
        "[{shared_set_id}], permanent. A brand list is excluded from a campaign with manage_targeting (kind BRAND_LIST, "
        "brand_list_id), never ATTACH. ATTACH / DETACH: items [{shared_set_id, campaign_id}] links or unlinks a list and a "
        "campaign; leave campaign_id out to attach the account's negative list or a placement list to the whole account. "
        "Add keywords or placements to a list with manage_negative_keywords level SHARED_SET." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["CREATE", "RENAME", "REMOVE", "ATTACH", "DETACH", "ADD_BRANDS", "REMOVE_BRANDS"]},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "type": {"type": "string", "enum": list(LIST_TYPES)},
                                   "brands": {"type": "array", "items": {"type": "object", "properties": {
                                       "id": {"type": "string"}, "name": {"type": "string"}}, "required": ["id"]}},
                                   "shared_set_id": {"type": "string"}, "campaign_id": {"type": "string"}},
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "operation", "items"],
    },
)


#: A brand's id as Google gives it: a knowledge-graph id such as /g/11v9yks6t9, or digits.
_BRAND_ID = re.compile(r"/[a-z]/[\w-]+|\d+")


def _brands(item: dict[str, Any]) -> list[tuple[str, str]]:
    """(brand id, name) of each brand an item gives; a bare id is accepted, a name from find_brands is better."""
    out = []
    for brand in item.get("brands") or []:
        brand_id = str(brand.get("id") if isinstance(brand, dict) else brand).strip()
        if not _BRAND_ID.fullmatch(brand_id):
            raise ValueError("Each brand is {id, name} as find_brands returned it.")
        out.append((brand_id, str((brand.get("name") if isinstance(brand, dict) else "") or f"brand {brand_id}")))
    if not out:
        raise ValueError("Give brands: a list of {id, name} from find_brands.")
    return out


def _brand_member(cid: str, parent: str, shared: str, brand_id: str, name: str, index: int) -> ItemChange:
    return ItemChange(resource="shared_criterion", key=f"customers/{cid}/sharedCriteria/{shared}~-{index + 1}", operation="CREATE",
                      fields={"shared_set": parent, "brand.entity_id": brand_id}, entity="Brand in a brand list", name=name,
                      labels={"brand.entity_id": "brand"}, shown_as={brand_id: name})


def _brands_in(client: Any, cid: str, rn: str) -> dict[str, Any]:
    """Brand id -> its shared criterion, for each brand in the list."""
    rows = _search(client, cid, "SELECT shared_criterion.resource_name, shared_criterion.brand.entity_id, "
                   f"shared_criterion.brand.display_name FROM shared_criterion WHERE shared_criterion.shared_set = '{rn}' "
                   "AND shared_criterion.type = 'BRAND'")
    return {str(r.shared_criterion.brand.entity_id): r.shared_criterion for r in rows}


#: A list's type in words, for a refusal.
TYPE_WORDS = {"NEGATIVE_KEYWORDS": "negative keyword", "NEGATIVE_PLACEMENTS": "placement exclusion",
              "ACCOUNT_LEVEL_NEGATIVE_KEYWORDS": "account negative keyword"}


def _add_brands(client: Any, cid: str, rn: str, shared: str, item: dict[str, Any], start: int,
                skipped: list[dict[str, Any]]) -> list[ItemChange]:
    """New brands in a brand list; a brand already there is skipped and said so."""
    kind = str(_area.current(client, cid, "shared_set", rn, ["type"]).get("type") or "")
    if kind in ("", *_engine.UNSET_ENUMS):
        raise ValueError(f"List {shared} was not found in this account.")
    if kind != "BRANDS":
        raise ValueError(f"List {shared} is a {TYPE_WORDS.get(kind, kind.lower().replace('_', ' '))} list; brands go only in "
                         "a brand list (CREATE type BRAND).")
    there, given, out = set(_brands_in(client, cid, rn)), set(), []
    for brand_id, name in _brands(item):
        if brand_id in there or brand_id in given:
            skipped.append({"shared_set_id": shared, "brand_id": brand_id, "name": name,
                            "reason": "already in the list" if brand_id in there else "given twice"})
            continue
        given.add(brand_id)
        out.append(_brand_member(cid, rn, shared, brand_id, name, start + len(out)))
    return out


def _remove_brands(client: Any, cid: str, rn: str, shared: str, item: dict[str, Any]) -> list[ItemChange]:
    there = _brands_in(client, cid, rn)
    out = []
    for brand_id, _ in _brands(item):
        if brand_id not in there:
            raise ValueError(f"Brand {brand_id} is not in this list.")
        out.append(ItemChange(resource="shared_criterion", key=str(there[brand_id].resource_name), operation="REMOVE",
                              entity="Brand in a brand list", name=str(there[brand_id].brand.display_name or f"brand {brand_id}")))
    return out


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
    if operation not in ("CREATE", "RENAME", "REMOVE", "ATTACH", "DETACH", "ADD_BRANDS", "REMOVE_BRANDS"):
        raise ValueError("operation must be CREATE, RENAME, REMOVE, ATTACH, DETACH, ADD_BRANDS or REMOVE_BRANDS.")
    changes: list[ItemChange] = []
    pending: list[tuple[ItemChange, _area.Parts]] = []
    skipped: list[dict[str, Any]] = []
    for index, item in enumerate(_area.items_of(arguments)):
        if operation == "CREATE":
            name = str(item.get("name") or "").strip()
            if not name:
                raise ValueError("A new list needs a name.")
            kind = str(item.get("type") or "KEYWORD").upper()
            if kind not in LIST_TYPES:
                raise ValueError(f"type must be {', '.join(LIST_TYPES)}.")
            brands = _brands(item) if kind == "BRAND" else []
            parent = f"customers/{cid}/sharedSets/-{index + 1}"
            changes.append(ItemChange(resource="shared_set", key=parent, operation="CREATE", temp_id=bool(brands),
                                      fields={"name": name, "type": LIST_TYPES[kind]}, entity="Shared exclusion list", name=name,
                                      labels={"type": ""}))
            changes += [_brand_member(cid, parent, str(-(index + 1)), b, n, i) for i, (b, n) in enumerate(brands)]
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
        if operation == "ADD_BRANDS":
            changes += _add_brands(client, cid, rn, shared, item, len(changes), skipped)
            continue
        if operation == "REMOVE_BRANDS":
            changes += _remove_brands(client, cid, rn, shared, item)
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
    return _area.respond(client, arguments, cid, changes, {"skipped": skipped} if skipped else None,
                         atomic=operation == "CREATE" and any(c.temp_id for c in changes))
