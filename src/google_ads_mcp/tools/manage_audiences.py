"""Tool: manage_audiences — the account's own audiences: custom segments (search terms, sites, apps, place types),
website visitor lists, combined lists, lookalikes and customer lists (made empty; Customer Match people added and taken
off through ``datamanager``). Make, edit and remove them; target them with ``manage_targeting`` or name them in a launch.

A custom segment can't ride a launch's all-or-nothing request (``custom_audience_operation`` is not a MutateOperation),
so its items go through the shared engine to ``CustomAudienceService`` (``_engine.OWN_SERVICE``), on their own. The
lists are user lists, sent through GoogleAdsService like every other change.
"""

from __future__ import annotations

import json
import re
from typing import Any

from mcp.types import TextContent, Tool

from .. import datamanager, settings
from . import _area, _engine
from ._engine import ItemChange
from ._planning import with_retry

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {
    "CustomAudience": frozenset({"name", "description", "type_", "members"}),
    "UserList": frozenset({"name", "description", "membership_status", "membership_life_span", "eligible_for_search",
                           "rule_based_user_list.flexible_rule_user_list", "rule_based_user_list.prepopulation_status",
                           "logical_user_list.rules", "basic_user_list.actions"}),
}

KINDS = ("CUSTOM_SEGMENT", "REMARKETING_LIST", "COMBINED_AUDIENCE", "LOOKALIKE", "CUSTOMER_LIST")
#: What a person calls each kind, on its change lines.
ENTITY = {"CUSTOM_SEGMENT": "Custom segment", "REMARKETING_LIST": "Website visitor list",
          "COMBINED_AUDIENCE": "Combined list", "LOOKALIKE": "Lookalike audience", "CUSTOMER_LIST": "Customer list"}
MEMBER_ACTIONS = ("ADD_MEMBERS", "REMOVE_MEMBERS")
ACTIONS = ("ADD", "UPDATE", "REMOVE", *MEMBER_ACTIONS)
CONSENT = "Your customers agreed to receive marketing from you"

TOOL = Tool(
    name="manage_audiences",
    description=(
        "The account's own audiences: make, edit or remove them, then target them with manage_targeting (a list as "
        "audience_id, a custom segment as custom_audience_id) or name them in a launch. items: [{kind, action, ...}]; "
        "UPDATE and REMOVE take the id (custom_segment_id, or user_list_id for every list kind); remove is permanent. "
        "CUSTOM_SEGMENT (Demand Gen and Performance Max): ADD {name, type AUTO (default) or SEARCH, description?, "
        "members: [{kind: KEYWORD | URL | APP | PLACE_CATEGORY, value}]}; UPDATE any of name, type, description, members "
        "(members replace the whole list). A keyword is at most 10 words and 80 characters, a URL starts with http(s)://, "
        "an app is an Android package name, a place category is Google's numeric id. A segment of that exact name "
        "already in the account is not made again: its id comes back with reused=true. Custom segments go in a call of "
        "their own. REMARKETING_LIST (website visitors, from the Google tag): ADD {name, description?, urls: [{operator "
        "CONTAINS (default) | EQUALS | STARTS_WITH | ENDS_WITH, value}] (a visit to any of them), exclude_urls? (same "
        "form: people who also visited these are left out, e.g. the order confirmation page), membership_days 1-540 "
        "(default 30), include_past_visitors? (adds the last 30 days' visitors)}; UPDATE any of those (urls and "
        "exclude_urls replace those rules, exclude_urls [] leaves no one out; membership_days alone keeps the rules). "
        "Or a REMARKETING_LIST of people who completed a conversion (e.g. bought): ADD {name, description?, "
        "conversion_action_ids (ids from search on conversion_action), membership_days 1-540 (default 30)}; UPDATE "
        "conversion_action_ids (replaces them) or membership_days. "
        "COMBINED_AUDIENCE (a combination of the account's lists): ADD {name, description?, all_of?, any_of?, none_of?: [user_list_id]}, all_of or any_of "
        "required; UPDATE replaces the combination. LOOKALIKE (Demand Gen): ADD {name, seed_user_list_ids, "
        "expansion_level NARROW | BALANCED | BROAD, country_codes}. CUSTOMER_LIST: ADD {name, description?, "
        "membership_days? 0-540, key_type CONTACT_INFO (default: emails, phones, addresses) or CRM_ID}, made empty. "
        "CUSTOMER_LIST ADD_MEMBERS / REMOVE_MEMBERS {user_list_id, members: [{email_sha256?, phone_sha256? (each one hash or a list; a customer "
        "carries at most 10 emails, phones and an address), "
        "first_name_sha256?, last_name_sha256?, country_code?, postal_code?}], consent_given?}: Customer Match people, "
        "hashed by Qore (SHA-256, 64 lowercase hex; never pass raw emails, phones or names: ask for the file in chat); "
        "an address takes both names, country_code and postal_code. consent_given true only when the person confirms "
        "their customers agreed to receive marketing (without it Google uses only customers outside Europe). Members go "
        "in a call of their own; the preview shows counts only. applied with \"still matching\" means Google took them: "
        "don't send them again. "
        "Every list kind's UPDATE also takes name, description, membership_status OPEN | CLOSED (closed adds no one "
        "new) and eligible_for_search. YouTube viewer lists and Google's own combined segments are made in Google Ads "
        "only: Google's API can't create them."
        + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "items": {"type": "array", "items": {"type": "object", "properties": {
                "kind": {"type": "string", "enum": list(KINDS)},
                "action": {"type": "string", "enum": list(ACTIONS)},
                "custom_segment_id": {"type": "string"}, "user_list_id": {"type": "string"},
                "members": {"type": "array", "items": {"type": "object"}}, "consent_given": {"type": "boolean"},
            }, "required": ["kind", "action"]}},
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)

TYPES = ("AUTO", "SEARCH")  # Google: INTEREST and PURCHASE_INTENT are not allowed for new segments
MAX_KEYWORD_WORDS, MAX_KEYWORD_CHARS, MAX_URL_CHARS = 10, 80, 2048
URL_OPERATORS = ("CONTAINS", "EQUALS", "STARTS_WITH", "ENDS_WITH")
MAX_DAYS, DEFAULT_DAYS = 540, 30
KEY_TYPES = ("CONTACT_INFO", "CRM_ID")  # mobile advertising ids are for App campaigns (out of scope, D61)
#: Combination key -> Google's operator.
LOGIC = {"all_of": "ALL", "any_of": "ANY", "none_of": "NONE"}
#: A website visitor list's rules, as Google reads them: the leaves of rule_based_user_list.flexible_rule_user_list.
RULES = "rule_based_user_list.flexible_rule_user_list."
LOOKALIKE_FIXED = ("seed_user_list_ids", "expansion_level", "country_codes")
LOOKALIKE_KEYS = frozenset({"kind", "action", "name", "description", *LOOKALIKE_FIXED})
#: A kind -> the user list types (v26 UserListType) it changes.
LIST_TYPES = {"REMARKETING_LIST": ("RULE_BASED", "REMARKETING"), "COMBINED_AUDIENCE": ("LOGICAL",),
              "CUSTOMER_LIST": ("CRM_BASED",), "LOOKALIKE": ("LOOKALIKE",)}

LABELS = {"type_": "type", "membership_status": "membership", "membership_life_span": "membership days",
          "eligible_for_search": "eligible for Search", RULES + "inclusive_operands": "visitors",
          RULES + "exclusive_operands": "left out", RULES + "inclusive_rule_operator": "",
          "basic_user_list.actions": "people who completed",
          "rule_based_user_list.prepopulation_status": "past visitors", "logical_user_list.rules": "lists",
          "lookalike_user_list.seed_user_list_ids": "seed lists", "lookalike_user_list.expansion_level": "reach",
          "lookalike_user_list.country_codes": "countries", "crm_based_user_list.upload_key_type": "matched on",
          "crm_based_user_list.data_source_type": ""}
WORDS = {"AUTO": "Google chooses (interests or searches)", "SEARCH": "People who searched these terms",
         "INTEREST": "People with these interests", "PURCHASE_INTENT": "People researching to buy these",
         "OPEN": "Open (adds new people)", "CLOSED": "Closed (adds no one new)",
         "REQUESTED": "Add people who visited in the last 30 days", "FINISHED": "Past visitors added",
         "FAILED": "Past visitors could not be added", "CONTACT_INFO": "Emails, phones and addresses",
         "CRM_ID": "Your own customer ids"}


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


def _text(item: dict[str, Any], key: str) -> str | None:
    return None if item.get(key) is None else str(item[key]).strip()


def _name(item: dict[str, Any], fields: dict[str, Any], adding: bool, what: str) -> None:
    if _text(item, "name") is not None or adding:
        if not _text(item, "name"):
            raise ValueError(f"{what} needs a name.")
        fields["name"] = _text(item, "name")
    if _text(item, "description") is not None:
        fields["description"] = _text(item, "description")


def _segment(item: dict[str, Any], where: str, adding: bool) -> dict[str, Any]:
    """A custom segment's fields: all of them for a new one, the ones given for a change."""
    fields: dict[str, Any] = {}
    _name(item, fields, adding, f"{where}: a custom segment")
    if item.get("type") is not None or adding:
        fields["type_"] = str(item.get("type") or "AUTO").upper()
        if fields["type_"] not in TYPES:
            raise ValueError(f"{where}: type is AUTO or SEARCH.")
    if item.get("members") is not None or adding:
        members = item.get("members")
        if not isinstance(members, list) or not members:
            raise ValueError(f"{where}: a custom segment needs at least one member.")
        fields["members"] = [_member(m, f"{where} member {i + 1}") for i, m in enumerate(members)]
    if not fields:
        raise ValueError(f"{where}: give what changes: name, type, description or members.")
    return fields


def _existing(client: Any, cid: str, names: list[str]) -> dict[str, str]:
    """Name -> id of the enabled segments of exactly these names."""
    quoted = ", ".join("'" + n.replace("\\", "\\\\").replace("'", "\\'") + "'" for n in names)
    query = ("SELECT custom_audience.id, custom_audience.name FROM custom_audience "
             f"WHERE custom_audience.status = 'ENABLED' AND custom_audience.name IN ({quoted})")
    service = client.get_service("GoogleAdsService")
    rows = with_retry(lambda: list(service.search(customer_id=cid, query=query)))
    return {r.custom_audience.name: str(r.custom_audience.id) for r in rows if r.custom_audience.name in names}


def _segments(client: Any, cid: str, arguments: dict[str, Any], items: list[dict[str, Any]]) -> list[TextContent]:
    changes, adds = [], []
    for i, item in enumerate(items):
        where, action = f"Item {i + 1}", str(item["action"]).upper()
        if action == "ADD":
            adds.append((i, _segment(item, where, adding=True)))
            continue
        rn = f"customers/{cid}/customAudiences/{_area.digits(item.get('custom_segment_id'), f'{where}: custom_segment_id')}"
        if action == "REMOVE":
            changes.append(_area.removal(client, cid, rn, "custom segment"))
            changes[-1].name_field = "name"
        else:
            changes.append(ItemChange(resource="custom_audience", key=rn, operation="UPDATE", fields=_segment(item, where, False),
                                      entity="Custom segment", name_field="name", labels=LABELS, shown_as=dict(WORDS)))
    names = [fields["name"] for _, fields in adds]
    for name in dict.fromkeys(names):
        if names.count(name) > 1:
            raise ValueError(f"The name '{name}' is asked for twice in this call; a custom segment's name must be unique.")
    found = _existing(client, cid, names) if names else {}
    reused = [{"item_key": f"customers/{cid}/customAudiences/{found[n]}", "name": n, "id": found[n], "reused": True}
              for n in names if n in found]
    changes += [ItemChange(resource="custom_audience", key=f"customers/{cid}/customAudiences/-{i + 1}", operation="CREATE",
                           fields=fields, entity="Custom segment", name=fields["name"], write_only=["members"],
                           labels=LABELS, shown_as=dict(WORDS))
                for i, fields in adds if fields["name"] not in found]
    extra = {"reused": reused, **({"results": reused} if not changes else {})}
    return _area.respond(client, arguments, cid, changes, extra)


def _days(value: Any, where: str, low: int = 1) -> int:
    text = str(value).strip()
    if not text.isdigit() or not low <= int(text) <= MAX_DAYS:
        raise ValueError(f"{where}: membership_days is a whole number of days, {low} to {MAX_DAYS}.")
    return int(text)


def _url_rule(entries: Any, days: int, where: str) -> dict[str, Any]:
    """One operand of a website visitor list: a visit to any of these pages within ``days``."""
    groups = []
    for entry in entries:
        operator = str((entry.get("operator") if isinstance(entry, dict) else None) or "CONTAINS").upper()
        value = str((entry.get("value") if isinstance(entry, dict) else entry) or "").strip()
        if operator not in URL_OPERATORS:
            raise ValueError(f"{where}: a URL rule's operator is {', '.join(URL_OPERATORS)}.")
        if not value:
            raise ValueError(f"{where}: a URL rule needs a value.")
        if re.search(r"[\s\"'()]", value):  # Google: no newlines, quotes, tabs or parentheses in a URL rule
            raise ValueError(f"{where}: a URL rule can't contain spaces, quotes or parentheses.")
        groups.append({"rule_items": [{"name": "url__", "string_rule_item": {"operator": operator, "value": value}}]})
    # No rule_type: OR of ANDs is Google's default, which it stores as unset, so naming it made every read-back differ
    # from the ask and a list Google created read as not applied (found live 2026-12-14).
    return {"rule": {"rule_item_groups": groups}, "lookback_window_days": days}


def _remarketing(client: Any, cid: str, rn: str | None, item: dict[str, Any], where: str, now: dict[str, Any]) -> dict[str, Any]:
    """A remarketing list's fields: from website pages (rule-based: who it takes by urls, who it leaves out by
    exclude_urls) or from conversion actions (people who completed one, a basic list), and for how many days. A change
    keeps what it doesn't give: the list's days, its other rules."""
    days = _days(item["membership_days"], where) if item.get("membership_days") is not None else None
    urls, excluded, actions = item.get("urls"), item.get("exclude_urls"), item.get("conversion_action_ids")
    if actions is not None and (urls is not None or excluded is not None):
        raise ValueError(f"{where}: a remarketing list is made from pages (urls) or from conversion actions "
                         "(conversion_action_ids), not both.")
    if actions is not None and (not isinstance(actions, list) or not actions):
        raise ValueError(f"{where}: conversion_action_ids is a list of at least one conversion action id.")
    if urls is not None and (not isinstance(urls, list) or not urls) or rn is None and urls is None and actions is None:
        raise ValueError(f"{where}: urls is a list of at least one {{operator, value}}: the pages its visitors saw "
                         "(or conversion_action_ids for people who completed a conversion).")
    if excluded is not None and not isinstance(excluded, list):
        raise ValueError(f"{where}: exclude_urls is a list of {{operator, value}}, or [] to leave no one out.")
    if actions is not None or now.get("type_") == "REMARKETING":  # a basic list: its own days, no page rules
        if urls is not None or excluded is not None or item.get("include_past_visitors"):
            raise ValueError(f"{where}: this list is made from conversion actions; give conversion_action_ids "
                             "(past visitors are added to website lists only).")
        fields: dict[str, Any] = {} if actions is None else {"basic_user_list.actions": [
            {"conversion_action": f"customers/{cid}/conversionActions/{_area.digits(a, f'{where}: a conversion action id')}"}
            for a in actions]}
        if days is not None or rn is None:
            fields["membership_life_span"] = days or DEFAULT_DAYS
        return fields
    if rn is not None and (urls, excluded, days) != (None, None, None) and not now.get(RULES + "inclusive_operands"):
        raise ValueError(f"{where}: this list has no website rules or conversion actions to change; Google Ads made it "
                         "another way.")
    kept_days = next((int(o["lookback_window_days"]) for o in now.get(RULES + "inclusive_operands") or []
                      if o.get("lookback_window_days")), DEFAULT_DAYS)
    fields = {}
    for path, given in (("inclusive_operands", urls), ("exclusive_operands", excluded)):
        if given is not None:
            # One operand per page, OR between operands: Google refuses several pages in one operand ("Too many",
            # live 2026-12-14), on a new list and on a change.
            fields[RULES + path] = [_url_rule([entry], days or kept_days, where) for entry in given or []]
        elif days is not None and now.get(RULES + path):  # the same rules for the new number of days
            fields[RULES + path] = [{**operand, "lookback_window_days": days} for operand in now[RULES + path]]
    if urls is not None:
        fields[RULES + "inclusive_rule_operator"] = "OR"  # a visit to any of the pages (one operand)
    return fields


def _combination(cid: str, item: dict[str, Any], where: str) -> list[dict[str, Any]] | None:
    if not any(item.get(k) for k in LOGIC):
        return None
    if not (item.get("all_of") or item.get("any_of")):
        raise ValueError(f"{where}: a combined list needs all_of or any_of (none_of only leaves people out).")
    return [{"operator": operator, "rule_operands": [
        {"user_list": f"customers/{cid}/userLists/{_area.digits(i, f'{where}: a user list id in {key}')}"} for i in item[key]]}
        for key, operator in LOGIC.items() if item.get(key)]


def _list_fields(client: Any, cid: str, kind: str, item: dict[str, Any], rn: str | None, where: str,
                 now: dict[str, Any] | None = None) -> dict[str, Any]:
    """A user list's fields: everything for a new one (``rn`` None), the ones given for a change (``now``: the list as
    read, its type and, for a website list, its rules)."""
    if kind == "LOOKALIKE":
        if rn is None:
            if (unknown := sorted(k for k, v in item.items() if v is not None and k not in LOOKALIKE_KEYS)):
                raise ValueError(f"{where}: a new lookalike takes {', '.join(sorted(LOOKALIKE_KEYS - {'kind', 'action'}))}; "
                                 f"not {', '.join(unknown)}.")
            return {**settings.lookalike(item, where), **({"description": _text(item, "description")}
                                                          if _text(item, "description") is not None else {})}
        if any(item.get(k) is not None for k in LOOKALIKE_FIXED):
            raise ValueError(f"{where}: a lookalike's seed lists, reach and countries are fixed when it is made (Google: "
                             "immutable); make a new one instead.")
    if kind in ("COMBINED_AUDIENCE", "LOOKALIKE") and item.get("membership_days") is not None:
        raise ValueError(f"{where}: a {ENTITY[kind].lower()} keeps people as long as the lists it is made from.")
    fields: dict[str, Any] = {}
    _name(item, fields, rn is None, f"{where}: a list")
    if item.get("membership_status") is not None:
        fields["membership_status"] = str(item["membership_status"]).upper()
        if fields["membership_status"] not in ("OPEN", "CLOSED"):
            raise ValueError(f"{where}: membership_status is OPEN (adds new people) or CLOSED (adds no one new).")
    elif rn is None and kind == "REMARKETING_LIST":
        fields["membership_status"] = "OPEN"
    if item.get("eligible_for_search") is not None:
        fields["eligible_for_search"] = settings.switch(item["eligible_for_search"], "eligible_for_search")
    if kind == "REMARKETING_LIST":
        if settings.switch(item.get("include_past_visitors"), "include_past_visitors"):
            fields["rule_based_user_list.prepopulation_status"] = "REQUESTED"
        fields |= _remarketing(client, cid, rn, item, where, now or {})
    elif kind == "COMBINED_AUDIENCE":
        rules = _combination(cid, item, where)
        if rn is None and rules is None:
            raise ValueError(f"{where}: a combined list needs all_of or any_of: the user list ids it combines.")
        if rules is not None:
            fields["logical_user_list.rules"] = rules
    elif kind == "CUSTOMER_LIST":
        if item.get("membership_days") is not None:
            fields["membership_life_span"] = _days(item["membership_days"], where, low=0)
        if rn is None:
            key_type = str(item.get("key_type") or "CONTACT_INFO").upper()
            if key_type not in KEY_TYPES:
                raise ValueError(f"{where}: key_type is CONTACT_INFO (emails, phones, addresses) or CRM_ID.")
            fields |= {"crm_based_user_list.upload_key_type": key_type, "crm_based_user_list.data_source_type": "FIRST_PARTY"}
    if not fields:
        raise ValueError(f"{where}: give what changes.")
    return fields


def _named(client: Any, cid: str, changes: list[ItemChange]) -> None:
    """Names, on the change lines, for what a list is made from (before and after): a combined list's lists, a
    lookalike's seed lists, a remarketing list's conversion actions."""
    refs, seeds = [], []
    for change in changes:
        for path, key in (("logical_user_list.rules", "rule_operands"), ("basic_user_list.actions", None)):
            given = list(change.fields.get(path) or [])
            if given and change.operation == "UPDATE":
                given += _area.current(client, cid, "user_list", change.key, [path]).get(path) or []
            parts = [o for r in given for o in r.get(key) or []] if key else given
            refs += [str(o.get("user_list") or o.get("conversion_action") or o.get("remarketing_action")) for o in parts]
        seeds += [str(s) for s in change.fields.get("lookalike_user_list.seed_user_list_ids") or []]
    refs += [f"customers/{cid}/userLists/{s}" for s in seeds]
    if not refs:
        return
    found = _area.names(client, cid, refs)
    kind = {"userLists": "list", "conversionActions": "conversion action"}
    words = {rn: f'"{found[rn]}"' if rn in found else f"{kind.get(rn.split('/')[-2], 'item')} {rn.rsplit('/', 1)[-1]}"
             for rn in refs}
    words |= {s: words[f"customers/{cid}/userLists/{s}"] for s in seeds}  # a lookalike's seeds are bare ids
    for change in changes:
        change.shown_as |= words


def _lists(client: Any, cid: str, arguments: dict[str, Any], items: list[dict[str, Any]]) -> list[TextContent]:
    changes = []
    for i, item in enumerate(items):
        where, kind, action = f"Item {i + 1}", str(item["kind"]).upper(), str(item["action"]).upper()
        if action == "ADD":
            fields = _list_fields(client, cid, kind, item, None, where)
            changes.append(ItemChange(resource="user_list", key=f"customers/{cid}/userLists/-{i + 1}", operation="CREATE",
                                      fields=fields, entity=ENTITY[kind], name=fields["name"], labels=LABELS,
                                      shown_as=dict(WORDS)))
            continue
        rn = f"customers/{cid}/userLists/{_area.digits(item.get('user_list_id'), f'{where}: user_list_id')}"
        if action == "REMOVE":
            change = _area.removal(client, cid, rn, ENTITY[kind].lower())
            change.reads, change.name_field = [], "name"  # a user list has no status field; a removed one is not read
        else:
            now = _area.current(client, cid, "user_list", rn, ["name", "type_", *(
                [RULES + "inclusive_operands", RULES + "exclusive_operands"] if kind == "REMARKETING_LIST" else [])])
            if not now:
                raise ValueError(f"{where}: list {rn.rsplit('/', 1)[-1]} was not found in this account.")
            actual = str(_engine._plain(now.get("type_")) or "")
            if actual not in ("", *_engine.UNSET_ENUMS) and actual not in LIST_TYPES[kind]:
                right = next((k for k, types in LIST_TYPES.items() if actual in types), None)
                raise ValueError(f'{where}: "{now.get("name")}" is a {ENTITY[right].lower()}, not a {ENTITY[kind].lower()}; '
                                 f"give kind {right}." if right else
                                 f'{where}: "{now.get("name")}" is a list Google Ads made another way; change it in Google Ads.')
            change = ItemChange(resource="user_list", key=rn, operation="UPDATE", entity=ENTITY[kind], name_field="name",
                                fields=_list_fields(client, cid, kind, item, rn, where, now), labels=LABELS, shown_as=dict(WORDS))
        changes.append(change)
    _named(client, cid, changes)
    return _area.respond(client, arguments, cid, changes)


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}" + ("" if n == 1 else "es" if word.endswith("s") else "s")


def _counts(built: list[dict[str, Any]]) -> str:
    """"1,240 customers: 1,180 emails, 610 phones." Counts only: a card never shows an identifier, hashed or not."""
    ids = [next(iter(i)) for m in built for i in m["userData"]["userIdentifiers"]]
    parts = [_plural(ids.count(key), word) for key, word in
             (("emailAddress", "email"), ("phoneNumber", "phone"), ("address", "address"))]
    return f"{_plural(len(built), 'customer')}: {', '.join(p for p in parts if not p.startswith('0 '))}."


def _member_plan(client: Any, cid: str, item: dict[str, Any], where: str) -> dict[str, Any]:
    if str(item["kind"]).upper() != "CUSTOMER_LIST":
        raise ValueError(f"{where}: members are added to or taken off a CUSTOMER_LIST only.")
    list_id = _area.digits(item.get("user_list_id") or item.get("list_id"), f"{where}: user_list_id")
    members = item.get("members")
    if not isinstance(members, list) or not members:
        raise ValueError(f"{where}: members is a list of at least one customer, hashed.")
    built = [datamanager.member(m, f"{where} customer {k + 1}") for k, m in enumerate(members)]
    rn = f"customers/{cid}/userLists/{list_id}"
    now = _area.current(client, cid, "user_list", rn, ["name", "type_", "crm_based_user_list.upload_key_type"])
    if not now:
        raise ValueError(f"{where}: customer list {list_id} was not found in this account.")
    if _engine._plain(now.get("type_")) != "CRM_BASED":
        raise ValueError(f'{where}: "{now.get("name")}" is not a customer list; customers go on a customer list only.')
    if _engine._plain(now.get("crm_based_user_list.upload_key_type")) == "CRM_ID":
        raise ValueError(f'{where}: "{now.get("name")}" is matched on your own customer ids; Qore sends emails, phones and '
                         "addresses only, so add customers to a list matched on contact details (key_type CONTACT_INFO).")
    return {"key": rn, "list_id": list_id, "name": str(now.get("name") or ""), "add": str(item["action"]).upper() == "ADD_MEMBERS",
            "members": members, "built": built, "consent": item.get("consent_given") is True}


def _member_lines(plan: dict[str, Any]) -> list[dict[str, Any]]:
    batches = -(-len(plan["built"]) // datamanager.MAX_MEMBERS)
    line = {"operation": "UPDATE", "entity_readable": "Customer list", "primary_key_readable": plan["name"],
            "original_value_readable": "", "item_key": plan["key"], "batches": batches, "warnings": (
                [datamanager.TERMS] if plan["add"] else []) + ([
                    f"Sent in {batches} batches: Google takes at most {datamanager.MAX_MEMBERS:,} customers a request."
                ] if batches > 1 else [])}
    lines = [{**line, "field_readable": "customers added" if plan["add"] else "customers removed",
              "value_readable": _counts(plan["built"])}]
    if plan["add"]:
        lines.append({**line, "warnings": [], "field_readable": CONSENT, "value_readable": "Yes" if plan["consent"]
                      else "No: Google uses only the customers outside Europe"})
    return lines


def _batches(n: int) -> str:
    return "no batch" if n == 0 else "1 batch" if n == 1 else f"{n:,} batches"


def _member_send(client: Any, http: Any, cid: str, plan: dict[str, Any]) -> dict[str, Any]:
    """Send one item's members on the call's session, read the status of every batch, and settle it: applied once
    Google accepted it (still matching included, or some batches taken before Google refused one), not_applied when
    Google refused it all, unknown only when the send lost its answer."""
    login = getattr(client, "login_customer_id", None)
    base = {"item_key": plan["key"], "name": plan["name"], "operation": "UPDATE", "customers": len(plan["built"])}
    total = len(plan["built"])
    sizes = [min(datamanager.MAX_MEMBERS, total - start) for start in range(0, total, datamanager.MAX_MEMBERS)]
    try:
        if plan["add"]:
            sent = datamanager.ingest(http, cid, plan["list_id"], plan["members"], plan["consent"], login_customer_id=login)
        else:
            sent = datamanager.remove(http, cid, plan["list_id"], plan["members"], login_customer_id=login)
    except datamanager.SendFailed as exc:
        taken = len(exc.sent)
        if not taken and not exc.unsure:
            return {**base, "outcome": "not_applied", "reason": str(exc)}
        if exc.unsure:
            before = f" Before it, Google took {_batches(taken)} of {len(sizes)}." if len(sizes) > 1 else ""
            return {**base, "outcome": "unknown", "request_ids": exc.sent, "reason": f"{exc}{before} Check the list's "
                    "size in Google Ads before sending again."}
        # Google answered every batch it was sent: the ones before took, this one it refused, the rest never went.
        # The taken ones settle as on success, from their status.
        rest = len(sizes) - taken - 1
        head = (f"Google took {'batch 1' if taken == 1 else f'batches 1-{taken}'} of {len(sizes)} "
                f"({_plural(sum(sizes[:taken]), 'customer')}); batch {taken + 1} was refused: "
                f"{str(exc).removeprefix(datamanager.REFUSED).rstrip('.')}."
                + (f" {_batches(rest).capitalize()} after it {'was' if rest == 1 else 'were'} not sent." if rest else ""))
        outcome, reason = _settled(http, exc.sent, sizes[:taken], len(sizes))
        return {**base, "outcome": outcome, "request_ids": exc.sent, "reason": f"{head} {reason}".strip()}
    except Exception as exc:  # anything else (a token that won't refresh): this item only, the others keep their results
        return {**base, "outcome": "unknown", "reason": f"No clear answer from Google ({type(exc).__name__}). Check the "
                "list's size in Google Ads before sending again."}
    base |= sent
    outcome, reason = _settled(http, sent["request_ids"], sizes, len(sizes))
    return {**base, "outcome": outcome, **({"reason": reason} if reason else {})}


def _settled(http: Any, request_ids: list[str], sizes: list[int], total: int) -> tuple[str, str]:
    """(outcome, reason) of the batches Google took, from their status reads; still matching when one can't be read
    (a request id lost to an unreadable answer, a status not ready yet)."""
    if not all(request_ids):
        return "applied", datamanager.MATCHING
    try:
        answers = [datamanager.status(http, request_id) for request_id in request_ids]
    except Exception:
        return "applied", datamanager.MATCHING  # accepted; its status isn't readable yet
    return datamanager.outcome(answers, sizes, total)


def _members(client: Any, cid: str, arguments: dict[str, Any], items: list[dict[str, Any]]) -> list[TextContent]:
    """Customer Match members, through Google's Data Manager API. Google has no dry run, so the preview is the counts
    and the consent line; the confirm sends, then reads each request's status."""
    plans = [_member_plan(client, cid, item, f"Item {i + 1}") for i, item in enumerate(items)]
    http = datamanager.session(client.credentials)  # one token refresh; without the scope, refused before any card
    expected = _engine.checksum(cid, [{k: p[k] for k in ("key", "add", "built", "consent")} for p in plans],
                                {p["key"]: {"name": p["name"]} for p in plans})
    if arguments.get("validate_only", True) is not False:
        answer = {"status": "PROPOSED", "validate_only": True, "customer_id": cid, "checksum": expected,
                  "change_items": [line for p in plans for line in _member_lines(p)],
                  "message": "Nothing has changed. Show change_items to the user and wait for approval, then call again "
                  "with validate_only=false, the same parameters and this checksum."}
    elif not arguments.get("checksum"):
        raise ValueError("A checksum from a validate_only=true call is required to apply.")
    elif str(arguments["checksum"]).strip().lower() != expected:
        answer = _engine.stale(cid)
    else:
        results = [_member_send(client, http, cid, p) for p in plans]
        outcomes = {r["outcome"] for r in results}
        status = ("UNKNOWN" if "unknown" in outcomes else "APPLIED" if outcomes == {"applied"}
                  else "PARTIAL" if "applied" in outcomes else "NOT_APPLIED")
        answer = {"status": status, "customer_id": cid, "results": results}
    return [TextContent(type="text", text=json.dumps(_engine.compact(answer) if arguments.get("compact") else answer))]


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    items = _area.items_of(arguments)
    for i, item in enumerate(items):
        if str(item.get("kind") or "").upper() not in KINDS:
            raise ValueError(f"Item {i + 1}: kind is {', '.join(KINDS)}.")
        if str(item.get("action") or "").upper() not in ACTIONS:
            raise ValueError(f"Item {i + 1}: action is ADD, UPDATE, REMOVE, ADD_MEMBERS or REMOVE_MEMBERS.")
    members = [str(item["action"]).upper() in MEMBER_ACTIONS for item in items]
    if any(members):
        if not all(members):
            raise ValueError("Customer list members are sent to Google on their own: put them in a call of their own.")
        return _members(client, cid, arguments, items)
    segments = [str(item["kind"]).upper() == "CUSTOM_SEGMENT" for item in items]
    if any(segments) and not all(segments):
        raise ValueError("Custom segments are sent to Google on their own: put them in a call of their own.")
    return _segments(client, cid, arguments, items) if all(segments) else _lists(client, cid, arguments, items)
