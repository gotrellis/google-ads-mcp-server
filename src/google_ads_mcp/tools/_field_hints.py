"""What to try instead, when Google refuses a search for its field names or its syntax. Not a tool.

Read only after a search has failed: Google's field metadata (``GoogleAdsFieldService``, no account needed) names
the real fields closest to a guessed one, by spelling or by shared words, and the resources closest to a guessed
resource. A hint is a nicety: a failed metadata read gives none, and Google's own message always stays.
"""

from __future__ import annotations

import difflib
import re
from typing import Any

from ._errors import _code

#: How many names a hint offers.
_OFFER = 3
_QUOTED_NAME = re.compile(r"'([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*)'")
#: Refusals of the query's own syntax: the hint is what a condition may say.
_SYNTAX = {"UNEXPECTED_INPUT", "BAD_OPERATOR", "BAD_ENUM_CONSTANT", "PROHIBITED_ENUM_CONSTANT", "EXPECTED_LIST",
           "INVALID_VALUE_WITH_LIKE_OPERATOR", "OPERATOR_FIELD_MISMATCH", "UNEXPECTED_END_OF_QUERY"}
GRAMMAR = ("Conditions are ANDed (no OR); each is a field, an operator and a value: = != > < >= <=, IN ('A', 'B'), "
           "NOT IN, LIKE / NOT LIKE '%text%' for text, CONTAINS ANY / ALL / NONE ('A') for list fields only, "
           "IS NULL, BETWEEN 'a' AND 'b', DURING LAST_30_DAYS; text and enum values in single quotes "
           "('ENABLED'), and an enum value as check_fields lists it.")


def _words(name: str) -> set[str]:
    return set(re.split(r"[._]", name)) - {""}


def _tail(name: str) -> str:
    """A field's name after its resource (``budget`` for ``campaign.budget``); a resource's whole name."""
    return name.split(".", 1)[1] if "." in name else name


def closest(name: str, candidates: list[str]) -> list[str]:
    """Up to three of ``candidates`` closest to ``name``, compared after the resource they share: those sharing the
    most words first (``eu_political_ads_declaration`` finds ``contains_eu_political_advertising``, which spelling
    alone misses), then near spellings. None when nothing is close: a wrong lead costs more than no lead."""
    tail, tails = _tail(name), {c: _tail(c) for c in candidates}
    wanted = _words(tail)
    shared = sorted(
        (c for c in candidates if wanted & _words(tails[c])),
        key=lambda c: (-len(wanted & _words(tails[c])), -difflib.SequenceMatcher(None, tail, tails[c]).ratio()),
    )
    by_tail = {t: c for c, t in tails.items()}
    spelled = [by_tail[t] for t in difflib.get_close_matches(tail, list(by_tail), n=_OFFER, cutoff=0.75)]
    return list(dict.fromkeys([*shared, *spelled]))[:_OFFER]


def resources(client: Any) -> list[str]:
    service = client.get_service("GoogleAdsFieldService")
    return [info.name for info in service.search_google_ads_fields(query="SELECT name WHERE category = 'RESOURCE'")]


def _fields_under(client: Any, head: str) -> list[tuple[str, bool]]:
    if not re.fullmatch(r"[a-z][a-z0-9_]*", head):
        return []
    service = client.get_service("GoogleAdsFieldService")
    query = f"SELECT name, selectable WHERE name LIKE '{head}.%'"
    return [(info.name, bool(info.selectable)) for info in service.search_google_ads_fields(query=query)]


def _hint(client: Any, code: str, message: str) -> str:
    if code in _SYNTAX:
        return GRAMMAR
    names = _QUOTED_NAME.findall(message)
    lines = []
    for name in dict.fromkeys(names):
        head = name.split(".", 1)[0]
        under = _fields_under(client, head)
        if code == "UNRECOGNIZED_FIELD" and not under:
            near = closest(head, resources(client))
            if near:
                lines.append(f"'{head}' is not a resource; closest real ones: {', '.join(near)}.")
        elif code == "UNRECOGNIZED_FIELD":
            near = closest(name, [field for field, selectable in under if selectable])
            if near:
                lines.append(f"'{name}' is not a field; closest real ones: {', '.join(near)}.")
        elif code == "PROHIBITED_FIELD_IN_SELECT_CLAUSE":
            selectable = {field for field, ok in under if ok}
            parent = next((p for p in _parents(name) if p in selectable), None)
            parts = sorted(f for f in selectable if f.startswith(name + "."))[:_OFFER]
            if parent:
                lines.append(f"'{name}' can't be selected on its own: select {parent} instead.")
            elif parts:
                lines.append(f"'{name}' can't be selected on its own: select its parts, e.g. {', '.join(parts)}.")
    return " ".join(lines)


def _parents(name: str) -> list[str]:
    parts = name.split(".")
    return [".".join(parts[:i]) for i in range(len(parts) - 1, 1, -1)]


def search_hint(client: Any, exc: Any) -> str:
    """What to try instead, for every error of a refused search; "" when there is nothing to add or the metadata
    read fails."""
    hints = []
    for error in getattr(getattr(exc, "failure", None), "errors", []) or []:
        try:
            hint = _hint(client, _code(error), str(getattr(error, "message", "") or ""))
        except Exception:  # a hint is a nicety: Google's message stands alone
            hint = ""
        if hint and hint not in hints:
            hints.append(hint)
    return " ".join(hints)
