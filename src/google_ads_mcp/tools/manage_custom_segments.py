"""Tool: manage_custom_segments — create a custom segment (audience of search terms, sites, apps or place types).

A custom segment can't ride a launch's all-or-nothing request (``custom_audience_operation`` is not a MutateOperation),
so this tool makes it through the shared engine, which sends ``custom_audience`` items to ``CustomAudienceService``
(``_engine.OWN_SERVICE``): same preview, checksum, outcomes and read-back as every manage tool. A launch then names the
segment by id (``{"custom_audience": "<id>"}``).
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area
from ._engine import ItemChange
from ._planning import with_retry

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {}  # creates custom segments only

TOOL = Tool(
    name="manage_custom_segments",
    description=(
        "Create custom segments (Demand Gen and Performance Max target them). A new custom segment is made with this "
        "tool, then named by id in a launch ({\"custom_audience\": \"<id>\"}). items: "
        "[{action: ADD, name, type (AUTO default, or SEARCH), members: [{kind: KEYWORD | URL | APP | PLACE_CATEGORY, "
        "value}]}]. A keyword is at most 10 words and 80 characters, a URL starts with http(s)://, an app is an Android "
        "package name, a place category is Google's numeric id. A segment with that exact name already in the account "
        "is not created again: its id comes back with reused=true."
        + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "items": {"type": "array", "items": {"type": "object"}},
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)

TYPES = ("AUTO", "SEARCH")  # Google: INTEREST and PURCHASE_INTENT are not allowed for new segments
MAX_KEYWORD_WORDS, MAX_KEYWORD_CHARS, MAX_URL_CHARS = 10, 80, 2048


def _member(entry: Any, where: str) -> dict[str, Any]:
    kind = str(entry.get("kind") or "").upper() if isinstance(entry, dict) else ""
    value = str(entry.get("value") or "").strip() if isinstance(entry, dict) else ""
    if kind not in ("KEYWORD", "URL", "APP", "PLACE_CATEGORY"):
        raise ValueError(f"{where}: a member's kind is KEYWORD, URL, APP or PLACE_CATEGORY.")
    if not value:
        raise ValueError(f"{where}: a {kind} member needs a value.")
    if kind == "KEYWORD" and (len(value.split()) > MAX_KEYWORD_WORDS or len(value) > MAX_KEYWORD_CHARS):
        raise ValueError(f"{where}: keyword '{value[:40]}' is over {MAX_KEYWORD_WORDS} words or {MAX_KEYWORD_CHARS} characters.")
    if kind == "URL" and (not value.startswith(("http://", "https://")) or len(value) > MAX_URL_CHARS):
        raise ValueError(f"{where}: a URL starts with http:// or https:// and is at most {MAX_URL_CHARS} characters.")
    if kind == "PLACE_CATEGORY":
        return {"member_type": kind, "place_category": int(_area.digits(value, f"{where}: a place category id"))}
    return {"member_type": kind, kind.lower(): value}


def _parse(item: dict[str, Any], index: int) -> dict[str, Any]:
    where = f"Item {index + 1}"
    if str(item.get("action") or "").upper() != "ADD":
        raise ValueError(f"{where}: action must be ADD; a segment's members can't be changed afterwards.")
    name = str(item.get("name") or "").strip()
    if not name:
        raise ValueError(f"{where}: a custom segment needs a name.")
    kind = str(item.get("type") or "AUTO").upper()
    if kind not in TYPES:
        raise ValueError(f"{where}: type is AUTO or SEARCH.")
    members = item.get("members")
    if not isinstance(members, list) or not members:
        raise ValueError(f"{where}: a custom segment needs at least one member.")
    return {"name": name, "type_": kind, "members": [_member(m, f"{where} member {i + 1}") for i, m in enumerate(members)]}


def _existing(client: Any, cid: str, names: list[str]) -> dict[str, str]:
    """Name -> id of the enabled segments of exactly these names."""
    quoted = ", ".join("'" + n.replace("\\", "\\\\").replace("'", "\\'") + "'" for n in names)
    query = ("SELECT custom_audience.id, custom_audience.name FROM custom_audience "
             f"WHERE custom_audience.status = 'ENABLED' AND custom_audience.name IN ({quoted})")
    service = client.get_service("GoogleAdsService")
    rows = with_retry(lambda: list(service.search(customer_id=cid, query=query)))
    return {r.custom_audience.name: str(r.custom_audience.id) for r in rows if r.custom_audience.name in names}


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    parsed = [_parse(item, i) for i, item in enumerate(_area.items_of(arguments))]
    names = [p["name"] for p in parsed]
    for name in dict.fromkeys(names):
        if names.count(name) > 1:
            raise ValueError(f"The name '{name}' is asked for twice in this call; a custom segment's name must be unique.")
    found = _existing(client, cid, names)
    reused = [{"item_key": f"customers/{cid}/customAudiences/{found[p['name']]}", "name": p["name"], "id": found[p["name"]],
               "reused": True} for p in parsed if p["name"] in found]
    changes = [
        ItemChange(resource="custom_audience", key=f"customers/{cid}/customAudiences/-{i + 1}", operation="CREATE",
                   fields={"name": p["name"], "type_": p["type_"], "members": p["members"]}, entity="Custom segment",
                   name=p["name"], write_only=["members"], labels={"type_": "type"})
        for i, p in enumerate(p for p in parsed if p["name"] not in found)
    ]
    extra = {"reused": reused, **({"results": reused} if not changes else {})}
    return _area.respond(client, arguments, cid, changes, extra)
