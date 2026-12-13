"""Tool: manage_keywords — add keywords, change their status, bid or landing page, or remove them.

Google can't change a keyword's text or match type in place: that is adding the new keyword and removing (or
pausing) the old one. Adding a keyword already in the ad group is skipped, so a retry never makes a duplicate.
Negative keywords are ``manage_negative_keywords``.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area, _engine
from ._engine import ItemChange

MATCH_TYPES = ("EXACT", "PHRASE", "BROAD")
LABELS = {"cpc_bid_micros": "max CPC", "final_urls": "landing page", "keyword.text": "keyword",
          "keyword.match_type": "match type", "ad_group": "ad group"}

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {"AdGroupCriterion": frozenset({"status", "cpc_bid_micros", "final_urls"})}

TOOL = Tool(
    name="manage_keywords",
    description=(
        "Keywords in ad groups. CREATE: ad_group_id, text, match_type (EXACT/PHRASE/BROAD), optional cpc_bid and "
        "final_url; keywords already in the ad group are skipped. UPDATE (ad_group_id + criterion_id): status "
        "(ENABLED/PAUSED), cpc_bid, final_url. REMOVE (ad_group_id + criterion_id): can't be undone, pausing is the "
        "safer choice. Text and match type can't change in place: add the new keyword and remove or pause the old one. "
        "Money in the account's currency." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["CREATE", "UPDATE", "REMOVE"], "description": "Default UPDATE."},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "ad_group_id": {"type": "string"},
                        "criterion_id": {"type": "string"},
                        "text": {"type": "string"},
                        "match_type": {"type": "string", "enum": list(MATCH_TYPES)},
                        "status": {"type": "string", "enum": ["ENABLED", "PAUSED"]},
                        "cpc_bid": {"type": "number"},
                        "final_url": {"type": "string"},
                    },
                    "required": ["ad_group_id"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def existing_keywords(client: Any, cid: str, ad_group: str) -> dict[tuple[str, str], str]:
    """(text lowercased, match type) -> resource name of each keyword in the ad group that isn't removed."""
    query = (
        "SELECT ad_group_criterion.resource_name, ad_group_criterion.keyword.text, ad_group_criterion.keyword.match_type "
        f"FROM ad_group_criterion WHERE ad_group_criterion.ad_group = '{ad_group}' AND ad_group_criterion.type = 'KEYWORD' "
        "AND ad_group_criterion.negative = FALSE AND ad_group_criterion.status != 'REMOVED'"
    )
    service = client.get_service("GoogleAdsService")
    out = {}
    for row in service.search(customer_id=cid, query=query):
        keyword = row.ad_group_criterion.keyword
        match = getattr(keyword.match_type, "name", keyword.match_type)
        out[(str(keyword.text).lower(), str(match))] = str(row.ad_group_criterion.resource_name)
    return out


def _url(value: Any) -> list[str]:
    url = str(value).strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("final_url must be a full web address (https://...).")
    return [url]


def _bid_warnings(client: Any, cid: str, ad_group: str, fields: dict[str, Any], seen: dict[str, tuple[str, int]]) -> list[str]:
    if "cpc_bid_micros" not in fields:
        return []
    note = _area.bid_note(_area.bidding_of(client, cid, ad_group=ad_group, seen=seen)[0])
    return [note] if note else []


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "UPDATE").upper()
    if operation not in ("CREATE", "UPDATE", "REMOVE"):
        raise ValueError("operation must be CREATE, UPDATE or REMOVE.")
    changes: list[ItemChange] = []
    skipped: list[dict[str, Any]] = []
    known: dict[str, set[tuple[str, str]]] = {}
    seen: dict[str, tuple[str, int]] = {}
    for index, item in enumerate(_area.items_of(arguments)):
        ad_group_id = _area.digits(item.get("ad_group_id"), "ad_group_id")
        ad_group = f"customers/{cid}/adGroups/{ad_group_id}"
        if operation == "CREATE":
            text = str(item.get("text") or "").strip()
            match = str(item.get("match_type") or "").upper()
            if not text or match not in MATCH_TYPES:
                raise ValueError("A new keyword needs text and match_type (EXACT, PHRASE or BROAD).")
            if len(text) > 80 or len(text.split()) > 10:
                raise ValueError(f"'{text[:30]}' is over 80 characters or 10 words.")
            if ad_group not in known:
                known[ad_group] = existing_keywords(client, cid, ad_group)
            there = known[ad_group].get((text.lower(), match))
            if there is not None:
                skipped.append({"ad_group_id": ad_group_id, "text": text, "match_type": match, "reason": "already in the ad group",
                                **({"criterion_id": there.rsplit("~", 1)[-1], "item_key": there} if there else {})})
                continue
            known[ad_group][(text.lower(), match)] = ""  # added by this call
            fields: dict[str, Any] = {"ad_group": ad_group, "status": "ENABLED", "keyword.text": text, "keyword.match_type": match}
            if item.get("cpc_bid") is not None:
                fields["cpc_bid_micros"] = _area.micros(item["cpc_bid"], "cpc_bid")
            if item.get("final_url"):
                fields["final_urls"] = _url(item["final_url"])
            changes.append(ItemChange(resource="ad_group_criterion", key=f"customers/{cid}/adGroupCriteria/{ad_group_id}~-{index + 1}",
                                      operation="CREATE", fields=fields, entity="Keyword", name=f"{text} ({match.lower()})",
                                      labels=LABELS, warnings=_bid_warnings(client, cid, ad_group, fields, seen)))
            continue
        criterion_id = _area.digits(item.get("criterion_id"), "criterion_id")
        key = f"customers/{cid}/adGroupCriteria/{ad_group_id}~{criterion_id}"
        if operation == "REMOVE":
            changes.append(ItemChange(resource="ad_group_criterion", key=key, operation="REMOVE", entity="Keyword",
                                      name_field="keyword.text", reads=["status"],
                                      warnings=["Removing a keyword can't be undone; pausing keeps it and its history."]))
            continue
        if item.get("text") or item.get("match_type"):
            raise ValueError("A keyword's text and match type can't change in place: add the new keyword and remove or "
                             "pause the old one.")
        fields = {}
        if item.get("status") is not None:
            fields["status"] = _area.status(item["status"])
        if item.get("cpc_bid") is not None:
            fields["cpc_bid_micros"] = _area.micros(item["cpc_bid"], "cpc_bid")
        if item.get("final_url"):
            fields["final_urls"] = _url(item["final_url"])
        if not fields:
            raise ValueError(f"Keyword {criterion_id}: nothing to change.")
        changes.append(ItemChange(resource="ad_group_criterion", key=key, operation="UPDATE", fields=fields, entity="Keyword",
                                  name_field="keyword.text", labels=LABELS, warnings=_bid_warnings(client, cid, ad_group, fields, seen)))
    if skipped:  # how each existing keyword stands (paused, its ad group paused...), so the caller can act on it
        state = _engine.read_state(client, cid, [s["item_key"] for s in skipped if s.get("item_key")])
        for skip in skipped:
            if skip.get("item_key") in state:
                skip["state"] = state[skip["item_key"]]
    return _area.respond(client, arguments, cid, changes, {"skipped": skipped} if skipped else None)
