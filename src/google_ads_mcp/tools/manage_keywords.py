"""Tool: manage_keywords — add keywords, change their status, bid or landing page, or remove them.

Google can't change a keyword's text or match type in place: that is adding the new keyword and removing (or
pausing) the old one. Adding a keyword already in the ad group is skipped, so a retry never makes a duplicate.
REPLACE does that pair in one all-or-nothing request. Negative keywords are ``manage_negative_keywords``.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from .. import settings
from . import _area, _engine
from ._engine import ItemChange

MATCH_TYPES = ("EXACT", "PHRASE", "BROAD")
LABELS = {"cpc_bid_micros": "max CPC", "final_urls": "landing page", "keyword.text": "keyword",
          "keyword.match_type": "match type", "ad_group": "ad group", "final_mobile_urls": "mobile landing page",
          "tracking_url_template": "tracking template", "final_url_suffix": "final URL suffix",
          "url_custom_parameters": "custom parameters"}

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {"AdGroupCriterion": frozenset({
    "status", "cpc_bid_micros", "final_urls", "final_mobile_urls", "tracking_url_template", "final_url_suffix", "url_custom_parameters"})}

TOOL = Tool(
    name="manage_keywords",
    description=(
        "Keywords in ad groups. CREATE: ad_group_id, text, match_type (EXACT/PHRASE/BROAD), optional cpc_bid and "
        "final_url; keywords already in the ad group are skipped. UPDATE (ad_group_id + criterion_id): status "
        "(ENABLED/PAUSED), cpc_bid, final_url. REMOVE (ad_group_id + criterion_id): can't be undone, pausing is the "
        "safer choice. REPLACE (ad_group_id + criterion_id + text and/or match_type): Google can't change a keyword's text "
        "or match type in place, so this adds the new one (same bid, status, landing pages and URL options unless given) and removes the old in one "
        "all-or-nothing step; the new keyword starts without the old one's history. Create and update also take "
        "tracking_template, final_url_suffix, custom_parameters [{key, value}] (\"\" or [] clears), mobile_final_urls. "
        "exempt_policy_keys apply to a create (and a replace's new keyword), not to updates. Money in the account's currency." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["CREATE", "UPDATE", "REMOVE", "REPLACE"], "description": "Default UPDATE."},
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
                        "mobile_final_urls": {"type": "array", "items": {"type": "string"}},
                        "tracking_template": {"type": "string"},
                        "final_url_suffix": {"type": "string"},
                        "custom_parameters": {"type": "array", "items": {"type": "object", "properties": {
                            "key": {"type": "string"}, "value": {"type": "string"}}, "required": ["key", "value"]}},
                    },
                    "required": ["ad_group_id"],
                },
            },
            "exempt_policy_keys": _area.EXEMPT_PROPERTY,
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


def _url_fields(item: dict[str, Any], create: bool) -> dict[str, Any]:
    """Landing page and URL options an item asks for; on a create only what is set (nothing to clear yet)."""
    fields: dict[str, Any] = {}
    if item.get("final_url"):
        fields["final_urls"] = _url(item["final_url"])
    if item.get("mobile_final_urls") is not None:  # [] clears them
        fields["final_mobile_urls"] = [_url(u)[0] for u in item["mobile_final_urls"]]
    fields.update(settings.url_options(item)[0])
    return {p: v for p, v in fields.items() if v is not None} if create else fields


def _bid_warnings(client: Any, cid: str, ad_group: str, fields: dict[str, Any], seen: dict[str, tuple[str, int]]) -> list[str]:
    if "cpc_bid_micros" not in fields:
        return []
    note = _area.bid_note(_area.bidding_of(client, cid, ad_group=ad_group, seen=seen)[0])
    return [note] if note else []


#: What a replaced keyword's successor carries over from it (its own values win).
CARRIED = ("final_urls", "final_mobile_urls", "tracking_url_template", "final_url_suffix", "url_custom_parameters")


def _replace(client: Any, cid: str, ad_group: str, key: str, item: dict[str, Any], known: dict[str, set], seen: dict,
             n: int) -> list[ItemChange]:
    """The new keyword's create and the old one's remove: bid, status, landing pages and URL options carry over unless
    the item gives its own."""
    old = _area.current(client, cid, "ad_group_criterion", key,
                        ["keyword.text", "keyword.match_type", "cpc_bid_micros", "status", *CARRIED])
    if not old.get("keyword.text"):
        raise ValueError(f"Keyword {key.rsplit('~', 1)[-1]} was not found in this ad group.")
    match = str(item.get("match_type") or old["keyword.match_type"]).upper()
    if match not in MATCH_TYPES:
        raise ValueError("match_type must be EXACT, PHRASE or BROAD.")
    kw = settings.keyword({"text": item.get("text") or old["keyword.text"], "match_type": match}, "New keyword")
    text = kw["keyword.text"]
    if (text, match) == (old["keyword.text"], old["keyword.match_type"]):
        raise ValueError("Give a new text or a different match type: this keyword already has both.")
    if ad_group not in known:
        known[ad_group] = existing_keywords(client, cid, ad_group)
    if (text.lower(), match) in known[ad_group]:
        raise ValueError(f"'{text}' ({match.lower()}) is already in the ad group; remove the old keyword with REMOVE instead.")
    known[ad_group][(text.lower(), match)] = ""
    fields: dict[str, Any] = {"ad_group": ad_group, "status": old["status"] if old.get("status") in ("ENABLED", "PAUSED") else "ENABLED", **kw}
    if item.get("cpc_bid") is not None:
        fields["cpc_bid_micros"] = _area.micros(item["cpc_bid"], "cpc_bid")
    elif old.get("cpc_bid_micros"):
        fields["cpc_bid_micros"] = int(old["cpc_bid_micros"])
    fields.update({path: old[path] for path in CARRIED if old.get(path)})
    fields.update(_url_fields(item, True))
    create = ItemChange(resource="ad_group_criterion", key=f"customers/{cid}/adGroupCriteria/{key.split('/')[3].split('~')[0]}~-{n + 1}",
                        operation="CREATE", fields=fields, entity="Keyword", name=f"{text} ({match.lower()})", labels=LABELS,
                        warnings=_bid_warnings(client, cid, ad_group, fields, seen))
    remove = ItemChange(resource="ad_group_criterion", key=key, operation="REMOVE", entity="Keyword", name_field="keyword.text",
                        reads=["status"], warnings=["Replaced by the new keyword in the same step: the old one is removed, and its "
                                                    "history stays with it (the new keyword starts at zero)."])
    return [create, remove]


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "UPDATE").upper()
    if operation not in ("CREATE", "UPDATE", "REMOVE", "REPLACE"):
        raise ValueError("operation must be CREATE, UPDATE, REMOVE or REPLACE.")
    changes: list[ItemChange] = []
    skipped: list[dict[str, Any]] = []
    known: dict[str, set[tuple[str, str]]] = {}
    seen: dict[str, tuple[str, int]] = {}
    for index, item in enumerate(_area.items_of(arguments)):
        ad_group_id = _area.digits(item.get("ad_group_id"), "ad_group_id")
        ad_group = f"customers/{cid}/adGroups/{ad_group_id}"
        if operation == "CREATE":
            match = str(item.get("match_type") or "").upper()
            if not str(item.get("text") or "").strip() or match not in MATCH_TYPES:
                raise ValueError("A new keyword needs text and match_type (EXACT, PHRASE or BROAD).")
            kw = settings.keyword({"text": item["text"], "match_type": match}, "New keyword")
            text = kw["keyword.text"]
            if ad_group not in known:
                known[ad_group] = existing_keywords(client, cid, ad_group)
            there = known[ad_group].get((text.lower(), match))
            if there is not None:
                skipped.append({"ad_group_id": ad_group_id, "text": text, "match_type": match, "reason": "already in the ad group",
                                **({"criterion_id": there.rsplit("~", 1)[-1], "item_key": there} if there else {})})
                continue
            known[ad_group][(text.lower(), match)] = ""  # added by this call
            fields: dict[str, Any] = {"ad_group": ad_group, "status": "ENABLED", **kw}
            if item.get("cpc_bid") is not None:
                fields["cpc_bid_micros"] = _area.micros(item["cpc_bid"], "cpc_bid")
            fields.update(_url_fields(item, True))
            changes.append(ItemChange(resource="ad_group_criterion", key=f"customers/{cid}/adGroupCriteria/{ad_group_id}~-{index + 1}",
                                      operation="CREATE", fields=fields, entity="Keyword", name=f"{text} ({match.lower()})",
                                      labels=LABELS, warnings=_bid_warnings(client, cid, ad_group, fields, seen)))
            continue
        criterion_id = _area.digits(item.get("criterion_id"), "criterion_id")
        key = f"customers/{cid}/adGroupCriteria/{ad_group_id}~{criterion_id}"
        if operation == "REPLACE":
            changes += _replace(client, cid, ad_group, key, item, known, seen, len(changes))
            continue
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
        fields.update(_url_fields(item, False))
        if not fields:
            raise ValueError(f"Keyword {criterion_id}: nothing to change.")
        changes.append(ItemChange(resource="ad_group_criterion", key=key, operation="UPDATE", fields=fields, entity="Keyword",
                                  name_field="keyword.text", labels=LABELS, warnings=_bid_warnings(client, cid, ad_group, fields, seen)))
    if skipped:  # how each existing keyword stands (paused, its ad group paused...), so the caller can act on it
        state = _engine.read_state(client, cid, [s["item_key"] for s in skipped if s.get("item_key")])
        for skip in skipped:
            if skip.get("item_key") in state:
                skip["state"] = state[skip["item_key"]]
    return _area.respond(client, arguments, cid, changes, {"skipped": skipped} if skipped else None, atomic=operation == "REPLACE")
