"""Tool: manage_asset_groups — Performance Max asset groups: pause, enable, remove, rename, change their landing page,
display paths and URL options; pause or enable one asset in a group; add or remove their text (headlines, long
headlines, descriptions, business name) and their signals (search themes, audiences).

Text keeps the launch's minimums and limits (``launch.performance_max``): removing below a minimum is refused unless the
same call adds the replacement, and new text and its link go in one all-or-nothing request with the asset-group links
together (Google checks minimums over consecutive asset-group operations). Images, logos and videos are placed with
manage_assets.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from mcp.types import TextContent, Tool

from .. import settings
from ..launch import performance_max as pmax
from ..launch.assets import Launch
from ..launch.tree import _text
from . import _area, _media
from ._engine import ItemChange
from .manage_assets import _Reads, _status

#: Google's field type -> (what one is called, (fewest, most), characters): the launch's numbers.
TEXTS = {field_type: (label, bounds, chars) for field_type, label, bounds, chars in pmax.TEXTS.values()}
TEXTS["BUSINESS_NAME"] = ("business name", (1, 1), pmax.BUSINESS_NAME_CHARS)
SIGNALS = ("SEARCH_THEME", "AUDIENCE")
SIGNAL_READS = ("search_theme.text", "audience.audience")
KINDS = (*TEXTS, *SIGNALS)
AUDIENCE_KEYS = (*pmax.SEGMENTS, "audience")
#: The text kinds in words for the tool's description, from the launch's numbers.
_TEXT_RULES = ", ".join(
    f"{ft} ({'exactly 1' if lo == hi else f'{lo}-{hi}'}, <= {chars}"
    + (f", one <= {pmax.SHORT_DESCRIPTION_CHARS}" if ft == "DESCRIPTION" else "") + ")"
    for ft, (_, (lo, hi), chars) in TEXTS.items())

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {
    "AssetGroup": frozenset({"status", "name", "final_urls", "final_mobile_urls", "path1", "path2", "tracking_url_template",
                             "final_url_suffix", "url_custom_parameters"}),
    "AssetGroupAsset": frozenset({"status"}),
}
#: What a person calls the asset group fields on a change line.
LABELS = {"name": "name", "status": "status", "final_urls": "final URLs", "final_mobile_urls": "mobile final URLs",
          "path1": "display path 1", "path2": "display path 2", "tracking_url_template": "tracking template",
          "final_url_suffix": "final URL suffix", "url_custom_parameters": "custom parameters"}

TOOL = Tool(
    name="manage_asset_groups",
    description=(
        "Performance Max asset groups. items: [{asset_group_id, status ENABLED/PAUSED/REMOVED (permanent, alone), name, "
        "final_urls, final_mobile_urls ([] clears), path1, path2 (display paths, <= "
        f"{pmax.PATH_CHARS} characters; \"\" clears), tracking_template, final_url_suffix, custom_parameters "
        "[{key, value}]}] changes the group, only the fields given; [{asset_group_id, action PAUSE/ENABLE, asset_id, "
        "field_type (HEADLINE, MARKETING_IMAGE, YOUTUBE_VIDEO...)}] pauses or enables one asset in it; "
        f"[{{asset_group_id, kind, action ADD/REMOVE, ...}}] for its text and signals. Text kinds (how many, characters): "
        f"{_TEXT_RULES}; the business name goes on the campaign when it uses brand guidelines. ADD with text, REMOVE "
        "with asset_id; text can't be edited, so replace it with a REMOVE and an ADD in the same call (needed at a "
        f"minimum). kind SEARCH_THEME: ADD with text (<= {pmax.SEARCH_THEME_WORDS} words, <= {pmax.MAX_SEARCH_THEMES} "
        "per group); kind AUDIENCE: ADD with one of user_list, user_interest, custom_audience or audience (its id); "
        "REMOVE either with signal_id (asset_group_signal). Images, logos and videos: use manage_assets (level "
        "ASSET_GROUP)." + _area.PREVIEW_NOTE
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
                        "status": {"type": "string", "enum": ["ENABLED", "PAUSED", "REMOVED"]},
                        "name": {"type": "string"},
                        "final_urls": {"type": "array", "items": {"type": "string"}},
                        "final_mobile_urls": {"type": "array", "items": {"type": "string"}},
                        "path1": {"type": "string"},
                        "path2": {"type": "string"},
                        "tracking_template": {"type": "string"},
                        "final_url_suffix": {"type": "string"},
                        "custom_parameters": {"type": "array", "items": {"type": "object", "properties": {
                            "key": {"type": "string"}, "value": {"type": "string"}}}},
                        "kind": {"type": "string", "enum": list(KINDS)},
                        "action": {"type": "string", "enum": ["ADD", "REMOVE", "PAUSE", "ENABLE"]},
                        "field_type": {"type": "string", "description": "PAUSE / ENABLE: the asset's place in the group."},
                        "text": {"type": "string", "description": "ADD text or SEARCH_THEME: the new text."},
                        "asset_id": {"type": "string", "description": "REMOVE text, PAUSE / ENABLE: the linked asset's id."},
                        "signal_id": {"type": "string", "description": "REMOVE SEARCH_THEME / AUDIENCE: the signal's id."},
                        **{key: {"type": "string"} for key in AUDIENCE_KEYS},
                    },
                    "required": ["asset_group_id"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)

MOVED = ("Place or remove an existing asset (or an image, logo or video) with manage_assets (level ASSET_GROUP); here, "
         "add new text with kind, action ADD and text.")


def _plural(count: int, label: str) -> str:
    return f"{count} {label}{'' if count == 1 else 's'}"


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _check_texts(reads: _Reads, group: str, where: str, asked: list[tuple[str, str, str]]) -> bool:
    """Google's minimums and limits for the group's text after ``asked`` ((ADD|REMOVE, field type, text | asset)).
    True when the call adds and removes text on the group: those items may only work together."""
    rows = reads._rows(f"SELECT asset_group_asset.field_type, asset_group_asset.asset, asset.text_asset.text FROM "
                       f"asset_group_asset WHERE asset_group_asset.asset_group = '{group}' AND "
                       "asset_group_asset.status != 'REMOVED'")
    now = [(r.asset_group_asset.field_type.name, r.asset_group_asset.asset, r.asset.text_asset.text) for r in rows
           if getattr(r, "asset_group_asset", None)]
    removed = {(ft, value) for action, ft, value in asked if action == "REMOVE"}  # one asset may be linked as two kinds
    before = Counter(ft for ft, _, _ in now)
    after = Counter(ft for ft, asset, _ in now if (ft, asset) not in removed)
    after.update(ft for action, ft, _ in asked if action == "ADD")
    for field_type in sorted({ft for _, ft, _ in asked}):
        label, (fewest, most), _ = TEXTS[field_type]
        if after[field_type] < fewest and after[field_type] < before[field_type]:
            raise ValueError(f"{_capital(where)}: this would leave {_plural(after[field_type], label)}; Google needs at "
                             f"least {fewest}. Add the new one in the same call to replace it.")
        if after[field_type] > most and after[field_type] > before[field_type]:
            raise ValueError(f"{_capital(where)}: Google takes at most {_plural(most, label)} in an asset group; this "
                             f"would make {after[field_type]}.")
    if any(ft == "DESCRIPTION" for _, ft, _ in asked):
        left = [text for ft, asset, text in now if ft == "DESCRIPTION" and (ft, asset) not in removed]
        left += [text for action, ft, text in asked if action == "ADD" and ft == "DESCRIPTION"]
        if left and not any(len(text) <= pmax.SHORT_DESCRIPTION_CHARS for text in left):
            raise ValueError(f"{_capital(where)}: at least one description must be {pmax.SHORT_DESCRIPTION_CHARS} "
                             "characters or fewer; this would leave none.")
    return {"ADD", "REMOVE"} <= {action for action, _, _ in asked}


def _check_themes(reads: _Reads, group: str, where: str, added: int, removed: int) -> None:
    rows = reads._rows(f"SELECT asset_group_signal.resource_name, asset_group_signal.search_theme.text FROM "
                       f"asset_group_signal WHERE asset_group_signal.asset_group = '{group}'")
    total = sum(1 for r in rows if getattr(getattr(r, "asset_group_signal", None), "search_theme", None)
                and r.asset_group_signal.search_theme.text) + added - removed
    if total > pmax.MAX_SEARCH_THEMES:
        raise ValueError(f"{_capital(where)}: Google takes at most {pmax.MAX_SEARCH_THEMES} search themes in an asset "
                         f"group; this would make {total}.")


#: The item keys of a change to the asset group itself.
GROUP_KEYS = ("status", "name", "final_urls", "final_mobile_urls", "path1", "path2", *settings.URL_OPTIONS)


def _group_change(client: Any, cid: str, group: str, item: dict[str, Any]) -> ItemChange:
    """A change to the asset group itself: its status, name, landing pages, display paths, URL options; or its removal."""
    where = f"Asset group {group.rsplit('/', 1)[-1]}"
    if item.get("status") is not None and _area.status(item["status"], ("ENABLED", "PAUSED", "REMOVED")) == "REMOVED":
        if any(item.get(k) is not None for k in GROUP_KEYS if k != "status"):
            raise ValueError(f"{where}: an asset group being removed takes no other change.")
        return _area.removal(client, cid, group, "asset group")
    fields: dict[str, Any] = {}
    if item.get("status") is not None:
        fields["status"] = _area.status(item["status"])
    if item.get("name") is not None:
        fields["name"] = settings.text(item["name"], f"{where}: the name", pmax.NAME_CHARS)
    if item.get("final_urls") is not None:
        fields["final_urls"] = settings.urls(item["final_urls"], where)
    if item.get("final_mobile_urls") is not None:  # [] clears them
        fields["final_mobile_urls"] = settings.urls(item["final_mobile_urls"], where) if item["final_mobile_urls"] else []
    for path in ("path1", "path2"):
        if item.get(path) is not None:
            fields[path] = settings.text(item[path], f"{where}: {path}", pmax.PATH_CHARS) if item[path] != "" else None
    if "path1" in fields or "path2" in fields:  # Google: path 2 only with a path 1
        now = {} if {"path1", "path2"} <= fields.keys() else _area.current(client, cid, "asset_group", group, ["path1", "path2"])
        path1, path2 = fields.get("path1", now.get("path1")), fields.get("path2", now.get("path2"))
        if path2 and not path1:
            raise ValueError(f"{where}: path 2 needs path 1.")
    fields.update(settings.url_options(item)[0])
    if not fields:
        raise ValueError(f"{where}: nothing to change.")
    return ItemChange(resource="asset_group", key=group, operation="UPDATE", fields=fields, entity="Asset group",
                      name_field="name", labels=LABELS)


def _link_status(cid: str, group: str, item: dict[str, Any], action: str) -> tuple[ItemChange, _area.Parts]:
    """One asset in the group paused or turned back on (its link; it still counts toward the group's minimums)."""
    asset_id = _area.digits(item.get("asset_id"), "asset_id")
    field_type = str(item.get("field_type") or "").upper()
    if not field_type.replace("_", "").isalpha():
        raise ValueError("PAUSE and ENABLE need asset_id and field_type, the asset's place in the group (e.g. HEADLINE, "
                         "MARKETING_IMAGE, YOUTUBE_VIDEO).")
    key = f"customers/{cid}/assetGroupAssets/{group.rsplit('/', 1)[-1]}~{asset_id}~{field_type}"
    words = TEXTS[field_type][0] if field_type in TEXTS else _media.SHAPE_WORDS.get(field_type, field_type.lower().replace("_", " "))
    return (_status("asset_group_asset", key, action, "Asset group asset"),
            [(f"customers/{cid}/assets/{asset_id}", "Asset"), f" ({words}) in ", (group, "asset group")])


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    items = _area.items_of(arguments)
    for item in items:
        if item.get("add_asset_id") or item.get("remove_asset_id"):
            raise ValueError(MOVED)
    groups = [f"customers/{cid}/assetGroups/{_area.digits(item.get('asset_group_id'), 'asset_group_id')}" for item in items]
    found = _area.names(client, cid, groups) if any(item.get("kind") for item in items) else {}
    reads, launch = _Reads(client, cid), Launch(cid)
    statuses: list[ItemChange] = []
    links: dict[str, pmax._Links] = {}
    removes: list[ItemChange] = []
    signals: list[ItemChange] = []
    asked: dict[str, list[tuple[str, str, str]]] = {}
    pending: list[tuple[ItemChange, _area.Parts]] = []  # removed text, named by what it says
    themes: dict[str, list[int]] = {}  # group -> [search themes added, removed]
    for index, (item, group) in enumerate(zip(items, groups, strict=True)):
        group_id = group.rsplit("/", 1)[-1]
        kind, action = str(item.get("kind") or "").upper(), str(item.get("action") or "").upper()
        if action in ("PAUSE", "ENABLE"):
            change, parts = _link_status(cid, group, item, action)
            statuses.append(change)
            pending.append((change, parts))
            continue
        if not kind:
            statuses.append(_group_change(client, cid, group, item))
            continue
        if kind not in KINDS or action not in ("ADD", "REMOVE"):
            raise ValueError(f"kind must be one of {', '.join(KINDS)}, with action ADD or REMOVE.")
        where, ref = _area.called(found, group, "asset group"), f"items[{index}]"
        if kind in TEXTS:
            label, _, chars = TEXTS[kind]
            if kind == "BUSINESS_NAME" and reads.group_campaign(group)[1]:
                raise ValueError(f"{_capital(where)}: its campaign uses brand guidelines, so the business name is set on "
                                 "the campaign (manage_assets, kind BUSINESS_NAME, level CAMPAIGN), not the asset group.")
            if action == "ADD":
                text = _text(item.get("text"), f"{_capital(where)}: the {label}", chars)
                owner = links.setdefault(group, pmax._Links(launch, group, group=True, where=where))
                owner.add(launch.text(text, ref), kind, f"{label} '{text}'", ref)
                asked.setdefault(group, []).append(("ADD", kind, text))
            else:
                asset_id = _area.digits(item.get("asset_id"), "asset_id")
                removes.append(ItemChange(resource="asset_group_asset", operation="REMOVE", reads=["status"], ref=ref,
                                          key=f"customers/{cid}/assetGroupAssets/{group_id}~{asset_id}~{kind}",
                                          entity="Asset group asset"))
                asset = f"customers/{cid}/assets/{asset_id}"
                pending.append((removes[-1], [(asset, label), f" in {where}"]))
                asked.setdefault(group, []).append(("REMOVE", kind, asset))
            continue
        count = themes.setdefault(group, [0, 0])
        if action == "REMOVE":
            signal_id = _area.digits(item.get("signal_id"), "signal_id")
            key = f"customers/{cid}/assetGroupSignals/{group_id}~{signal_id}"
            now = _area.current(client, cid, "asset_group_signal", key, list(SIGNAL_READS))
            if not now:
                raise ValueError(f"Signal {signal_id} was not found in {where}.")
            theme = now.get("search_theme.text")
            if (kind == "SEARCH_THEME") != bool(theme):
                raise ValueError(f"Signal {signal_id} in {where} is {'a search theme' if theme else 'an audience signal'}, "
                                 f"not {'a search theme' if kind == 'SEARCH_THEME' else 'an audience signal'}.")
            name = f"search theme '{theme}'" if theme else f"audience signal {signal_id}"
            signals.append(ItemChange(resource="asset_group_signal", operation="REMOVE", ref=ref, key=key,
                                      reads=list(SIGNAL_READS), entity="Asset group signal", name=f"{name} in {where}"))
            count[1] += kind == "SEARCH_THEME"
            continue
        answers = ({"search_themes": [item.get("text")]} if kind == "SEARCH_THEME"
                   else {"audience_signals": [{k: item[k] for k in AUDIENCE_KEYS if item.get(k)}]})
        for change in pmax._signals(launch, group, answers, where, ref):  # the launch's checks and Audience scoping
            change.ref = ref
            signals.append(change)
        count[0] += kind == "SEARCH_THEME"
    keep_together = False
    for group, group_asked in asked.items():
        keep_together = _check_texts(reads, group, _area.called(found, group, "asset group"), group_asked) or keep_together
    for group, (added, removed) in themes.items():
        if added:
            _check_themes(reads, group, _area.called(found, group, "asset group"), added, removed)
    _area.name_all(client, cid, pending)
    # Google's order: new text first, then every asset-group link together, then signals (each after its Audience).
    group_links = [*removes, *(link for owner in links.values() for link in owner.items)]
    changes = [*statuses, *launch.assets, *group_links, *signals]
    return _area.respond(client, arguments, cid, changes, {"keep_together": True} if keep_together else None,
                         atomic=len(changes) > len(statuses))
