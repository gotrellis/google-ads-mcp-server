"""The launch steps: what Q asks to create a campaign or an ad group, in Google's order, with Google's options and
interface defaults (``steps/<campaign type>.yaml``). One source for Qore's chat walkthrough, the skill builder and the
launch tool's ``next_questions``; ``tests/test_launch_coverage.py`` keeps it complete against Google's library.

Answers are keyed by question ``key``. A question is pending until it has an answer; ``null`` means "skipped, take
Google's default". A ``when`` condition is ``<key> == <VALUE>``, ``<key> != <VALUE>`` or ``<key> in [A, B]``, joined by
`` and ``.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field
from importlib import resources
from typing import Any

import yaml

#: The answer that marks the "More settings" step as shown.
MORE_SETTINGS_SEEN = "more_settings_seen"
#: Which steps file holds each kind.
FILES = {
    "search_campaign": "search.yaml", "search_ad_group": "search.yaml",
    "pmax_campaign": "performance_max.yaml", "pmax_asset_group": "performance_max.yaml",
    "shopping_campaign": "shopping.yaml", "shopping_ad_group": "shopping.yaml",
    "demand_gen_campaign": "demand_gen.yaml", "demand_gen_ad_group": "demand_gen.yaml", "demand_gen_ad": "demand_gen.yaml",
}


@dataclass(frozen=True)
class Question:
    key: str
    path: str
    step: str
    text: str
    kind: str  # choice | multi_choice | yes_no | text | number | money | date | list | object
    options: tuple[tuple[Any, str], ...] = ()
    required: bool = False
    default: Any = None
    when: str | None = None
    more_settings: bool = False
    limits: dict[str, Any] = field(default_factory=dict)
    #: v26 enum the options belong to: ``<module>:<Class>.<Enum>`` under ``google.ads.googleads.v26.enums.types``.
    enum: str | None = None
    #: Options read from the account at ask time (``conversion_goals``, ``brand_lists``…), not listed here.
    options_from: str | None = None
    #: Further Google field paths one answer sets (a keyword's text, match type, bid and URLs).
    covers: tuple[str, ...] = ()


@functools.cache
def load(kind: str) -> tuple[Question, ...]:
    """Every question of ``kind`` (``search_campaign`` / ``search_ad_group``), in file order."""
    if kind not in FILES:
        raise ValueError(f"Unknown launch kind {kind!r}; known: {', '.join(sorted(FILES))}.")
    text = resources.files(__package__).joinpath("steps", FILES[kind]).read_text(encoding="utf-8")
    out = []
    for step in yaml.safe_load(text)[kind]:
        for q in step["questions"]:
            out.append(Question(
                key=q["key"], path=q["path"], step=step["step"], text=q["text"], kind=q["kind"],
                options=tuple(tuple(o) for o in q.get("options", ())), required=bool(q.get("required", False)),
                default=q.get("default"), when=q.get("when"), more_settings=bool(step.get("more_settings", False)),
                limits=dict(q.get("limits", {})), enum=q.get("enum"), options_from=q.get("options_from"),
                covers=tuple(q.get("covers", ())),
            ))
    return tuple(out)


def question(kind: str, key: str) -> Question:
    for q in load(kind):
        if q.key == key:
            return q
    raise KeyError(f"{kind} has no question {key!r}.")


_CONDITION = re.compile(r"^\s*(\w+)\s*(==|!=|in)\s*(.+?)\s*$")


def _value(text: str) -> Any:
    low = text.lower()
    return True if low == "true" else False if low == "false" else text


def _holds(when: str | None, answers: dict[str, Any]) -> bool:
    if not when:
        return True
    for part in when.split(" and "):
        match = _CONDITION.match(part)
        if not match:
            raise ValueError(f"Bad condition {part!r}.")
        key, op, raw = match.groups()
        have = answers.get(key)
        if op == "in":
            wanted = [_value(v.strip()) for v in raw.strip("[]").split(",")]
            if have not in wanted:
                return False
        elif (have == _value(raw)) != (op == "=="):
            return False
    return True


def applicable(kind: str, answers: dict[str, Any]) -> list[Question]:
    """The questions whose conditions hold for these answers."""
    return [q for q in load(kind) if _holds(q.when, answers)]


def next_questions(kind: str, answers: dict[str, Any]) -> list[Question]:
    """What to ask next: the first step (in Google's order) with a pending question, all of its pending questions; then
    "More settings" once, with defaults shown; ``[]`` when nothing is left."""
    pending = [q for q in applicable(kind, answers) if q.key not in answers]
    main = [q for q in pending if not q.more_settings]
    if main:
        step = main[0].step
        return [q for q in main if q.step == step]
    if not answers.get(MORE_SETTINGS_SEEN):
        return [q for q in pending if q.more_settings]
    return []


def missing_required(kind: str, answers: dict[str, Any]) -> list[Question]:
    """Required questions still without a value (a skip does not answer a required question, nor does an empty list:
    an ad group with no keywords or no ads is not a launch)."""
    return [q for q in applicable(kind, answers) if q.required and answers.get(q.key) in (None, [])]


def with_defaults(kind: str, answers: dict[str, Any]) -> dict[str, Any]:
    """The answers plus Google's default for every applicable question left unanswered or skipped. An answer to a
    question that no longer applies (a target CPA after switching to Maximize clicks) is dropped, so it is never sent."""
    known = {q.key for q in load(kind)}
    out = dict(answers)
    while True:  # a default can make another question apply (final URL expansion follows text customization)
        before = dict(out)
        for q in applicable(kind, out):
            if out.get(q.key) is None and q.default is not None:
                out[q.key] = q.default
        # Defaults first: a business name answered under a skipped brand guidelines question (default on) is kept.
        live = {q.key for q in applicable(kind, out)}
        out = {k: v for k, v in out.items() if k in live or k not in known}
        if out == before:
            return out


def as_dicts(questions: list[Question]) -> list[dict[str, Any]]:
    keep = ("key", "step", "text", "kind", "required", "default", "when", "more_settings", "limits", "options_from")
    return [{**{k: getattr(q, k) for k in keep}, "options": [list(o) for o in q.options]} for q in questions]


#: The question kinds of each campaign type: (campaign, then its children: ad group, asset group, ad).
KINDS: dict[str, tuple[str, ...]] = {
    "SEARCH": ("search_campaign", "search_ad_group"),
    "PERFORMANCE_MAX": ("pmax_campaign", "pmax_asset_group"),
    "SHOPPING": ("shopping_campaign", "shopping_ad_group"),
    "DEMAND_GEN": ("demand_gen_campaign", "demand_gen_ad_group", "demand_gen_ad"),
}
