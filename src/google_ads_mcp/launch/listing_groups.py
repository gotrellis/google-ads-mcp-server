"""Product-group trees: Shopping listing groups, Performance Max listing filters, and the "matches no product" check.

A tree is ``None`` (all products) or ``{"dimension": str, "children": [node]}``; a node is ``{"value": str | None,
"bid": float | None, "excluded": bool, "dimension"?, "level"?, "index"?, "children"?}``. ``value: None`` is "Everything
else". A node without a ``dimension`` splits along its parent's. Items come out in tree order (parents before children)
with temporary ids from ``_Ids``, so the same tree always gives the same request.

A tree read from Google (``read_tree``) has the same shape, with each node's resource name as ``id`` (the root too: a
root with no children is the single group "All products"). ``change`` applies SPLIT / EXCLUDE / INCLUDE / UNSPLIT to it
and ``rebuild_items`` removes each changed node (and, for UNSPLIT, everything under it, children first) and recreates it,
with its new children, in one request; ``replace_items`` removes a whole tree and builds a new one in one request.
Remove-and-rebuild is Google's way to change listing groups (research/03 §2.11, research/02 §3.4).

A non-retail Performance Max asset group filters pages instead: ``{"pages": [{"url_contains": [...]} | {"labels":
[...]}]}``. Each entry is one filter (its conditions all have to match); a page matching any filter serves. Google keeps
every page filter a root of its own (listing_source WEBPAGE, PAGE_FEED_FILTER_HAS_PARENT), all of one kind.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .. import settings
from ..tools import _engine, _planning
from ..tools._area import micros, status
from ..tools._engine import ItemChange
from .tree import _Ids, _rn

MAX_DEPTH = 6  # splits below "All products"; with it as level 1 Google allows 7 levels (LISTING_GROUP_TREE_TOO_DEEP)
CHUNK = 200  # values per lookup query
LEVELS = tuple(f"LEVEL{n}" for n in range(1, 6))
INDEXES = tuple(f"INDEX{n}" for n in range(5))
CONDITIONS, CHANNELS = ("NEW", "REFURBISHED", "USED"), ("ONLINE", "LOCAL")

# dimension -> (case_value member, field holding the value)
MEMBERS = {
    "brand": ("product_brand", "value"), "category": ("product_category", "category_id"),
    "item_id": ("product_item_id", "value"), "condition": ("product_condition", "condition"),
    "custom_label": ("product_custom_attribute", "value"), "product_type": ("product_type", "value"),
    "channel": ("product_channel", "channel"),
}
_WORDS = {"item_id": "item ID", "custom_label": "custom label", "product_type": "product type"}


@dataclass
class _Node:
    path: str
    dimension: str | None  # None for the root
    value: str | None
    level: str | None
    index: str | None
    bid: Any
    excluded: bool
    parent: int | None  # position in the flat list
    leaf: bool
    id: str | None = None  # the resource name of a node read from Google
    keep: dict[str, Any] = field(default_factory=dict)  # a Shopping group's status and URL options, carried over


def _word(dimension: str) -> str:
    return _WORDS.get(dimension, dimension)


def _name(dimension: str, value: str | None) -> str:
    return f"{_word(dimension)} '{value}'" if value is not None else f"{_word(dimension)} (everything else)"


def _flatten(tree: dict[str, Any] | None) -> list[_Node]:
    """The tree's nodes, parents before children, each checked on its own. Raises in words naming the node."""
    if tree is None or (tree.get("id") and not tree.get("children")):  # a read tree's root with no children
        # A read root's bid is the one an UNSPLIT gave it (None otherwise).
        return [_Node("all products", None, None, None, None, (tree or {}).get("bid"), False, None, True, (tree or {}).get("id"),
                      (tree or {}).get("keep") or {})]
    if not tree.get("children"):
        raise ValueError("The product groups split all products but list no groups.")
    out = [_Node("all products", None, None, None, None, None, False, None, False, tree.get("id"), tree.get("keep") or {})]

    def walk(node: dict[str, Any], me: int, own_dim: str | None, ancestors: tuple[str, ...], depth: int) -> None:
        children = node.get("children") or []
        path = out[me].path
        if depth > MAX_DEPTH:
            raise ValueError(f"The product groups go {depth + 1} levels deep, counting All products as the first; "
                             f"the most is {MAX_DEPTH + 1}.")
        dims = {c.get("dimension") or own_dim for c in children}
        if len(dims) > 1:
            raise ValueError(f"{path} is split by both {' and '.join(sorted(_word(str(d)) for d in dims))}; "
                             "the groups of one split must all use the same dimension.")
        dim = dims.pop()
        if dim not in MEMBERS:
            raise ValueError(f"{path} is split by '{dim}'; use one of {', '.join(MEMBERS)}.")
        if sum(c.get("value") is None for c in children) != 1:
            raise ValueError(f"{path} is split but has {'no' if all(c.get('value') is not None for c in children) else 'more than one'}"
                             " 'Everything else' group; it needs exactly one (value null).")
        # Google's level rule: an "Everything else" node of category/product type cannot be split by the same dimension
        # again (another dimension is fine).
        if own_dim == dim and node.get("value") is None and me and dim in ("category", "product_type"):
            raise ValueError(f"{path} cannot be split further by {_word(dim)}.")
        same = sum(a == dim for a in ancestors)
        indexes = [c["index"] for c in children if c.get("index")]
        for child in children:
            value = child.get("value")
            if value is not None:
                value = str(value).strip()
                if not value:
                    raise ValueError(f"{path} has a group with an empty value; use null for 'Everything else'.")
            here = f"{path} > {_name(dim, value)}" if me else _name(dim, value)
            value = _check_value(dim, value, here)
            level = child.get("level") if dim in ("category", "product_type") else None
            if dim in ("category", "product_type"):
                expected = LEVELS[same] if same < len(LEVELS) else None
                if expected is None:
                    raise ValueError(f"{here}: {_word(dim)} has only {len(LEVELS)} levels.")
                if (level or expected) != expected:
                    raise ValueError(f"{here}: {_word(dim)} levels must go in order starting at LEVEL1 "
                                     f"(this one is {level}, expected {expected}).")
                level = expected
            index = (child.get("index") or (indexes[0] if indexes else None)) if dim == "custom_label" else None
            if dim == "custom_label" and index not in INDEXES:
                raise ValueError(f"{here}: a custom label needs its index, one of {', '.join(INDEXES)}.")
            grand = child.get("children") or []
            excluded = settings.switch(child.get("excluded"), "excluded")
            if grand and excluded:
                raise ValueError(f"{here} is excluded and split; only a last group can be excluded.")
            out.append(_Node(here, dim, value, level, index, child.get("bid"), excluded, me, not grand, child.get("id"),
                             child.get("keep") or {}))
            if grand:
                walk(child, len(out) - 1, dim, ancestors + (dim,), depth + 1)

    out[0].dimension = None
    walk({"children": tree["children"]}, 0, tree.get("dimension"), (), 1)
    return out


def scope_dimension(f: Any) -> tuple[dict[str, Any], str]:
    """One dimension of a campaign's inventory filter (listing scope), ``{dimension, value, level? | index?}``, checked
    as a product group's: Google's dimension message, and its name in words."""
    dim = str((f or {}).get("dimension") or "") if isinstance(f, dict) else ""
    if dim not in MEMBERS:
        raise ValueError(f"An inventory filter's dimension is one of {', '.join(MEMBERS)}.")
    value = _check_value(dim, str(f.get("value") or "").strip() or None, "The inventory filter")
    if value is None:
        raise ValueError(f"The inventory filter's {_word(dim)} needs a value.")
    member, attr = MEMBERS[dim]
    info: dict[str, Any] = {attr: int(value) if dim == "category" else value}
    if f.get("level") or f.get("index"):
        info["level" if dim in ("category", "product_type") else "index"] = f.get("level") or f.get("index")
    return {member: info}, _name(dim, value)


def _check_value(dimension: str, value: str | None, where: str) -> str | None:
    if value is None:
        return None
    if dimension == "condition":
        value = value.upper()
        if value not in CONDITIONS:
            raise ValueError(f"{where}: a condition is one of {', '.join(CONDITIONS)}.")
    elif dimension == "channel":
        value = value.upper()
        if value not in CHANNELS:
            raise ValueError(f"{where}: a channel is one of {', '.join(CHANNELS)}.")
    elif dimension == "category" and not value.isdigit():
        raise ValueError(f"{where}: a category is its Google product category ID, a number.")
    return value


def validate(tree: dict[str, Any] | None, *, manual_cpc: bool) -> None:
    """Raise ``ValueError`` in words if the tree could not be sent."""
    for n in _flatten(tree):
        if n.bid is None:
            continue
        if not n.leaf:
            raise ValueError(f"{n.path} is split, so it cannot have a bid; bids go only on the last groups of a branch.")
        if n.excluded:
            raise ValueError(f"{n.path} is excluded, so it cannot have a bid.")
        if not manual_cpc:
            raise ValueError(f"{n.path} has a bid, but bids on product groups apply only with Manual CPC bidding.")


def _case_value(n: _Node, prefix: str) -> dict[str, Any]:
    if n.dimension is None:
        return {}
    member, attr = MEMBERS[n.dimension]
    base = f"{prefix}case_value.{member}"
    extra = {f"{base}.level": n.level} if n.level else {f"{base}.index": n.index} if n.index else {}
    if n.value is None:
        return extra or {base: {}}
    return {f"{base}.{attr}": int(n.value) if n.dimension == "category" else n.value, **extra}


def _items(cid: str, ids: _Ids, owner_key: str, tree: dict[str, Any] | None, *, resource: str, segment: str,
           make: Any) -> list[ItemChange]:
    nodes = _flatten(tree)
    owner = owner_key.rsplit("/", 1)[-1]
    keys = [_rn(cid, segment, f"{owner}~{ids.next()}") for _ in nodes]
    return [make(n, keys[i], keys[n.parent] if n.parent is not None else None) for i, n in enumerate(nodes)]


def _criterion(n: _Node, key: str, parent: str | None, ad_group_key: str, manual_cpc: bool,
               default_bid_micros: int | None) -> ItemChange:
    fields: dict[str, Any] = {"ad_group": ad_group_key, "status": "ENABLED",
                              "listing_group.type": "UNIT" if n.leaf else "SUBDIVISION"}
    if parent:
        fields["listing_group.parent_ad_group_criterion"] = parent
    fields.update(_case_value(n, "listing_group."))
    if n.excluded:
        fields["negative"] = True
    elif n.leaf and manual_cpc:
        if n.bid is not None:
            fields["cpc_bid_micros"] = micros(n.bid, f"the bid for {n.path}")
        elif default_bid_micros:
            fields["cpc_bid_micros"] = default_bid_micros
        else:
            raise ValueError(f"{n.path} needs a bid (there is no default bid to use).")
    # A split or excluded group keeps only its status: URL options serve on positive last groups.
    keep = n.keep if n.leaf and not n.excluded else {k: v for k, v in n.keep.items() if k == "status"}
    fields.update(keep)
    return ItemChange(resource="ad_group_criterion", key=key, operation="CREATE", fields=fields,
                      name=f"product group {n.path}", temp_id=not n.leaf,
                      write_only=["url_custom_parameters"] if "url_custom_parameters" in keep else [])


def _filter(n: _Node, key: str, parent: str | None, asset_group_key: str) -> ItemChange:
    kind = "SUBDIVISION" if not n.leaf else "UNIT_EXCLUDED" if n.excluded else "UNIT_INCLUDED"
    fields: dict[str, Any] = {"asset_group": asset_group_key, "type": kind, "listing_source": "SHOPPING"}
    if parent:
        fields["parent_listing_group_filter"] = parent
    fields.update(_case_value(n, ""))
    return ItemChange(resource="asset_group_listing_group_filter", key=key, operation="CREATE", fields=fields,
                      name=f"product filter {n.path}", temp_id=not n.leaf)


def _no_bids(tree: dict[str, Any] | None) -> None:
    """Performance Max filters have no bid, status or URL options: refuse them in words rather than drop them."""
    for n in _flatten(tree):
        if n.bid is not None:
            raise ValueError(f"{n.path} has a bid; Performance Max product filters take no bids.")
        if n.keep:
            raise ValueError(f"{n.path} sets a status or URL options; Performance Max product filters have neither "
                             "(exclude a group with excluded: true).")


def ad_group_items(cid: str, ids: _Ids, ad_group_key: str, tree: dict[str, Any] | None, *, manual_cpc: bool,
                   default_bid_micros: int | None = None) -> list[ItemChange]:
    """Shopping: the ad group's ``listing_group`` criteria. A positive last group takes its own bid, else the default."""
    validate(tree, manual_cpc=manual_cpc)
    return _items(cid, ids, ad_group_key, tree, resource="ad_group_criterion", segment="adGroupCriteria",
                  make=lambda n, key, parent: _criterion(n, key, parent, ad_group_key, manual_cpc, default_bid_micros))


#: A page filter's condition: the answer's key -> (Google's condition field, the words a card uses).
PAGE_CONDITIONS = {"url_contains": ("url_contains", "pages whose URL contains"),
                   "labels": ("custom_label", "pages with the page feed label")}


def is_pages(tree: Any) -> bool:
    """Whether a filter answer is page filters (a non-retail asset group) rather than a product tree."""
    return isinstance(tree, dict) and "pages" in tree


def _page_words(key: str, values: list[str]) -> str:
    return f"{PAGE_CONDITIONS[key][1]} " + " and ".join(f'"{v}"' for v in values)


def _page_items(cid: str, ids: _Ids, asset_group_key: str, tree: dict[str, Any]) -> list[ItemChange]:
    """One root filter per entry of ``tree["pages"]``, checked as Google checks them."""
    pages = tree.get("pages")
    if not isinstance(pages, list) or set(tree) != {"pages"}:
        raise ValueError("Page filters are {pages: [{url_contains: [text]} or {labels: [page feed label]}]}.")
    out, kinds, seen = [], set(), set()
    owner = asset_group_key.rsplit("/", 1)[-1]
    for i, page in enumerate(pages):
        given = [k for k in PAGE_CONDITIONS if isinstance(page, dict) and page.get(k)]
        if len(given) != 1:
            raise ValueError(f"Page filter {i + 1} takes url_contains or labels, one of them.")
        key = given[0]
        raw = page[key] if isinstance(page[key], list) else [page[key]]
        values = [str(v).strip() for v in raw]
        if not all(values):
            raise ValueError(f"Page filter {i + 1} has an empty condition.")
        if tuple(sorted(values)) in seen:
            raise ValueError(f"Page filter {i + 1} repeats another; Google takes each page filter once.")
        seen.add(tuple(sorted(values)))
        kinds.add(key)
        words = _page_words(key, values)
        out.append(ItemChange(
            resource="asset_group_listing_group_filter", key=_rn(cid, "assetGroupListingGroupFilters", f"{owner}~{ids.next()}"),
            operation="CREATE", entity="Page filter", name=f"Page filter: {words}",
            fields={"asset_group": asset_group_key, "type": "UNIT_INCLUDED", "listing_source": "WEBPAGE",
                    "case_value.webpage.conditions": [{PAGE_CONDITIONS[key][0]: v} for v in values]},
            labels={"asset_group": "", "listing_source": "", "case_value.webpage.conditions": "", "type": "serves on"},
            shown_as={"UNIT_INCLUDED": words}, write_only=["case_value.webpage.conditions"]))
    if len(kinds) > 1:
        raise ValueError("Google takes page filters of one kind in an asset group: all by URL text or all by page feed label.")
    return out


def read_pages(client: Any, cid: str, asset_group_key: str) -> list[ItemChange]:
    """The removes of an asset group's page filters, named in words."""
    query = ("SELECT asset_group_listing_group_filter.resource_name, asset_group_listing_group_filter.case_value.webpage.conditions "
             f"FROM asset_group_listing_group_filter WHERE asset_group_listing_group_filter.asset_group = '{asset_group_key}' "
             "AND asset_group_listing_group_filter.listing_source = 'WEBPAGE'")
    service = client.get_service("GoogleAdsService")
    out = []
    for row in _planning.with_retry(lambda: list(service.search(customer_id=cid, query=query))):
        obj = row.asset_group_listing_group_filter
        conditions = list(obj.case_value.webpage.conditions)
        key = "labels" if conditions and not conditions[0].url_contains else "url_contains"
        values = [c.custom_label if key == "labels" else c.url_contains for c in conditions]
        out.append(ItemChange(resource="asset_group_listing_group_filter", key=obj.resource_name, operation="REMOVE",
                              entity="Page filter", name=f"Page filter: {_page_words(key, values)}"))
    return out


def asset_group_items(cid: str, ids: _Ids, asset_group_key: str, tree: dict[str, Any] | None) -> list[ItemChange]:
    """Performance Max: the asset group's listing filters, a product tree (retail) or page filters (``is_pages``). No
    bids; an excluded group is an excluded unit."""
    if is_pages(tree):
        return _page_items(cid, ids, asset_group_key, tree)
    _no_bids(tree)
    return _items(cid, ids, asset_group_key, tree, resource="asset_group_listing_group_filter",
                  segment="assetGroupListingGroupFilters", make=lambda n, key, parent: _filter(n, key, parent, asset_group_key))


#: Where a tree lives: owner segment -> (resource, path prefix to listing_group fields, parent field, segment of nodes)
_TREES = {
    "adGroups": ("ad_group_criterion", "listing_group.", "listing_group.parent_ad_group_criterion", "adGroupCriteria"),
    "assetGroups": ("asset_group_listing_group_filter", "", "parent_listing_group_filter", "assetGroupListingGroupFilters"),
}
_DIMENSION = {member: dim for dim, (member, _) in MEMBERS.items()}
#: What a recreated Shopping group carries over from the one it replaces (D59: nothing Google allows is dropped).
KEPT = ("status", "final_url_suffix", "tracking_url_template", "url_custom_parameters")
_UNSET = (None, "", 0, "UNSPECIFIED", "UNKNOWN")


def _read_node(obj: Any, prefix: str, parent_field: str) -> tuple[dict[str, Any], str]:
    """One listing group read from Google as a tree node, and its parent's resource name ("" for the root)."""
    group = obj.listing_group if prefix else obj
    case = group.case_value
    member = type(case).pb(case).WhichOneof("dimension")
    if member and member not in _DIMENSION:
        raise ValueError(f"A product group is set by {member.removeprefix('product_').replace('_', ' ')}, which this "
                         "tool can't rebuild; change this tree in Google Ads.")
    node: dict[str, Any] = {"id": obj.resource_name, "dimension": _DIMENSION.get(member), "value": None, "bid": None,
                            "children": []}
    if member:
        attr = MEMBERS[node["dimension"]][1]
        value = _engine._plain(getattr(getattr(case, member), attr))
        node["value"] = None if value in _UNSET else str(value)
        for extra in ("level", "index"):
            got = _engine._plain(getattr(getattr(case, member), extra, None))
            if got not in _UNSET:
                node[extra] = got
    kind = _engine._plain(group.type_)
    node["excluded"] = bool(obj.negative) if prefix else kind == "UNIT_EXCLUDED"
    node["bid_micros"] = int(getattr(obj, "cpc_bid_micros", 0) or 0)
    if prefix:
        state = _engine._plain(obj.status)
        node["keep"] = _kept({"status": state if state in ("ENABLED", "PAUSED") else None,
                              "final_url_suffix": obj.final_url_suffix or None, "tracking_template": obj.tracking_url_template or None,
                              "custom_parameters": [{"key": p.key, "value": p.value} for p in obj.url_custom_parameters] or None},
                             "A product group")
    return node, _engine._get(obj, parent_field) or ""


def read_tree(client: Any, cid: str, owner_key: str) -> dict[str, Any] | None:
    """The product groups of a Shopping ad group (``.../adGroups/..``) or the product filters of a Performance Max asset
    group (``.../assetGroups/..``) as a tree with ids; None when it has none. Siblings are in resource-name order, so
    the same tree always gives the same request."""
    resource, prefix, parent_field, _ = _TREES[owner_key.split("/")[2]]
    values = [f"case_value.{member}.{attr}" for member, attr in MEMBERS.values()]
    values += ["case_value.product_category.level", "case_value.product_type.level", "case_value.product_custom_attribute.index"]
    fields = [f"{prefix}type", parent_field, *(prefix + v for v in values)]
    if prefix:
        fields += ["negative", "cpc_bid_micros", *KEPT]
        where = f"{resource}.ad_group = '{owner_key}' AND {resource}.type = 'LISTING_GROUP' AND {resource}.status != 'REMOVED'"
    else:
        where = f"{resource}.asset_group = '{owner_key}' AND {resource}.listing_source = 'SHOPPING'"
    query = f"SELECT {resource}.resource_name, {', '.join(f'{resource}.{f}' for f in fields)} FROM {resource} WHERE {where}"
    service = client.get_service("GoogleAdsService")
    rows = _planning.with_retry(lambda: list(service.search(customer_id=cid, query=query)))
    nodes: dict[str, tuple[dict[str, Any], str]] = {}
    for row in rows:
        obj = getattr(row, resource)
        nodes[obj.resource_name] = _read_node(obj, prefix, parent_field)
    root = None
    for rn in sorted(nodes):
        node, parent = nodes[rn]
        if parent in nodes:
            nodes[parent][0]["children"].append(node)
        elif not parent:
            root = node
    for node, _ in nodes.values():
        # Google may leave an "Everything else" group's empty dimension out: it splits like its siblings.
        known = next((c["dimension"] for c in node["children"] if c["dimension"]), None)
        for child in node["children"]:
            child["dimension"] = child["dimension"] or known
    if root is not None:
        root["dimension"] = root["children"][0]["dimension"] if root["children"] else None
    return root


def find(tree: dict[str, Any] | None, node_id: str) -> dict[str, Any] | None:
    """The node of a read tree with this resource name."""
    stack = [tree] if tree else []
    while stack:
        node = stack.pop()
        if node.get("id") == node_id:
            return node
        stack += node.get("children") or []
    return None


def _new(node: dict[str, Any]) -> dict[str, Any]:
    """A group the caller gives, without what marks a node read from Google (an id would make it look existing)."""
    out = {k: v for k, v in node.items() if k not in ("id", "bid_micros", "keep")}
    if isinstance(node.get("children"), list):
        out["children"] = [_new(c) if isinstance(c, dict) else c for c in node["children"]]
    return out


def _kept(given: dict[str, Any], where: str) -> dict[str, Any]:
    """The status and URL options set in ``given`` (the launch's keys: tracking_template, final_url_suffix,
    custom_parameters), in Google's shape, built by ``settings.url_options``; an empty one sets nothing."""
    if (old := [k for k in ("tracking_url_template", "url_custom_parameters") if k in given]):
        raise ValueError(f"{where}: {' and '.join(old)} are now tracking_template and custom_parameters.")
    out: dict[str, Any] = {"status": status(given["status"])} if given.get("status") else {}
    try:
        built = settings.url_options(given)[0]
    except ValueError as error:
        raise ValueError(f"{where}: {error}") from None
    return {**out, **{path: value for path, value in built.items() if value}}


def _inherit(node: dict[str, Any], keep: dict[str, Any], where: str) -> None:
    """A new group takes its split parent's status and URL options, except what the person set on it."""
    node["keep"] = {**keep, **_kept(node, where)}
    for child in node.get("children") or []:
        _inherit(child, node["keep"], where)


def _children_first(node: dict[str, Any]) -> list[str]:
    """The ids of a read node and everything under it, every child before its parent."""
    return [*(rn for child in node.get("children") or [] for rn in _children_first(child)), node["id"]]


def change(tree: dict[str, Any], node_id: str, action: str, *, split: Any = None, bid: float | None = None,
           manual_cpc: bool = False) -> None:
    """Apply one SPLIT, EXCLUDE, INCLUDE or UNSPLIT to a read tree, refusing in words what Google would refuse, naming
    the node by its path. SPLIT makes a last group a split one with ``split``'s groups plus an "Everything else" group;
    under Manual CPC its new groups take ``bid``, else the split group's own bid. INCLUDE under Manual CPC needs
    ``bid``. UNSPLIT turns a split group back into one group (``bid`` under Manual CPC); what was under it is kept as
    ``dropped`` for ``rebuild_items`` to remove first."""
    flat = _flatten(tree)
    n = next(n for n in flat if n.id == node_id)
    source = find(tree, node_id)
    where = n.path[:1].upper() + n.path[1:]
    if action == "UNSPLIT":
        if n.leaf:
            raise ValueError(f"{where} isn't split.")
        if manual_cpc and bid is None:
            raise ValueError(f"{where}: under Manual CPC the merged product group needs its bid; give cpc_bid.")
        if not manual_cpc and bid is not None:
            raise ValueError(f"{where}: bids on product groups apply only with Manual CPC bidding; leave cpc_bid out.")
        paths = {x.id: x.path for x in flat}
        source["dropped"] = [(rn, paths[rn]) for rn in _children_first(source)[:-1]]
        source["children"], source["excluded"], source["bid"] = [], False, bid
        if n.parent is None:
            source["dimension"] = None
        return
    if not n.leaf:
        raise ValueError(f"{where} is split into groups; {action.lower()} one of its last groups instead.")
    if action == "SPLIT":
        if n.excluded:
            raise ValueError(f"{where} is excluded; include it again before splitting it.")
        if not isinstance(split, dict) or not isinstance(split.get("children"), list) or not split["children"]:
            raise ValueError(f"{where}: give split as {{dimension, children: [{{value, bid?, excluded?}}]}}.")
        dimension = split.get("dimension")
        if not all(isinstance(c, dict) for c in split["children"]):
            raise ValueError(f"{where}: each group of the split is an object with its value.")
        children = [{**_new(c), "dimension": c.get("dimension") or dimension} for c in split["children"]]
        if all(c.get("value") is not None for c in children):
            children.append({"value": None, "dimension": dimension})
        if not manual_cpc and bid is not None:
            raise ValueError(f"{where}: bids on product groups apply only with Manual CPC bidding; leave cpc_bid out.")
        for child in children:
            _inherit(child, source.get("keep") or {}, where)
        default = bid if bid is not None else (source.get("bid_micros") or 0) / 1_000_000 or None
        for child in children:
            if manual_cpc and child.get("bid") is None and not child.get("excluded") and not child.get("children"):
                child["bid"] = default
        source["children"] = children
        if n.parent is None:  # a node's own dimension is how it was split from its parent; the root's is its groups'
            source["dimension"] = dimension
    elif action == "EXCLUDE":
        if n.parent is None:
            raise ValueError("All products can't be excluded; pause the ad group or asset group instead.")
        if n.excluded:
            raise ValueError(f"{where} is already excluded.")
        if bid is not None:
            raise ValueError(f"{where}: an excluded product group takes no bid; leave cpc_bid out.")
        source["excluded"] = True
    elif action == "INCLUDE":
        if not n.excluded:
            raise ValueError(f"{where} isn't excluded.")
        if manual_cpc and bid is None:
            raise ValueError(f"{where}: under Manual CPC an included product group needs its bid; give cpc_bid.")
        source["excluded"], source["bid"] = False, bid
    else:
        raise ValueError(f"Unknown action {action!r}.")


def one_per_branch(tree: dict[str, Any], node_ids: set[str]) -> None:
    """Refuse, in words, a node under another one this call changes: a change rebuilds its node, and an UNSPLIT removes
    what is under it, so a second change on that branch would be lost (or leave nothing to rebuild)."""
    flat = _flatten(tree)
    for n in flat:
        up = n.parent if n.id in node_ids else None
        while up is not None:
            if flat[up].id in node_ids:
                raise ValueError(f"{n.path[:1].upper() + n.path[1:]} is under {flat[up].path}, which this call also "
                                 "changes; send one change per branch of the tree in a call.")
            up = flat[up].parent


def rebuild_items(cid: str, ids: _Ids, owner_key: str, tree: dict[str, Any], changed: set[str], *,
                  manual_cpc: bool) -> list[ItemChange]:
    """The whole tree checked as at launch, then one request's items: each changed node removed, then recreated with its
    new children under the same parent (parents before children)."""
    resource, _, _, segment = _TREES[owner_key.split("/")[2]]
    shopping = resource == "ad_group_criterion"
    if shopping:
        validate(tree, manual_cpc=manual_cpc)
    else:
        _no_bids(tree)
    nodes = _flatten(tree)
    owner = owner_key.rsplit("/", 1)[-1]
    keys = [n.id if n.id and n.id not in changed else _rn(cid, segment, f"{owner}~{ids.next()}") for n in nodes]
    removes, creates = [], []
    for i, n in enumerate(nodes):
        if n.id and n.id not in changed:
            continue
        if n.id:
            for rn, path in [*(find(tree, n.id).get("dropped") or []), (n.id, n.path)]:  # what was under it first
                removes.append(_remove(resource, rn, path))
        parent = keys[n.parent] if n.parent is not None else None
        creates.append(_criterion(n, keys[i], parent, owner_key, manual_cpc, None) if shopping
                       else _filter(n, keys[i], parent, owner_key))
    return removes + creates


def _remove(resource: str, rn: str, path: str) -> ItemChange:
    shopping = resource == "ad_group_criterion"
    word = "product group" if shopping else "product filter"
    return ItemChange(resource=resource, key=rn, operation="REMOVE", entity=word.capitalize(), name=f"{word} {path}",
                      reads=["status"] if shopping else [])


def replace_items(cid: str, ids: _Ids, owner_key: str, old: dict[str, Any] | None, new: Any, *, manual_cpc: bool,
                  default_bid_micros: int | None = None, old_pages: list[ItemChange] = ()) -> list[ItemChange]:
    """One request replacing a whole tree: ``old_pages`` (``read_pages``) and every node of ``old`` (a read tree, or
    None) removed, every child before its parent, then ``new`` (a tree as at launch, None for one group of all products,
    or page filters) checked and created as at launch. A new Shopping group may set its status and URL options, and
    passes them to the groups under it."""
    if new is not None and not isinstance(new, dict):
        raise ValueError("tree is null (one group of all products) or {dimension, children: [{value, ...}]}.")
    resource = _TREES[owner_key.split("/")[2]][0]
    if is_pages(new):
        if resource == "ad_group_criterion":
            raise ValueError("Page filters are for Performance Max asset groups; a Shopping ad group filters products.")
        if old is not None:
            raise ValueError("This asset group filters Merchant Center products (retail); page filters are for an asset "
                             "group without a product feed.")
        return [*old_pages, *_page_items(cid, ids, owner_key, new)]
    removes = list(old_pages)
    if old is not None:
        paths = {n.id: n.path for n in _flatten(old)}
        removes += [_remove(resource, rn, paths[rn]) for rn in _children_first(old)]
    if new is not None:
        new = _new(new)
        _inherit(new, {}, "The new product groups")
    creates = (ad_group_items(cid, ids, owner_key, new, manual_cpc=manual_cpc, default_bid_micros=default_bid_micros)
               if resource == "ad_group_criterion" else asset_group_items(cid, ids, owner_key, new))
    return removes + creates


def column(n: _Node) -> str | None:
    """The ``shopping_product`` column a node's value can be looked up in; None when it can't be (category IDs)."""
    if n.dimension == "custom_label":
        return f"custom_attribute{n.index[-1]}"
    if n.dimension == "product_type":
        return f"product_type_level{n.level[-1]}"
    return None if n.dimension == "category" else {"item_id": "item_id"}.get(n.dimension, n.dimension)


def _literal(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def unmatched_values(client: Any, cid: str, tree: dict[str, Any] | None, *, merchant_id: str, feed_label: str | None,
                     cache: dict) -> dict[str, list[str]]:
    """``shopping_product`` column -> the tree's values no product in the feed has (custom label indexes and product type
    levels are columns of their own). One query per column, stopping once all are seen.

    Category groups are skipped: ``shopping_product`` holds category names, not the IDs a group is set by.
    Text is compared exactly (values come from the feed). Answers are kept in ``cache``.
    """
    if not str(merchant_id).isdigit():
        raise ValueError("The Merchant Center ID is a number.")
    wanted: dict[tuple[str, str], list[str]] = {}
    for n in _flatten(tree):
        if n.value is not None and (col := column(n)):
            wanted.setdefault((n.dimension, col), [])
            if n.value not in wanted[(n.dimension, col)]:
                wanted[(n.dimension, col)].append(n.value)
    service = client.get_service("GoogleAdsService")
    out: dict[str, list[str]] = {}
    for (dimension, col), values in wanted.items():
        key = (cid, str(merchant_id), feed_label, col, tuple(values))
        if key not in cache:
            left = dict.fromkeys(values)
            for start in range(0, len(values), CHUNK):
                chunk = values[start:start + CHUNK]
                where = [f"shopping_product.merchant_center_id = {int(merchant_id)}"]
                if feed_label:
                    where.append(f"shopping_product.feed_label = {_literal(feed_label)}")
                where.append(f"shopping_product.{col} IN ({', '.join(_literal(v) for v in chunk)})")
                query = f"SELECT shopping_product.{col} FROM shopping_product WHERE {' AND '.join(where)}"
                todo = set(chunk)
                for row in service.search(customer_id=cid, query=query):
                    seen = getattr(row.shopping_product, col)
                    todo.discard(str(getattr(seen, "name", seen)))
                    if not todo:
                        break
                for v in chunk:
                    if v not in todo:
                        left.pop(v, None)
            cache[key] = list(left)
        if cache[key]:
            out.setdefault(col, []).extend(cache[key])
    return out
