"""Tool: manage_product_groups — Shopping product group bids, and splitting, excluding and including product groups of a
Shopping ad group or product filters of a Performance Max asset group.

A bid is a plain update. A listing group can't be edited in place (research/03 §2.11, research/02 §3.4): SPLIT, EXCLUDE
and INCLUDE read the current tree, then remove the group and recreate it (with its new groups) in one all-or-nothing
request. The tree is checked as at launch (``launch.listing_groups``).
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

ACTIONS = ("BID", "SPLIT", "EXCLUDE", "INCLUDE")

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {"AdGroupCriterion": frozenset({"cpc_bid_micros"})}

TOOL = Tool(
    name="manage_product_groups",
    description=(
        "Product groups of a Shopping ad group (ad_group_id + criterion_id) or product filters of a Performance Max "
        "asset group (asset_group_id + filter_id). items: [{ad_group_id | asset_group_id, criterion_id | filter_id, "
        "action BID (default) / SPLIT / EXCLUDE / INCLUDE, cpc_bid?, split?}]. BID sets a Shopping product group's max "
        "CPC (account currency); Performance Max filters take no bids. SPLIT turns a last group into groups by one "
        "dimension: split {dimension brand/category/item_id/condition/custom_label/product_type/channel, children "
        "[{value, bid?, excluded?, level?, index?}]}; an 'Everything else' group is added when none is given (value "
        "null), and under Manual CPC new groups take cpc_bid or the split group's bid. New groups keep the split group's status "
        "and URL options (final_url_suffix, tracking_url_template, url_custom_parameters) unless a child sets its own. "
        "EXCLUDE stops a last group "
        "serving; INCLUDE brings an excluded one back (with cpc_bid under Manual CPC). Find them with search on "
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
                                  "final_url_suffix?, tracking_url_template?, url_custom_parameters?}]}."},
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


def _node(cid: str, item: dict[str, Any]) -> tuple[str, str, str]:
    """(owner key, node key, the refusal when the node isn't in its owner's tree) of one item."""
    if item.get("asset_group_id") is not None and item.get("ad_group_id") is not None:
        raise ValueError("Give ad_group_id (a Shopping product group) or asset_group_id (a Performance Max product "
                         "filter), not both.")
    if item.get("asset_group_id") is not None:
        group = _area.digits(item.get("asset_group_id"), "asset_group_id")
        node = _area.digits(item.get("filter_id"), "filter_id")
        return (f"customers/{cid}/assetGroups/{group}", f"customers/{cid}/assetGroupListingGroupFilters/{group}~{node}",
                f"Product filter {node} was not found in asset group {group}.")
    ad_group = _area.digits(item.get("ad_group_id"), "ad_group_id")
    node = _area.digits(item.get("criterion_id"), "criterion_id")
    return (f"customers/{cid}/adGroups/{ad_group}", f"customers/{cid}/adGroupCriteria/{ad_group}~{node}",
            f"Product group {node} was not found in ad group {ad_group}.")


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    changes: list[ItemChange] = []
    seen: dict[str, tuple[str, int]] = {}
    trees: dict[str, list[dict[str, Any]]] = {}  # owner -> its SPLIT / EXCLUDE / INCLUDE items
    named: set[str] = set()
    for item in _area.items_of(arguments):
        action = str(item.get("action") or "BID").upper()
        if action not in ACTIONS:
            raise ValueError(f"action must be one of {', '.join(ACTIONS)}.")
        owner, node, _ = _node(cid, item)
        if "/assetGroups/" in owner and (action == "BID" or item.get("cpc_bid") is not None):
            raise ValueError("Performance Max product filters take no bids.")
        if node in named:  # Google takes one operation per node in a request
            raise ValueError(f"{node.rsplit('~', 1)[-1]} is named twice; one change per product group in a call.")
        named.add(node)
        if action == "BID":
            changes.append(_bid(client, cid, item, seen))
        else:
            trees.setdefault(owner, []).append({**item, "action": action})
    restructured = sum("/adGroups/" in owner for owner in trees)
    if restructured > MAX_AD_GROUPS:
        raise ValueError(f"Google changes the product groups of at most {MAX_AD_GROUPS} ad groups in one request "
                         f"({restructured} given); send the others in another call.")
    try:
        changes += _rebuilt(client, cid, trees, seen)
    except ValueError:
        if arguments.get("validate_only", True) is not False:
            raise
        # The same items passed their preview, so the tree changed since (the group was removed, split or excluded).
        return [TextContent(type="text", text=json.dumps(_engine.stale(cid)))]
    return _area.respond(client, arguments, cid, changes, atomic=bool(trees))


def _rebuilt(client: Any, cid: str, trees: dict[str, list[dict[str, Any]]], seen: dict[str, tuple[str, int]]) -> list[ItemChange]:
    """Each tree read, changed and checked; its removes and recreates."""
    ids, out = _Ids(), []
    for owner, items in trees.items():
        tree = listing_groups.read_tree(client, cid, owner)
        manual = "/adGroups/" in owner and _area.bidding_of(client, cid, ad_group=owner, seen=seen)[0] in _area.USES_BIDS
        changed = set()
        for item in items:
            _, node, missing = _node(cid, item)
            if listing_groups.find(tree, node) is None:
                raise ValueError(missing)
            listing_groups.change(tree, node, item["action"], split=item.get("split"), bid=item.get("cpc_bid"),
                                  manual_cpc=manual)
            changed.add(node)
        out += listing_groups.rebuild_items(cid, ids, owner, tree, changed, manual_cpc=manual)
    return out
