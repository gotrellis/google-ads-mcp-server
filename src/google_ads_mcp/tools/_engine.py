"""The shared write engine every ``manage_<area>`` tool runs on. Not a tool.

One contract for every change (decision D23 in Qore's Google Ads notes):

* **Preview** (``validate_only=True``, the default): Google checks the operations without applying them, the current
  value of every field the change touches is read, and the answer lists one line per field (item, field, current,
  new, warnings) with a checksum over the account, the operations and those current values.
* **Confirm** (``validate_only=False`` + the checksum): the current values are read again; if anything changed since
  the preview (someone edited the item in Google Ads) the answer is ``STALE`` and nothing is written. Otherwise the
  operations are sent (partial failure on), and every item is read back and compared with what was asked. Each item
  ends ``applied``, ``not_applied`` (with Google's reason, or the value Google kept) or ``unknown``; nothing else
  counts as done.

Only the fields an item asks for go in its update mask. Answers follow Google's own Ads MCP server
(``propose_and_confirm.py``): ``change_items`` with ``*_readable`` fields, plus ``item_key`` and ``warnings``.
"""

from __future__ import annotations

import enum
import hashlib
import importlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from google.ads.googleads.errors import GoogleAdsException
from google.protobuf.json_format import MessageToDict

from .. import settings
from . import _limits, _planning
from ._errors import explain, google_ads_error_message

#: An amount more than this many times its current value (or less than its inverse) needs ``allow_large_change``.
JUMP_FACTOR = 5

#: Items Google reports serving for (resource-name segment -> resource). ``primary_status`` says whether one can run,
#: and its reasons why not, with its campaign and ad group taken into account (AD_GROUP_PAUSED, CAMPAIGN_ENDED...).
SERVING = {"campaigns": "campaign", "adGroups": "ad_group", "adGroupCriteria": "ad_group_criterion",
           "adGroupAds": "ad_group_ad", "assetGroups": "asset_group"}
STATE = ["status", "primary_status", "primary_status_reasons"]
#: Resources Google does not take in GoogleAdsService.mutate: resource -> (service, method). Their request carries
#: ``operations`` (each the body of the ``<resource>_operation``) and has no partial_failure or response_content_type.
OWN_SERVICE = {"custom_audience": ("CustomAudienceService", "mutate_custom_audiences"),
               "campaign_goal_config": ("CampaignGoalConfigService", "mutate_campaign_goal_configs"),
               "goal": ("GoalService", "mutate_goals"),
               "recommendation_subscription": ("RecommendationSubscriptionService", "mutate_recommendation_subscription")}
NOT_RUNNING = {"PAUSED", "REMOVED", "ENDED", "PENDING", "NOT_ELIGIBLE", "MISCONFIGURED"}


@dataclass
class ItemChange:
    """One item's change. ``fields`` uses paths relative to ``resource`` (``amount_micros``, ``keyword.text``), in API
    units; ``key`` is the item's resource name (a temporary ``.../-1`` one for a create)."""

    resource: str
    key: str
    operation: str  # CREATE | UPDATE | REMOVE
    fields: dict[str, Any] = field(default_factory=dict)
    entity: str = ""
    name_field: str | None = None
    name: str = ""
    warnings: list[str] = field(default_factory=list)
    #: A create other operations in the same request refer to by ``key`` (a temporary ``.../-1`` resource name).
    temp_id: bool = False
    #: Extra fields to read (e.g. ``status`` to confirm a removal).
    reads: list[str] = field(default_factory=list)
    #: Field path -> how far Google may round the value and still count as applied (e.g. a target it computes).
    tolerance: dict[str, float] = field(default_factory=dict)
    #: Field path -> what people call it ("search partners"); defaults to the path in words.
    labels: dict[str, str] = field(default_factory=dict)
    #: Paths a create sends but Google never returns (``image_asset.data``): not compared on the read-back. On an update
    #: (a switch to a strategy's empty message, ``manual_cpc``) also not read before nor shown: ``expect`` says it.
    write_only: list[str] = field(default_factory=list)
    #: Read-only fields an update changes (a switch's ``bidding_strategy_type``): never sent, read before and after,
    #: shown as a line and compared on the read-back.
    expect: dict[str, Any] = field(default_factory=dict)
    #: An UPDATE on something Google makes along with a create in the same request (a new campaign's conversion goals,
    #: named by the campaign's temporary id): nothing to read before the send, read back under its real name after.
    on_new: bool = False
    #: Extra fields of the operation itself, beside the resource (a policy exemption on a new ad or keyword).
    operation_extra: dict[str, Any] = field(default_factory=dict)
    #: A value (a resource name) -> what a person calls it, on the item's change lines (a custom goal by its name).
    shown_as: dict[str, str] = field(default_factory=dict)
    #: Where the item sits in a launch tree (``ad_groups[0].keywords[2]``), echoed on its result and refusal.
    ref: str = ""
    #: A removal Google can't undo (``_area.removal``): its change line says ``"permanent": true``.
    permanent: bool = False
    #: The change makes something new even when it reads as an UPDATE (an applied recommendation that adds ad text): its
    #: change line says ``"makes_new": true``, so Clio waits for a person.
    makes_new: bool = False
    #: A change Google confirms by accepting it, not by a read (an applied recommendation's new ad or asset, which no read
    #: finds; a change Google finishes minutes later): accepted, it settles applied with this note; only a send whose
    #: outcome is lost settles unknown.
    accepted_note: str = ""


def _plain(value: Any) -> Any:
    # Google's enums are IntEnums: name them before the int check, or a status reads as 2.
    if isinstance(value, enum.Enum):
        return value.name
    if value is None or isinstance(value, str | int | float | bool):
        return value
    text = getattr(value, "text", None)
    if isinstance(text, str):  # an ad text asset (headline, description), with its pin if it has one
        return pinned_text(text, getattr(value, "pinned_field", None))
    asset = getattr(value, "asset", None)
    if isinstance(asset, str):  # a reference to an asset (an ad's image, video or carousel card): its resource name
        return asset
    name = getattr(value, "name", None)
    if isinstance(name, str):
        return name
    if hasattr(type(value), "pb") and hasattr(type(value), "meta"):  # any other message, as asked: names, not numbers
        return MessageToDict(type(value).pb(value), preserving_proto_field_name=True)
    if not isinstance(value, dict) and hasattr(value, "__iter__"):  # a repeated field
        return [_plain(v) for v in value]
    return value


#: A pin's value when a headline or description has none.
UNPINNED = {None, "", 0, "UNSPECIFIED", "UNKNOWN"}


def pinned_text(text: str, pin: Any) -> str:
    """A headline or description as shown and compared: ``Free returns (pinned to headline 1)`` when pinned, so a lost
    pin is a visible change, never a silent one."""
    pin = getattr(pin, "name", pin)  # Google's enum, or its name as asked
    return text if pin in UNPINNED else f"{text} (pinned to {str(pin).lower().replace('_', ' ')})"


def _comparable(value: Any) -> Any:
    """A value as asked (``[{"text": ...}]``) or as read (``["..."]``), in one form for comparing and showing."""
    if isinstance(value, dict) and "text" in value:
        return pinned_text(value["text"], value.get("pinned_field"))
    if isinstance(value, dict) and set(value) == {"asset"}:
        return value["asset"]
    if isinstance(value, list):
        return [_comparable(v) for v in value]
    return value


def _get(obj: Any, path: str) -> Any:
    for part in path.split("."):
        obj = getattr(obj, part, None)
        if obj is None:
            return None
    return _plain(obj)


def _nested(fields: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for path, value in fields.items():
        node = out
        parts = path.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return out


#: Resources that take policy exemptions -> the operation field that wraps the keys (None: the keys sit on the operation
#: itself). An ad's create and update take them; a keyword (ad_group_criterion) only its create (``_extra``).
EXEMPTIBLE = {"ad_group_ad": "policy_validation_parameter", "ad": "policy_validation_parameter", "ad_group_criterion": None}


def _extra(item: ItemChange, exemptions: list[dict[str, str]]) -> dict[str, Any]:
    """The operation's own fields beside the resource: the item's, and the call's policy exemptions where they go."""
    # Google honours an exemption on a keyword create, not on a keyword update (a bid or status change has no policy check).
    if not exemptions or item.resource not in EXEMPTIBLE or (item.resource == "ad_group_criterion" and item.operation != "CREATE"):
        return item.operation_extra
    keys = {"exempt_policy_violation_keys": list(exemptions)}
    wrapper = EXEMPTIBLE[item.resource]
    # ponytail: the call's keys replace an item's own; no caller sets both (the launch sets per-item keys, runs without).
    return {**item.operation_extra, **({wrapper: keys} if wrapper else keys)}


def _operation(item: ItemChange, exemptions: list[dict[str, str]] | tuple = ()) -> dict[str, Any]:
    kind = f"{item.resource}_operation"
    if item.operation == "UPDATE":
        return {kind: {"update": {"resource_name": item.key, **_nested(item.fields)}, "update_mask": {"paths": list(item.fields)},
                       **_extra(item, list(exemptions))}}
    if item.operation == "CREATE":
        body = _nested(item.fields)
        return {kind: {"create": {"resource_name": item.key, **body} if item.temp_id else body, **_extra(item, list(exemptions))}}
    if item.operation == "REMOVE":
        return {kind: {"remove": item.key}}
    raise ValueError(f"Unknown operation {item.operation!r}.")


def money(micros: Any, currency: str) -> str:
    return f"{int(micros) / 1_000_000:.2f} {currency}".strip()


#: Fields whose values are Google's enums: shown as words ("Target CPA", "Exact"), never a person's own text.
ENUM_FIELDS = ("scope", "status", "match_type", "bidding_strategy_type", "advertising_channel_type", "positive_geo_target_type",
               "negative_geo_target_type", "location", "contains_eu_political_advertising", "time_unit", "expansion_level",
               "upload_key_type", "category", "counting_type", "attribution_model", "operation", "origin")
ACRONYMS = {"CPA", "CPC", "CPM", "CPV", "ROAS", "URL"}


#: Enum values whose words aren't their name's (Google's own names: a strategy, product names), also at the start of a
#: longer value (PERFORMANCE_MAX_OPT_IN reads "Performance Max opt in").
NAMED_ENUMS = {"TARGET_SPEND": "Maximize clicks", "PERFORMANCE_MAX": "Performance Max", "DEMAND_GEN": "Demand Gen",
               "AI_MAX": "AI Max", "YOUTUBE": "YouTube"}


def _enum_words(value: str) -> str:
    named = next((k for k in NAMED_ENUMS if value == k or value.startswith(k + "_")), None)
    words = value[len(named) + 1:].split("_") if named else value.split("_")
    text = " ".join(w if w in ACRONYMS else w.lower() for w in words if w)
    if named:
        return f"{NAMED_ENUMS[named]} {text}".strip()
    return text[:1].upper() + text[1:]


def lower_words(value: str) -> str:
    """``_enum_words`` inside a sentence: lowercase, but names stay as Google writes them ("a Performance Max campaign")."""
    text = _enum_words(value)
    return text if any(value == k or value.startswith(k + "_") for k in NAMED_ENUMS) else text.lower()


def _percent(number: float) -> str:
    return f"{number:g}%"


def _cap(cap: dict[str, Any]) -> str:
    key = cap.get("key") or {}
    length, unit = int(key.get("time_length") or 1), str(key.get("time_unit") or "").lower()
    event = str(key.get("event_type") or "").lower().replace("_", " ")
    level = "" if key.get("level") in (None, "CAMPAIGN") else f" ({_enum_words(key['level']).lower()})"
    return f"{cap.get('cap')} {event}s per {unit if length == 1 else f'{length} {unit}s'}{level}"


#: The last part of a path -> its value in words, where Google's form isn't (the launch's words and units).
_AUTOMATION_WORDS = {kind: key.replace("_", " ").replace("url", "URL")
                     for key, kind in {**settings.AUTOMATION, **settings.AD_AUTOMATION}.items()}


def _automation(v: Any) -> str:
    return ", ".join(f"{_AUTOMATION_WORDS.get(s.get('asset_automation_type'), s.get('asset_automation_type'))} "
                     f"{'on' if s.get('asset_automation_status') == 'OPTED_IN' else 'off'}" for s in v) or "none"


#: A remarketing rule's built-in variables (v26 ``UserListRuleItemInfo.name``).
_RULE_SUBJECTS = {"url__": "URL", "ref_url__": "referrer URL"}


def _page(operand: dict[str, Any]) -> str:
    """One operand of a website visitor list: its rule items (AND within a group, OR between groups) and days."""
    groups = []
    for group in (operand.get("rule") or {}).get("rule_item_groups") or []:
        said, words = None, []
        for item in group.get("rule_items") or []:
            rule = item.get("string_rule_item") or item.get("number_rule_item") or item.get("date_rule_item") or {}
            subject = _RULE_SUBJECTS.get(item.get("name"), item.get("name"))
            words.append(("" if subject == said else f"whose {subject} ")
                         + f"{_enum_words(str(rule.get('operator'))).lower()} {rule.get('value')}")
            said = subject
        groups.append(" and ".join(words))
    return f"a page {' or '.join(groups)} in the last {operand.get('lookback_window_days')} days"


def _visited(v: list[dict[str, Any]]) -> str:
    """Who a website visitor list takes (its inclusive operands; Qore makes one, a visit to any of its pages)."""
    return "Visited " + " or ".join(_page(o) for o in v) if v else "no one"


def _left_out(v: list[dict[str, Any]]) -> str:
    return "Not those who visited " + " or ".join(_page(o) for o in v) if v else "no one"


_LOGIC = {"ALL": "all of", "ANY": "any of", "NONE": "none of"}


def _combined(v: list[dict[str, Any]]) -> str:
    """A combined list's rules; the lists are resource names here, named by the item's ``shown_as``."""
    text = "; ".join(f"{_LOGIC.get(r.get('operator'), r.get('operator'))}: "
                     + ", ".join(str(o.get("user_list")) for o in r.get("rule_operands") or []) for r in v)
    return text[:1].upper() + text[1:] or "none"


_MEMBERS = {"KEYWORD": "keyword", "URL": "website", "APP": "app", "PLACE_CATEGORY": "place category"}


_MINUTES = {"ZERO": "00", "FIFTEEN": "15", "THIRTY": "30", "FORTY_FIVE": "45"}


def _slot(s: dict[str, Any]) -> str:
    """An asset's days and hours as read or asked (Google's JSON leaves out an hour of 0)."""
    def at(hour: str, minute: str) -> str:
        return f"{int(s.get(hour) or 0)}:{_MINUTES.get(str(s.get(minute) or 'ZERO'), '00')}"
    return f"{str(s.get('day_of_week')).title()} {at('start_hour', 'start_minute')}-{at('end_hour', 'end_minute')}"


def _offer(o: dict[str, Any]) -> str:
    price = o.get("price") or {}
    unit = f" {_enum_words(str(o['unit'])).lower()}" if o.get("unit") not in (None, *UNSET_ENUMS) else ""
    return f"{o.get('header')} ({o.get('description')}): {money(price.get('amount_micros') or 0, str(price.get('currency_code') or ''))}{unit}"


#: A path's last part (or its last parts, ``lead_form_asset.fields``, where the last alone is too common) -> its value in
#: words.
WORDS: dict[str, Callable[[Any], str]] = {
    "ad_schedule_targets": lambda v: ", ".join(_slot(s) for s in v) or "all days and hours",
    "percent_off": lambda v: _percent(v / 10_000),
    "price_offerings": lambda v: "; ".join(_offer(o) for o in v) or "none",
    "lead_form_asset.fields": lambda v: ", ".join(_enum_words(str(f.get("input_type"))).lower() for f in v) or "none",
    "custom_question_fields": lambda v: " | ".join(str(q.get("custom_question_text")) for q in v) or "none",
    "target_roas": lambda v: _percent(v * 100),
    "conversion_rate_modifier": lambda v: f"{(v - 1) * 100:+.4g}%",
    "devices": lambda v: ", ".join(_enum_words(str(d)) for d in v) or "all devices",
    "advertising_channel_types": lambda v: ", ".join(_enum_words(str(d)) for d in v) or "none",
    "location_fraction_micros": lambda v: _percent(v / 10_000),
    "target_roas_tolerance_percent_millis": lambda v: _percent(v / 1000),
    "campaign_priority": lambda v: {0: "Low", 1: "Medium", 2: "High"}.get(v, str(v)),
    "goal_config_level": lambda v: {"CUSTOMER": "the account's goals", "CAMPAIGN": "this campaign's own goals"}.get(v, v),
    "asset_automation_settings": _automation,
    "ad_group_ad_asset_automation_settings": _automation,
    "excluded_parent_asset_field_types": lambda v: ", ".join(_enum_words(str(t)).lower() for t in v) or "none",
    "final_app_urls": lambda v: ", ".join(f"{'iOS' if p.get('os_type') == 'IOS' else 'Android'}: {p.get('url')}" for p in v) or "none",
    "url_custom_parameters": lambda v: ", ".join(f"{p.get('key')}={p.get('value')}" for p in v) or "none",
    "frequency_caps": lambda v: ", ".join(_cap(c) for c in v) or "none",
    "messaging_restrictions": lambda v: " | ".join(str(r.get("restriction_text")) for r in v) or "none",
    "members": lambda v: ", ".join(f"{_MEMBERS.get(m.get('member_type'), m.get('member_type'))}: "
                                   f"{m.get(str(m.get('member_type')).lower())}" for m in v) or "none",  # a custom segment's
    "inclusive_operands": _visited,  # a website visitor list's (rule_based_user_list.flexible_rule_user_list)
    "exclusive_operands": _left_out,
    "rules": _combined,  # a combined list's (logical_user_list.rules)
    # a remarketing list's conversion actions (basic_user_list.actions), named by the item's ``shown_as``
    "actions": lambda v: ", ".join(str(a.get("conversion_action") or a.get("remarketing_action")) for a in v) or "none",
    "target_restrictions": lambda v: ", ".join(
        f"{_enum_words(str(r.get('targeting_dimension')))}: {'observation' if r.get('bid_only') else 'targeting'}"
        for r in v) or "none",
}
#: What a cleared field (sent empty, read back empty) means.
CLEARED = {"end_date_time": "no end date"}
#: Fields where 0 is Google's "not set" (a proto read returns 0, never None, for one not set); a priority of 0 is Low.
ZERO_UNSET = ("conversion_rate_modifier", "target_roas", "location_fraction_micros", "target_roas_tolerance_percent_millis", "target_count",
              "value_multiplier", "additional_value", "high_lifetime_value_multiplier", "additional_high_lifetime_value")
#: Amounts Google takes in the account's currency units, not micros (a goal's extra value per conversion).
MONEY_UNITS = ("additional_value", "additional_high_lifetime_value")
#: Google's enum values that mean nothing is set.
UNSET_ENUMS = ("UNSPECIFIED", "UNKNOWN")


#: Switches Google words the other way round: true means the setting (product feed, search term matching) is off.
INVERTED = frozenset({"shopping_setting.disable_product_feed", "ai_max_ad_group_setting.disable_search_term_matching"})


def _readable(path: str, value: Any, currency: str) -> str:
    value = _comparable(value)
    last = path.rsplit(".", 1)[-1]
    # A proto read returns its type's default for a field not set: "" , UNSPECIFIED, 0.
    if isinstance(value, bool):  # a switch
        return "on" if value != (path in INVERTED) else "off"
    if value is None or value == "" or value in UNSET_ENUMS or (last in ZERO_UNSET and not value):
        return CLEARED.get(last, "not set")
    words = next((w for k, w in WORDS.items() if path == k or path.endswith("." + k)), None)
    if words is not None:
        return words(value)
    if last in ENUM_FIELDS and isinstance(value, str) and value.isupper():
        return _enum_words(value)
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return " | ".join(value)
    if path.endswith("_micros") and isinstance(value, int | float):
        return money(value, currency) if value else "not set"
    if last in MONEY_UNITS and isinstance(value, int | float) and currency:
        return money(value * 1_000_000, currency)
    if isinstance(value, list | dict):
        return json.dumps(value, sort_keys=True, default=str)
    return str(value)


def _shown_as(item: ItemChange, path: str, value: Any, currency: str) -> str:
    named = item.shown_as
    if isinstance(value, str) and value in named:
        return named[value]
    if isinstance(value, bool) and str(value) in named:  # a switch the item names its own way ("True": "dismissed")
        return named[str(value)]
    if isinstance(value, list) and value and all(isinstance(v, str | int) and str(v) in named for v in value):
        return ", ".join(named[str(v)] for v in value)  # a list of ids (a lookalike's seed lists)
    text = _readable(path, value, currency)
    linked = sorted((k for k in named if k.startswith("customers/")), key=len, reverse=True)
    if linked and isinstance(value, list | dict):  # resource names inside a message (a combined list's lists)
        text = re.sub("|".join(re.escape(k) + r"(?![\w~-])" for k in linked), lambda m: named[m.group(0)], text)
    return text


def _field_label(path: str) -> str:
    return path.removesuffix("_micros").replace(".", " ").replace("_", " ")


#: What a compact answer keeps of each result: enough for a caller that ties results to its own rows.
COMPACT_RESULT_KEYS = ("ref", "item_key", "id", "name", "outcome", "reason", "note", "status_corrected", "status_found")


def compact(answer: dict[str, Any]) -> dict[str, Any]:
    """The answer without the per-field lines and the serving state (a launch's preview runs to hundreds of kilobytes):
    status, checksum, refusals and each result's verdict. For callers that read it, not for showing a person."""
    out = {k: v for k, v in answer.items() if k not in ("change_items", "state", "message")}
    if isinstance(out.get("results"), list):
        out["results"] = [{k: r[k] for k in COMPACT_RESULT_KEYS if k in r} for r in out["results"]]
    return out


def gaql_path(path: str) -> str:
    """A library field path in Google's query language: the library adds ``_`` to names Python reserves
    (``type_``), GAQL does not (``ad_group.type``)."""
    return ".".join(part.removesuffix("_") for part in path.split("."))


def _shown(item: ItemChange) -> dict[str, Any]:
    """The fields a person sees change on an existing item, and that are read back: what it expects, then what it sends
    less the write-only paths."""
    if item.operation == "CREATE":
        return item.fields
    return {**item.expect, **{p: v for p, v in item.fields.items() if p not in item.write_only}}


def read_current(client: Any, customer_id: str, items: list[ItemChange]) -> dict[str, dict[str, Any]]:
    """Current values of the fields each existing item's change touches, one query per resource type."""
    by_resource: dict[str, list[ItemChange]] = {}
    for item in items:
        if item.operation != "CREATE" and not item.on_new:
            by_resource.setdefault(item.resource, []).append(item)
    out: dict[str, dict[str, Any]] = {}
    service = client.get_service("GoogleAdsService")
    for resource, group in by_resource.items():
        paths = sorted(
            {p for item in group for p in _shown(item)}
            | {item.name_field for item in group if item.name_field}
            | {p for item in group for p in item.reads}
        )
        select = ", ".join([f"{resource}.resource_name", *[f"{resource}.{gaql_path(p)}" for p in paths]])
        keys = ", ".join(f"'{item.key}'" for item in group)
        query = f"SELECT {select} FROM {resource} WHERE {resource}.resource_name IN ({keys})"
        rows = _planning.with_retry(lambda q=query: list(service.search(customer_id=customer_id, query=q)))
        for row in rows:
            obj = getattr(row, resource)
            out[obj.resource_name] = {p: _get(obj, p) for p in paths}
    return out


def _serving(name: Any) -> str | None:
    """The resource of an existing item Google reports serving for, from its resource name; None otherwise."""
    parts = str(name).split("/")
    # Digits only: a temporary id has nothing to read yet, and text shaped like a name never reaches a query.
    if len(parts) != 4 or parts[0] != "customers" or not re.fullmatch(r"\d+(~\d+)*", parts[3]):
        return None
    return SERVING.get(parts[2])


def _state_keys(items: list[ItemChange]) -> list[str]:
    """What the state is read for: each changed item, and for a new item what it goes into (its ad group...)."""
    keys: list[str] = []
    for item in items:
        names = [v for v in item.fields.values() if isinstance(v, str)] if item.operation == "CREATE" else [item.key]
        keys += [n for n in names if _serving(n) and n not in keys]
    return keys


def read_state(client: Any, customer_id: str, names: list[str]) -> dict[str, dict[str, Any]]:
    """Google's status, primary_status and primary_status_reasons per item. Context for the caller, never part of the
    checksum (serving can change on its own between preview and confirm); a failed read gives {}."""
    probes = [ItemChange(resource=_serving(n) or "", key=n, operation="UPDATE", fields=dict.fromkeys(STATE))
              for n in names if _serving(n)]
    try:
        return read_current(client, customer_id, probes) if probes else {}
    except Exception:
        return {}


def _not_running(item: ItemChange, state: dict[str, dict]) -> str | None:
    """The card's warning for a new keyword or ad going into an ad group or campaign that isn't running."""
    if item.operation != "CREATE" or item.resource not in ("ad_group_criterion", "ad_group_ad") or item.fields.get("negative"):
        return None
    for value in item.fields.values():
        now = state.get(value) if isinstance(value, str) else None
        if now and now.get("primary_status") in NOT_RUNNING:
            why = ", ".join(str(r).lower().replace("_", " ") for r in now.get("primary_status_reasons") or [])
            what = (_serving(value) or "").replace("_", " ")
            return f"Its {what} isn't running ({why or str(now['primary_status']).lower()}), so this won't serve until that changes."
    return None


def _digest_bytes(value: Any) -> str:
    """How a value with no JSON form enters the checksum: an image's bytes as their digest (their repr is several times
    their size), anything else as its text."""
    if isinstance(value, bytes | bytearray):
        return "sha256:" + hashlib.sha256(value).hexdigest()
    return str(value)


def checksum(customer_id: str, operations: list[dict], current: dict[str, dict]) -> str:
    payload = json.dumps([customer_id, operations, current], sort_keys=True, default=_digest_bytes, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _jump(old: Any, new: Any) -> bool:
    return isinstance(old, int | float) and isinstance(new, int | float) and old > 0 and (
        new > old * JUMP_FACTOR or new * JUMP_FACTOR < old
    )


def _ceiling(path: str, currency: str) -> int:
    """Absolute backstop for an amount in the account's currency, whatever its current value: a bid or a budget/target."""
    bid = path.endswith(("cpc_bid_micros", "cpc_bid_ceiling_micros"))
    return _limits.max_cpc_bid_micros(currency) if bid else _limits.max_amount_micros(currency)


def _check_ceilings(item: ItemChange, currency: str) -> None:
    for path, value in item.fields.items():
        if path.endswith("_micros") and isinstance(value, int | float) and value > _ceiling(path, currency):
            where = f"{item.name}: " if item.name else ""
            raise ValueError(
                f"{where}{item.labels.get(path) or _field_label(path)} {_readable(path, value, currency)} is over the "
                f"safety ceiling (the most is {_readable(path, _ceiling(path, currency), currency)}); check the amount "
                "(amounts are in the account's currency, not micros)."
            )


def _prepare(items: list[ItemChange], current: dict[str, dict], currency: str, allow_large_change: bool) -> None:
    for item in items:
        if item.operation == "CREATE" or item.on_new:  # nothing to compare a new item with; ceilings still hold
            _check_ceilings(item, currency)
            continue
        now = current.get(item.key)
        if now is None:
            raise ValueError(f"{item.entity or item.resource} {item.key} was not found in this account.")
        if item.name_field and now.get(item.name_field):
            item.name = str(now[item.name_field])
        _check_ceilings(item, currency)
        for path, value in item.fields.items():
            if path.endswith("_micros") and _jump(now.get(path), value):
                message = (
                    f"{item.labels.get(path) or _field_label(path)} {_readable(path, now.get(path), currency)} → {_readable(path, value, currency)} "
                    f"is more than {JUMP_FACTOR}× up or down"
                )
                if not allow_large_change:
                    raise ValueError(f"{message}; pass allow_large_change=true if that is intended.")
                item.warnings.append(message)


def _change_items(items: list[ItemChange], current: dict[str, dict], currency: str) -> list[dict[str, Any]]:
    lines = []
    for item in items:
        now = current.get(item.key, {})
        if item.operation == "REMOVE":
            lines.append(
                {
                    "operation": "REMOVE",
                    "entity_readable": item.entity or item.resource,
                    "primary_key_readable": item.name or item.key,
                    "field_readable": (item.entity or item.resource).lower(),
                    "value_readable": "removed",
                    "original_value_readable": item.name or item.key,
                    "item_key": item.key,
                    "warnings": list(item.warnings),
                    **({"permanent": True} if item.permanent else {}),
                    **({"makes_new": True} if item.makes_new else {}),
                }
            )
            continue
        shown_before = len(lines)
        for path, value in _shown(item).items():
            if item.operation == "CREATE" and isinstance(value, str) and value.startswith("customers/"):
                continue  # a link to another item (its ad group, budget...): named by the item, not a change line
            if item.labels.get(path) == "":
                continue  # the tool marked this field as not news to a person (e.g. "negative: true")
            lines.append(
                {
                    "operation": item.operation,
                    "entity_readable": item.entity or item.resource,
                    "primary_key_readable": item.name or item.key,
                    "field_readable": item.labels.get(path) or _field_label(path),
                    "value_readable": _shown_as(item, path, value, currency),
                    "original_value_readable": (
                        "" if item.operation == "CREATE" or item.on_new
                        else "none" if path.endswith("bid_modifier") and not now.get(path)
                        else _shown_as(item, path, now.get(path), currency)
                    ),
                    "item_key": item.key,
                    "warnings": list(item.warnings),
                    **({"makes_new": True} if item.makes_new else {}),
                }
            )
        if item.operation == "CREATE" and len(lines) == shown_before:  # only links (e.g. a list attached to a campaign)
            lines.append(
                {
                    "operation": "CREATE",
                    "entity_readable": item.entity or item.resource,
                    "primary_key_readable": item.name or item.key,
                    "field_readable": (item.entity or item.resource).lower(),
                    "value_readable": "added",
                    "original_value_readable": "",
                    "item_key": item.key,
                    "warnings": list(item.warnings),
                    **({"makes_new": True} if item.makes_new else {}),
                }
            )
    refs = {item.key: item.ref for item in items if item.ref}
    for line in lines:  # the line's part of a launch tree, so a caller can drop just that part
        if line["item_key"] in refs:
            line["ref"] = refs[line["item_key"]]
    return lines


def _partial_failures(response: Any) -> tuple[dict[int, str], str]:
    """(operation index -> Google's message, the message of any error that can't be tied to an operation) from a
    partial-failure response. The second part non-empty means a row not named in the first may still have failed."""
    status = getattr(response, "partial_failure_error", None)
    details = getattr(status, "details", None) if status else None
    code = getattr(status, "code", 0) if status else 0
    if not details:
        return {}, (str(getattr(status, "message", "") or f"Google reported an error (code {code}).") if code else "")
    out: dict[int, str] = {}
    loose: list[str] = []
    for detail in details:
        # Each detail names its own API version (…/google.ads.googleads.v26.errors.GoogleAdsFailure),
        # so decoding follows whatever version the call used.
        package = detail.type_url.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        failure_type = importlib.import_module(f"{package}.types.errors").GoogleAdsFailure
        failure = failure_type.deserialize(detail.value)
        for error in failure.errors:
            elements = list(error.location.field_path_elements)
            index = next((e.index for e in elements if e.field_name in ("mutate_operations", "operations", "conversion_adjustments")), None)
            if index is not None:
                out.setdefault(int(index), explain(error))
            else:
                loose.append(explain(error))
    return out, "; ".join(dict.fromkeys(loose))


def _failed_indexes(response: Any) -> dict[int, str]:
    """Operation index -> Google's message, from a partial-failure response."""
    return _partial_failures(response)[0]


def _operation_index(error: Any) -> int | None:
    location = getattr(error, "location", None)
    elements = list(getattr(location, "field_path_elements", None) or [])
    index = next((e.index for e in elements if e.field_name in ("mutate_operations", "operations")), None)
    return int(index) if index is not None else None


def _has(message: Any, name: str) -> bool:
    try:
        return type(message).pb(message).HasField(name)
    except (AttributeError, TypeError, ValueError):
        return False


def _policy(error: Any) -> dict[str, Any] | None:
    """Google's policy finding on one error: its topic, whether it can be exempted, and the key an exemption names."""
    details = getattr(error, "details", None)
    if details is None or not (_has(details, "policy_violation_details") or _has(details, "policy_finding_details")):
        return None
    violation = details.policy_violation_details
    entries = list(details.policy_finding_details.policy_topic_entries)
    topic = entries[0].topic if entries else (violation.key.policy_name or violation.external_policy_name)
    return {
        "topic": topic,
        "exemptible": bool(violation.is_exemptible),
        "key": {"policy_name": violation.key.policy_name, "violating_text": violation.key.violating_text},
    }


def refusals_of(exc: GoogleAdsException, items: list[ItemChange]) -> list[dict[str, Any]]:
    """One line per error in Google's refusal, tied to the item (operation index) it is about when Google says."""
    out = []
    for error in getattr(getattr(exc, "failure", None), "errors", []) or []:
        index = _operation_index(error)
        item = items[index] if index is not None and index < len(items) else None
        out.append({
            "index": index if item is not None else None,
            "item_key": item.key if item is not None else "",
            "name": (item.name or item.key) if item is not None else "",
            "reason": explain(error),
            "policy": _policy(error),
            **({"ref": item.ref} if item is not None and item.ref else {}),
        })
    if not out:
        out.append({"index": None, "item_key": "", "name": "", "reason": google_ads_error_message(exc), "policy": None})
    return out


def _google_refusal(exc: BaseException) -> GoogleAdsException | None:
    """The GoogleAdsException behind ``exc`` (``_planning.with_retry`` re-raises it as a plain sentence), else None."""
    while exc is not None:
        if isinstance(exc, GoogleAdsException):
            return exc
        exc = exc.__cause__
    return None


def _transient(exc: GoogleAdsException) -> bool:
    """Whether every error Google sent is one of its internal errors (TRANSIENT_ERROR, INTERNAL_ERROR, DEADLINE...): it
    cannot promise the request was not committed, so the outcome is unknown, never "refused"."""
    errors = list(getattr(getattr(exc, "failure", None), "errors", None) or [])
    if not errors:
        return False
    for error in errors:
        code = getattr(error, "error_code", None)
        try:
            which = type(code).pb(code).WhichOneof("error_code")
        except (AttributeError, TypeError, ValueError):
            return False
        if which != "internal_error":
            return False
    return True


def _refused_send(exc: GoogleAdsException, items: list[ItemChange], atomic: bool) -> dict[int, str]:
    """Item index -> why it was not applied, when Google refused the whole request. An item Google named gets its own
    reason; in an all-or-nothing request every other item was refused because of those, and says so."""
    refusals = refusals_of(exc, items)
    named = {r["index"]: r["reason"] for r in refusals if r["index"] is not None}
    if not named or not atomic:
        message = "; ".join(f"{r['name']}: {r['reason']}" if r["name"] else r["reason"] for r in refusals)
        return dict.fromkeys(range(len(items)), message)
    causes = ", ".join(items[i].name or items[i].key for i in sorted(named))
    other = f"not created: another item in this launch was refused (see {causes})."
    return {i: named.get(i, other) for i in range(len(items))}


def _result_name(result: Any) -> str:
    try:
        pb = type(result).pb(result)
        which = pb.WhichOneof("response")
        return getattr(getattr(result, which), "resource_name", "") if which else ""
    except (AttributeError, TypeError, ValueError):  # ValueError: a result type with no "response" oneof
        return getattr(result, "resource_name", "")


def _message(value: Any) -> Any:
    """A message in one form whether asked or read: Google's JSON leaves out fields at their default (0, "", false)
    and writes 64-bit numbers (an amount in micros) as text."""
    if isinstance(value, dict):
        out = {k: _message(v) for k, v in value.items()}
        return {k: v for k, v in out.items() if v not in (None, "", 0, [], {}) and v not in UNSET_ENUMS}
    if isinstance(value, list):
        return [_message(v) for v in value]
    # Whole numbers as int (exact for int64 micros, where a float would round past 2**53); 2.0 and "2" compare equal.
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value):
        return int(value)
    return int(value) if isinstance(value, float) and value.is_integer() else value


def _same(asked: Any, read: Any, tolerance: float = 0.0) -> bool:
    """Whether what was read back is what was asked: numbers as numbers (0 == 0.0), within ``tolerance``."""
    asked, read = _comparable(asked), _comparable(read)
    if asked is None:  # a cleared field reads back empty
        return read in (None, "", 0, [], {})
    if isinstance(asked, int | float) and isinstance(read, int | float) and not isinstance(asked, bool):
        return math.isclose(asked, read, rel_tol=1e-9, abs_tol=max(tolerance, 1e-9))
    if isinstance(asked, list | dict):  # a message as asked and as read
        return json.dumps(_message(asked), sort_keys=True, default=str) == json.dumps(_message(read), sort_keys=True, default=str)
    return str(asked) == str(read)


#: Fields Google keeps as a set: it reads them back in its own order (a list's conversion actions, its pages).
UNORDERED = ("basic_user_list.actions", "inclusive_operands", "exclusive_operands")


def _set_key(value: Any) -> str:
    return json.dumps(_message(_comparable(value)), sort_keys=True, default=str)


def _same_field(path: str, asked: Any, read: Any, tolerance: float = 0.0) -> bool:
    """``_same`` for one field. Google never starts a campaign in the past: a start asked for earlier today (midnight)
    begins when it is created, so a start read back later the same day is the start that was asked for."""
    if path.endswith(UNORDERED) and isinstance(asked, list) and isinstance(read, list):
        return sorted(map(_set_key, asked)) == sorted(map(_set_key, read))
    # Google moves a past-visitors request on to FINISHED once it has added them.
    if path.endswith("prepopulation_status") and asked == "REQUESTED":
        return read in ("REQUESTED", "FINISHED")
    if path.endswith("start_date_time") and isinstance(asked, str) and isinstance(read, str):
        return read[:10] == asked[:10] and read >= asked
    # ponytail: Google's old "no end" date; whether v26 reads a cleared end back empty or as this is unproven (Part L).
    if path.endswith("end_date_time") and asked is None and str(read).startswith("2037-12-30"):
        return True
    return _same(asked, read, tolerance)


def _made(items: list[ItemChange], failed: dict, results: list) -> dict[int, str]:
    """Item index -> the resource name Google gave each create it did not refuse."""
    out = {}
    for i, item in enumerate(items):
        if (item.operation == "CREATE" or item.on_new) and i not in failed and i < len(results):
            made = _result_name(results[i])
            if made:
                out[i] = made
    return out


def _swap(value: Any, real: dict[str, str]) -> Any:
    """A value as Google stores it: temporary resource names (``.../-1``) replaced by the real ones."""
    if isinstance(value, str):
        return real.get(value, value)
    if isinstance(value, list):
        return [_swap(v, real) for v in value]
    return value


def _read_back_probes(items: list[ItemChange], made: dict[int, str], real: dict[str, str]) -> dict[int, ItemChange]:
    """One read per created item: the fields it asked for (in Google's terms, ``real`` names for temporary ones), under
    its real name."""
    return {
        i: ItemChange(resource=items[i].resource, key=name, operation="UPDATE", tolerance=items[i].tolerance,
                      fields={p: _swap(v, real) for p, v in items[i].fields.items() if p not in items[i].write_only})
        for i, name in made.items()
    }


def _settle_create(base: dict, made: str, probe: ItemChange | None, created_now: dict | None, currency: str) -> dict:
    out = {**base, "item_key": made, "id": made.rsplit("/", 1)[-1].rsplit("~", 1)[-1]}
    now = created_now.get(made) if created_now is not None else None
    if probe is None or now is None:
        return {**out, "outcome": "unknown",
                "reason": "Google created it, but it could not be read back; check it in Google Ads before adding it again."}
    kept = {p: v for p, v in probe.fields.items() if not _same_field(p, v, now.get(p), probe.tolerance.get(p, 0.0))}
    if not kept:
        return {**out, "outcome": "applied"}
    shown = "; ".join(
        f"{_field_label(p)} = {_readable(p, now.get(p), currency)}, not {_readable(p, v, currency)}" for p, v in kept.items()
    )
    return {**out, "outcome": "not_applied", "reason": f"Google created it with {shown}."}


def _settle(item: ItemChange, index: int, failed: dict, results: list, after: dict | None, lost: str, currency: str,
            made: dict[int, str] | None = None, probes: dict[int, ItemChange] | None = None,
            created_now: dict | None = None, real: dict[str, str] | None = None) -> dict:
    base = {"item_key": item.key, "name": item.name or item.key, "operation": item.operation,
            **({"ref": item.ref} if item.ref else {})}
    if index in failed:
        return {**base, "outcome": "not_applied", "reason": failed[index]}
    if item.accepted_note and not lost:
        return {**base, "outcome": "applied", "note": item.accepted_note}
    if item.operation == "CREATE" or item.on_new:
        if made and index in made:
            return _settle_create(base, made[index], (probes or {}).get(index), created_now, currency)
        reason = (f"No answer from Google ({lost})" if lost else "Google answered, but what it made could not be found to read back")
        return {**base, "outcome": "unknown", "reason": f"{reason}; check in Google Ads before adding again."}
    if after is None:
        return {**base, "outcome": "unknown", "reason": f"Could not read the item back ({lost or 'read failed'})."}
    now = after.get(item.key)
    if item.operation == "REMOVE":
        gone = now is None or now.get("status") == "REMOVED"
        return {**base, "outcome": "applied" if gone else "not_applied", **({} if gone else {"reason": "Still there in Google Ads."})}
    if now is None:
        return {**base, "outcome": "unknown", "reason": "The item could not be found after the change."}
    # An asset made in the same request is named by its temporary id in the update and by its real one in Google.
    kept = {p: v for p, v in _shown(item).items()
            if not _same_field(p, _swap(_comparable(v), real or {}), now.get(p), item.tolerance.get(p, 0.0))}
    nows = "; ".join(_readable(p, now.get(p), currency) for p in _shown(item))
    if not kept:
        return {**base, "outcome": "applied", "now": nows}
    shown = "; ".join(f"{_field_label(p)} {_readable(p, now.get(p), currency)}" for p in kept)
    return {**base, "outcome": "not_applied", "now": nows, "reason": f"Google kept {shown}."}


def stale(customer_id: str, reason: str = "") -> dict[str, Any]:
    """The confirm answer when the items changed since the preview: nothing is written. ``reason``, when the change
    is known (a product group gone), is said too, so the person needn't preview again to learn it."""
    why = f": {reason.rstrip('.')}." if reason else "."
    return {
        "status": "STALE",
        "customer_id": customer_id,
        "results": [],
        "message": f"The items changed in Google Ads since the preview (or the parameters differ){why} Nothing was "
        "written; preview again.",
    }


_ASSET_RN = re.compile(r"customers/\d+/assets/[\w~-]+")


def _name_assets(client: Any, customer_id: str, items: list[ItemChange], current: dict[str, dict]) -> None:
    """An ad's lines name its images, logos, videos and cards (current and new) instead of their resource names: one
    read for the existing ones; an asset made in the same request is "new image (file name)". A read that fails
    leaves the resource name: a name is never worth a refusal."""
    ads = [i for i in items if i.resource in ("ad", "ad_group_ad")]
    refs = list(dict.fromkeys(
        _ASSET_RN.findall(json.dumps([[i.fields for i in ads], [current.get(i.key) for i in ads]], default=str))))
    if not refs:
        return
    from . import _area  # _area imports this module

    found = _area.names(client, customer_id, refs)
    for item in items:
        if item.resource == "asset" and item.temp_id and item.key in refs:
            what = item.entity or "asset"
            what = what if what.startswith("YouTube") else what.lower()
            file = next((item.fields[p] for p in ("name", "youtube_video_asset.youtube_video_id",
                                                  "demand_gen_carousel_card_asset.headline") if item.fields.get(p)), "")
            found.setdefault(item.key, f"new {what} ({file})" if file else f"new {what}")
    for item in ads:
        item.shown_as = {**{rn: found[rn] for rn in refs if rn in found}, **item.shown_as}


def run(
    client: Any,
    customer_id: str,
    items: list[ItemChange],
    *,
    validate_only: bool,
    checksum: str | None,
    currency: str,
    allow_large_change: bool = False,
    send: Callable[[], tuple[dict[int, str], list[Any]]] | None = None,
    atomic: bool = False,
    exemptions: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Preview or confirm ``items`` on one account; see the module docstring.

    ``send`` replaces the Mutate call for changes Google makes another way (applying a recommendation): it returns
    (item index -> Google's refusal, results). Google has no dry run for those, so the preview is built from reads
    alone. ``exemptions`` (policy violation keys) go on every create and update of an ad, and every keyword create.
    """
    if not items:
        raise ValueError("Give at least one item to change.")
    sent_alone = sorted({item.resource for item in items if item.resource in OWN_SERVICE})
    if send is None and sent_alone and len({item.resource for item in items}) > 1:
        raise ValueError(f"{sent_alone[0]} items are sent on their own, not together with other kinds.")
    own = OWN_SERVICE.get(items[0].resource) if send is None else None  # ``send`` makes the change another way
    service = client.get_service(own[0] if own else "GoogleAdsService")
    mutate = getattr(service, own[1] if own else "mutate")
    operations = [_operation(item, exemptions or ()) for item in items]
    sent = [next(iter(op.values())) for op in operations] if own else operations  # what the request carries
    key = "operations" if own else "mutate_operations"
    current = read_current(client, customer_id, items)
    _prepare(items, current, currency, allow_large_change)
    expected = globals()["checksum"](customer_id, operations, current)

    if validate_only:
        _name_assets(client, customer_id, items, current)
        state = read_state(client, customer_id, _state_keys(items))
        for item in items:
            note = _not_running(item, state)
            if note:
                item.warnings.append(note)
        if send is None:
            try:
                _planning.with_retry(
                    lambda: mutate(request={"customer_id": customer_id, key: sent, "validate_only": True})
                )
            except RuntimeError as exc:
                refused = _google_refusal(exc)
                if refused is None:
                    raise
                return {
                    "status": "REFUSED",
                    "customer_id": customer_id,
                    "refusals": refusals_of(refused, items),
                    "message": "Google refused this preview; nothing was changed. Fix the items named and preview again.",
                }
        return {
            "status": "PROPOSED",
            "validate_only": True,
            "customer_id": customer_id,
            "checksum": expected,
            "change_items": _change_items(items, current, currency),
            "state": state,
            "message": (
                "Nothing has changed. Show change_items to the user and wait for approval, then call again with "
                "validate_only=false, the same parameters and this checksum."
            ),
        }

    if not checksum:
        raise ValueError("A checksum from a validate_only=true call is required to apply.")
    if checksum.strip().lower() != expected:
        return stale(customer_id)

    lost, failed, results = "", {}, []
    try:
        if send is not None:
            failed, results = send()
        else:
            response = mutate(
                request={
                    "customer_id": customer_id,
                    key: sent,
                    **({} if own else {
                        # Linked creates (temporary ids) must succeed or fail together (Google's partial-failure guide).
                        "partial_failure": not atomic,
                        "response_content_type": "MUTABLE_RESOURCE",
                    }),
                }
            )
            failed, loose = _partial_failures(response)
            results = list(response.results if own else response.mutate_operation_responses)
            if loose:  # an error Google tied to no operation: a create not named as failed can't be called made
                lost, results = loose[:200], []
    except GoogleAdsException as exc:
        if _transient(exc):  # Google's own internal or transient error: the change may still have been made
            lost = google_ads_error_message(exc)[:200]
        else:
            failed = _refused_send(exc, items, atomic)
    except Exception as exc:  # transport: the change may or may not have reached Google
        lost = f"{type(exc).__name__}: {exc}"[:200]

    try:
        after = read_current(client, customer_id, items)
    except Exception:
        after = None
    made = _made(items, failed, results)
    real = {items[i].key: name for i, name in made.items() if items[i].temp_id}  # temporary name -> Google's
    probes = _read_back_probes(items, made, real)
    try:
        created_now = read_current(client, customer_id, list(probes.values())) if probes else {}
    except Exception:
        created_now = None
    settled = [_settle(item, i, failed, results, after, lost, currency, made, probes, created_now, real)
               for i, item in enumerate(items)]
    outcomes = {s["outcome"] for s in settled}
    status = (
        "UNKNOWN" if "unknown" in outcomes
        else "APPLIED" if outcomes == {"applied"}
        else "PARTIAL" if "applied" in outcomes
        else "NOT_APPLIED"
    )
    return {"status": status, "customer_id": customer_id, "results": settled,
            "state": read_state(client, customer_id, _state_keys(items))}
