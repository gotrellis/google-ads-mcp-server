"""Tool: manage_product_groups — Shopping product group bids, and splitting, un-splitting, excluding and including
product groups of a Shopping ad group or product filters of a Performance Max asset group, or replacing the whole tree.

A bid is a plain update. A listing group can't be edited in place (research/03 §2.11, research/02 §3.4): SPLIT,
UNSPLIT, EXCLUDE and INCLUDE read the current tree, then remove the group (UNSPLIT: what is under it first) and recreate
it (with its new groups) in one all-or-nothing request; REPLACE_TREE removes the whole tree and builds the new one in
one request. The tree is checked as at launch (``launch.listing_groups``).
"""

from __future__ import annotations

import json
from typing import Any

from mcp.types import TextContent, Tool

from ..launch import listing_groups
from ..launch.shopping import MAX_AD_GROUPS
from ..launch.tree import _Ids
from . import _area, _engine
from ._engine import ItemChange

ACTIONS = ("BID", "SPLIT", "UNSPLIT", "EXCLUDE", "INCLUDE", "REPLACE_TREE")

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py). A product filter's
#: value is changed by rebuilding (REPLACE_TREE, SPLIT, UNSPLIT), Google's way for listing groups.
CHANGES: dict[str, frozenset[str]] = {
    "AdGroupCriterion": frozenset({"cpc_bid_micros"}),
    "AssetGroupListingGroupFilter": frozenset({*(f"case_value.{member}" for member, _ in listing_groups.MEMBERS.values()),
                                               "case_value.webpage"}),
}

TOOL = Tool(
    name="manage_product_groups",
    description=(
        "Product groups of a Shopping ad group (ad_group_id + criterion_id) or product filters of a Performance Max "
        "asset group (asset_group_id + filter_id). items: [{ad_group_id | asset_group_id, criterion_id | filter_id, "
        "action BID (default) / SPLIT / UNSPLIT / EXCLUDE / INCLUDE, cpc_bid?, split?}]. BID sets a Shopping product group's max "
        "CPC (account currency); Performance Max filters take no bids. SPLIT turns a last group into groups by one "
        "dimension: split {dimension brand/category/item_id/condition/custom_label/product_type/channel, children "
        "[{value, bid?, excluded?, level?, index?}]}; an 'Everything else' group is added when none is given (value "
        "null), and under Manual CPC new groups take cpc_bid or the split group's bid. New groups keep the split group's status "
        "and URL options (tracking_template, final_url_suffix, custom_parameters [{key, value}]) unless a child sets its own. "
        "UNSPLIT turns a split group back into one group, removing the groups under it (cpc_bid under Manual CPC). "
        "EXCLUDE stops a last group serving; INCLUDE brings an excluded one back (with cpc_bid under Manual CPC). "
        "REPLACE_TREE {ad_group_id | asset_group_id, tree} replaces the whole tree in one request: for a Shopping ad group "
        "or a retail asset group, tree null is one group of all products, else {dimension, children: [{value (null: Everything else, exactly one per split), bid?, "
        "excluded?, dimension?, children?, status?, URL options?}]}, under Manual CPC a group without bid takes the ad "
        "group's default bid; send it alone for that group. A Performance Max asset group without a product feed filters "
        "pages instead: tree {pages: [{url_contains: [text]} | {labels: [page feed label]}]}, each entry one filter (all "
        "its conditions match), a page matching any serves, all of one kind; [] serves every page; Google needs the "
        "campaign's text customization on, and labels need the page feed on the campaign (manage_assets PAGE_FEED). "
        "Find them with search on "
        "ad_group_criterion where type = LISTING_GROUP, or on asset_group_listing_group_filter." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "ad_group_id": {"type": "string"},
                        "criterion_id": {"type": "string"},
                        "asset_group_id": {"type": "string"},
                        "filter_id": {"type": "string"},
                        "action": {"type": "string", "enum": list(ACTIONS)},
                        "cpc_bid": {"type": "number"},
                        "split": {"type": "object", "description": "SPLIT only: {dimension, children: [{value, bid?, excluded?, status?, "
                                  "tracking_template?, final_url_suffix?, custom_parameters?}]}."},
                        "tree": {"type": ["object", "null"], "description": "REPLACE_TREE only: the whole new tree."},
                    },
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _bid(client: Any, cid: str, item: dict[str, Any], seen: dict[str, tuple[str, int]]) -> ItemChange:
    """A Shopping product group's max CPC: a plain update, as before structural actions existed."""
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
        raise ValueError(f"Product group {criterion} is excluded, so it has no bid; include it again (action INCLUDE) first.")
    note = _area.bid_note(_area.bidding_of(client, cid, ad_group=f"customers/{cid}/adGroups/{ad_group}", seen=seen)[0])
    if note:
        change.warnings.append(note)
    return change


def _owner(cid: str, item: dict[str, Any]) -> str:
    """The Shopping ad group or Performance Max asset group whose tree an item changes."""
    if item.get("asset_group_id") is not None and item.get("ad_group_id") is not None:
        raise ValueError("Give ad_group_id (a Shopping product group) or asset_group_id (a Performance Max product "
                         "filter), not both.")
    if item.get("asset_group_id") is not None:
        return f"customers/{cid}/assetGroups/{_area.digits(item.get('asset_group_id'), 'asset_group_id')}"
    return f"customers/{cid}/adGroups/{_area.digits(item.get('ad_group_id'), 'ad_group_id')}"


def _node(cid: str, item: dict[str, Any]) -> tuple[str, str, str]:
    """(owner key, node key, the refusal when the node isn't in its owner's tree) of one item."""
    owner = _owner(cid, item)
    group = owner.rsplit("/", 1)[-1]
    if "/assetGroups/" in owner:
        node = _area.digits(item.get("filter_id"), "filter_id")
        return (owner, f"customers/{cid}/assetGroupListingGroupFilters/{group}~{node}",
                f"Product filter {node} was not found in asset group {group}.")
    node = _area.digits(item.get("criterion_id"), "criterion_id")
    return (owner, f"customers/{cid}/adGroupCriteria/{group}~{node}", f"Product group {node} was not found in ad group {group}.")


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    changes: list[ItemChange] = []
    seen: dict[str, tuple[str, int]] = {}
    trees: dict[str, list[dict[str, Any]]] = {}  # owner -> its SPLIT / EXCLUDE / INCLUDE items
    named: set[str] = set()
    bids: dict[str, set[str]] = {}  # owner -> the nodes BID items change
    for item in _area.items_of(arguments):
        action = str(item.get("action") or "BID").upper()
        if action not in ACTIONS:
            raise ValueError(f"action must be one of {', '.join(ACTIONS)}.")
        if action == "REPLACE_TREE":
            if "tree" not in item:
                raise ValueError("REPLACE_TREE needs tree: the whole new tree (null for one group of all products).")
            if item.get("cpc_bid") is not None:
                raise ValueError("Performance Max product filters take no bids." if item.get("asset_group_id") is not None
                                 else "REPLACE_TREE takes bids on the groups of tree (bid); leave cpc_bid out.")
            trees.setdefault(_owner(cid, item), []).append({**item, "action": action})
            continue
        owner, node, _ = _node(cid, item)
        if "/assetGroups/" in owner and (action == "BID" or item.get("cpc_bid") is not None):
            raise ValueError("Performance Max product filters take no bids.")
        if node in named:  # Google takes one operation per node in a request
            raise ValueError(f"{node.rsplit('~', 1)[-1]} is named twice; one change per product group in a call.")
        named.add(node)
        if action == "BID":
            changes.append(_bid(client, cid, item, seen))
            bids.setdefault(owner, set()).add(node)
        else:
            trees.setdefault(owner, []).append({**item, "action": action})
    restructured = sum("/adGroups/" in owner for owner in trees)
    if restructured > MAX_AD_GROUPS:
        raise ValueError(f"Google changes the product groups of at most {MAX_AD_GROUPS} ad groups in one request "
                         f"({restructured} given); send the others in another call.")
    try:
        changes += _rebuilt(client, cid, trees, seen, bids)
    except ValueError as exc:
        if arguments.get("validate_only", True) is not False:
            raise
        # The same items passed their preview, so the tree changed since (the group was removed, split or excluded).
        return [TextContent(type="text", text=json.dumps(_engine.stale(cid, str(exc))))]
    return _area.respond(client, arguments, cid, changes, atomic=bool(trees))


def _retail(client: Any, cid: str, asset_group: str) -> bool:
    """Whether an asset group's campaign has a Merchant Center feed (a product tree), not page filters."""
    campaign = _area.current(client, cid, "asset_group", asset_group, ["campaign"]).get("campaign")
    return bool(campaign and _area.current(client, cid, "campaign", campaign, ["shopping_setting.merchant_id"])
                .get("shopping_setting.merchant_id"))


def _rebuilt(client: Any, cid: str, trees: dict[str, list[dict[str, Any]]], seen: dict[str, tuple[str, int]],
             bids: dict[str, set[str]]) -> list[ItemChange]:
    """Each tree read, changed and checked; its removes and recreates. A BID on a group being rebuilt is refused."""
    ids, out = _Ids(), []
    for owner, items in trees.items():
        tree = listing_groups.read_tree(client, cid, owner)
        manual = "/adGroups/" in owner and _area.bidding_of(client, cid, ad_group=owner, seen=seen)[0] in _area.USES_BIDS
        if any(item["action"] == "REPLACE_TREE" for item in items):
            if len(items) > 1 or bids.get(owner):
                raise ValueError("REPLACE_TREE replaces the whole tree; send it alone for that ad group or asset group.")
            default = int(_area.current(client, cid, "ad_group", owner, ["cpc_bid_micros"]).get("cpc_bid_micros") or 0) if manual else 0
            pages = listing_groups.read_pages(client, cid, owner) if "/assetGroups/" in owner else []
            if ("/assetGroups/" in owner and tree is None and not listing_groups.is_pages(items[0]["tree"])
                    and (pages or not _retail(client, cid, owner))):
                raise ValueError("This asset group's campaign has no product feed, so it filters pages, not products: "
                                 "give tree {pages: [{url_contains: [text]} | {labels: [page feed label]}]} ([] serves "
                                 "every page).")
            out += listing_groups.replace_items(cid, ids, owner, tree, items[0]["tree"], manual_cpc=manual,
                                                default_bid_micros=default or None, old_pages=pages)
            continue
        changed = set()
        for item in items:
            _, node, missing = _node(cid, item)
            if listing_groups.find(tree, node) is None:
                raise ValueError(missing)
            changed.add(node)
        listing_groups.one_per_branch(tree, changed | bids.get(owner, set()))
        for item in items:
            node = _node(cid, item)[1]
            listing_groups.change(tree, node, item["action"], split=item.get("split"), bid=item.get("cpc_bid"),
                                  manual_cpc=manual)
        out += listing_groups.rebuild_items(cid, ids, owner, tree, changed, manual_cpc=manual)
    return out
