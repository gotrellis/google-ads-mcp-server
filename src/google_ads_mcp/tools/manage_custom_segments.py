"""Tool: manage_custom_segments — create a custom segment (audience of search terms, sites, apps or place types).

A custom segment can't ride a launch's all-or-nothing request (``custom_audience_operation`` is not a MutateOperation),
so this tool makes it through ``CustomAudienceService``, with ``validate_only`` for the preview. A launch then names the
segment by id (``{"custom_audience": "<id>"}``). Not on the shared engine: it carries Google's ``GoogleAdsService``
mutate only.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from mcp.types import TextContent, Tool

from . import _area, _engine
from ._errors import google_ads_error_message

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
    rows = client.get_service("GoogleAdsService").search(customer_id=cid, query=query)
    return {r.custom_audience.name: str(r.custom_audience.id) for r in rows if r.custom_audience.name in names}


def _id_of(result: Any) -> str:
    return str(result.resource_name).rsplit("/", 1)[-1]


def _text(body: dict[str, Any]) -> list[TextContent]:
    return [TextContent(type="text", text=json.dumps(body))]


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    parsed = [_parse(item, i) for i, item in enumerate(_area.items_of(arguments))]
    found = _existing(client, cid, [p["name"] for p in parsed])
    reused = [{"name": p["name"], "id": found[p["name"]], "reused": True} for p in parsed if p["name"] in found]
    new = [p for p in parsed if p["name"] not in found]
    if not new:
        return _text({"status": "NOTHING_TO_DO", "customer_id": cid, "results": reused,
                      "message": "Every segment already exists; use these ids."})
    operations = [{"create": p} for p in new]
    expected = hashlib.sha256(json.dumps([cid, operations], sort_keys=True).encode()).hexdigest()[:16]
    service = client.get_service("CustomAudienceService")
    validate_only = arguments.get("validate_only", True) is not False
    if not validate_only:
        if not arguments.get("checksum"):
            raise ValueError("A checksum from a validate_only=true call is required to apply.")
        if str(arguments["checksum"]).strip().lower() != expected:
            return _text({"status": "STALE", "customer_id": cid, "results": [],
                          "message": "The segments changed in Google Ads since the preview (or the parameters differ). "
                                     "Nothing was written; preview again."})
    try:
        response = service.mutate_custom_audiences(
            request={"customer_id": cid, "operations": operations, "validate_only": validate_only})
    except Exception as exc:
        refused = _engine._google_refusal(exc)
        if refused is not None:
            raise ValueError("Google refused this change: " + google_ads_error_message(refused)[:300]) from exc
        if validate_only:
            raise
        return _text({"status": "UNKNOWN", "customer_id": cid, "reused": reused,
                      "message": f"Could not confirm whether Google created the segments ({type(exc).__name__}). "
                                 "Preview again before retrying: a segment that exists is then reused."})
    if validate_only:
        return _text({
            "status": "PROPOSED", "validate_only": True, "customer_id": cid, "checksum": expected, "reused": reused,
            "change_items": [{"item": p["name"], "operation": "CREATE", "type": p["type_"],
                              "members": [{k: v for k, v in m.items() if k != "member_type"} | {"kind": m["member_type"]}
                                          for m in p["members"]]} for p in new],
            "message": "Nothing has changed. Show change_items to the user and wait for approval, then call again with "
                       "validate_only=false, the same parameters and this checksum."})
    made = [{"name": p["name"], "id": _id_of(r), "reused": False} for p, r in zip(new, response.results, strict=True)]
    return _text({"status": "APPLIED", "customer_id": cid, "results": [*reused, *made]})
