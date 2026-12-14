"""Tool: manage_conversions — conversion actions, goals, value rules, the account's customer goal, and refund and
return corrections.

Everything but corrections goes through the engine (preview, checksum, read-back). The account's new-customer and
retention goal (``Goal``) is Google's GoalService, sent on its own; a campaign is pointed at it by
``manage_customer_goals``. Corrections (``ConversionAdjustmentUploadService``) have no dry run, so the preview lists
the orders and values in words and the confirm reads Google's per-row results back. Uploading offline sales is out:
ecommerce sales reach Google through the website tag (D75).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from google.ads.googleads.errors import GoogleAdsException
from google.ads.googleads.v26.enums.types.attribution_model import AttributionModelEnum
from google.ads.googleads.v26.enums.types.conversion_action_category import ConversionActionCategoryEnum
from google.ads.googleads.v26.enums.types.conversion_action_counting_type import ConversionActionCountingTypeEnum
from google.ads.googleads.v26.enums.types.conversion_origin import ConversionOriginEnum
from google.ads.googleads.v26.enums.types.value_rule_set_dimension import ValueRuleSetDimensionEnum
from google.ads.googleads.v26.enums.types.value_rule_device_type import ValueRuleDeviceTypeEnum
from google.ads.googleads.v26.enums.types.value_rule_geo_location_match_type import ValueRuleGeoLocationMatchTypeEnum
from google.ads.googleads.v26.enums.types.value_rule_operation import ValueRuleOperationEnum
from mcp.types import TextContent, Tool

from .. import settings
from . import _area, _engine
from ._engine import ItemChange
from ._errors import google_ads_error_message
from .manage_customer_goals import _account_goals

KINDS = ("CONVERSION_ACTION", "ACCOUNT_GOAL", "CUSTOM_GOAL", "VALUE_RULE", "CUSTOMER_GOAL", "ADJUSTMENT", "VALUE_RULE_SET")
#: Goal answer -> (the goal's type, its settings message on the Goal resource, what people call it).
GOALS = {"customer_acquisition": ("NEW_CUSTOMER_ACQUISITION", "new_customer_acquisition_goal_settings", "New customer acquisition goal"),
         "retention": ("CUSTOMER_RETENTION", "retention_goal_settings", "Customer retention goal")}
GOAL_VALUES = {"value_multiplier": "value multiplier", "additional_value": "extra value per conversion",
               "high_lifetime_value_multiplier": "high lifetime value multiplier",
               "additional_high_lifetime_value": "extra value per high lifetime value conversion"}
ADJUSTMENTS = {"RETRACT": "RETRACTION", "RESTATE": "RESTATEMENT"}

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {
    "ConversionAction": frozenset({
        "name", "status", "category", "counting_type", "attribution_model_settings.attribution_model",
        "click_through_lookback_window_days", "view_through_lookback_window_days", "primary_for_goal",
        "value_settings.default_value", "value_settings.default_currency_code", "value_settings.always_use_default_value"}),
    "CustomerConversionGoal": frozenset({"biddable"}),
    "CustomConversionGoal": frozenset({"name", "conversion_actions", "status"}),
    "ConversionValueRule": frozenset({
        "action.operation", "action.value", "status", "device_condition.device_types", "audience_condition.user_lists",
        "audience_condition.user_interests", "geo_location_condition.geo_target_constants",
        "geo_location_condition.geo_match_type", "geo_location_condition.excluded_geo_target_constants",
        "geo_location_condition.excluded_geo_match_type"}),
    "ConversionValueRuleSet": frozenset({"conversion_value_rules", "dimensions"}),
    "Goal": frozenset({f"{setting}.value_settings.{leaf}" for _, setting, _ in GOALS.values() for leaf in GOAL_VALUES}),
}

TOOL = Tool(
    name="manage_conversions",
    description=(
        "Conversion tracking in one call; items: [{kind, ...}], kind one of: CONVERSION_ACTION {operation ADD|UPDATE|REMOVE, "
        "conversion_action_id (UPDATE, REMOVE), name, category (PURCHASE, ADD_TO_CART, BEGIN_CHECKOUT, ...), counting "
        "(ONE_PER_CLICK|MANY_PER_CLICK; MANY for purchases), default_value (account currency), always_use_default_value, "
        "attribution (GOOGLE_ADS_LAST_CLICK, GOOGLE_SEARCH_ATTRIBUTION_DATA_DRIVEN, ...), click_lookback_days, "
        "view_lookback_days, primary (true: bids on it; false: observation only), status ENABLED|HIDDEN (UPDATE)}; an ADD "
        "makes a website tag conversion; ACCOUNT_GOAL {category, origin (WEBSITE...), biddable}: account-wide goals "
        "campaigns follow; CUSTOM_GOAL {operation, custom_goal_id, name, conversion_action_ids}: put it on a campaign with "
        "manage_campaigns custom_conversion_goal_id; VALUE_RULE {operation, value_rule_id, adjust ADD|MULTIPLY|SET, "
        "adjust_value, geo_target_ids, excluded_geo_target_ids, geo_match_type ANY|LOCATION_OF_PRESENCE, device_types, "
        "user_list_ids, user_interest_ids, status ENABLED|PAUSED}: needs a condition, created PAUSED, and only applies once it is in a VALUE_RULE_SET; VALUE_RULE_SET {operation, "
        "value_rule_set_id (UPDATE, REMOVE), rule_ids, dimensions (GEO_LOCATION|DEVICE|AUDIENCE|NO_CONDITION), campaign_ids "
        "(one set each; none: the whole account), categories (conversion action categories it applies to; fixed once made), "
        "add_rule_ids, remove_rule_ids (UPDATE)}; CUSTOMER_GOAL {goal "
        "customer_acquisition|retention, value_multiplier or additional_value, high_lifetime_value_multiplier or "
        "additional_high_lifetime_value}: the account's goal (sent alone; campaigns are pointed at it with "
        "manage_customer_goals); ADJUSTMENT {order_id, conversion_action_id, type RETRACT|RESTATE, new_value (RESTATE), "
        "adjusted_at with the account's time zone, like 2026-12-10 14:30:00-05:00}: correct a refunded or partly returned "
        "order (sent alone; no dry run, the preview lists the orders; the confirm says per order applied or refused). "
        "Uploading offline sales is not offered: sales reach Google through the website tag." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": list(KINDS)},
                        "operation": {"type": "string", "enum": ["ADD", "UPDATE", "REMOVE"]},
                        "conversion_action_id": {"type": "string"}, "custom_goal_id": {"type": "string"},
                        "value_rule_id": {"type": "string"}, "name": {"type": "string"}, "category": {"type": "string"},
                        "origin": {"type": "string"}, "counting": {"type": "string"}, "attribution": {"type": "string"},
                        "default_value": {"type": "number"}, "always_use_default_value": {"type": "boolean"},
                        "click_lookback_days": {"type": "integer"}, "view_lookback_days": {"type": "integer"},
                        "primary": {"type": "boolean"}, "biddable": {"type": "boolean"}, "status": {"type": "string"},
                        "conversion_action_ids": {"type": "array", "items": {"type": "string"}},
                        "adjust": {"type": "string"}, "adjust_value": {"type": "number"},
                        "geo_target_ids": {"type": "array", "items": {"type": "string"}},
                        "excluded_geo_target_ids": {"type": "array", "items": {"type": "string"}},
                        "geo_match_type": {"type": "string"}, "excluded_geo_match_type": {"type": "string"},
                        "device_types": {"type": "array", "items": {"type": "string"}},
                        "user_list_ids": {"type": "array", "items": {"type": "string"}},
                        "user_interest_ids": {"type": "array", "items": {"type": "string"}},
                        "goal": {"type": "string", "enum": list(GOALS)},
                        "value_rule_set_id": {"type": "string"},
                        "rule_ids": {"type": "array", "items": {"type": "string"}},
                        "add_rule_ids": {"type": "array", "items": {"type": "string"}},
                        "remove_rule_ids": {"type": "array", "items": {"type": "string"}},
                        "dimensions": {"type": "array", "items": {"type": "string"}},
                        "campaign_ids": {"type": "array", "items": {"type": "string"}},
                        "categories": {"type": "array", "items": {"type": "string"}},
                        "value_multiplier": {"type": "number"}, "additional_value": {"type": "number"},
                        "high_lifetime_value_multiplier": {"type": "number"},
                        "additional_high_lifetime_value": {"type": "number"},
                        "order_id": {"type": "string"}, "type": {"type": "string", "enum": list(ADJUSTMENTS)},
                        "new_value": {"type": "number"}, "adjusted_at": {"type": "string"},
                    },
                    "required": ["kind"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _enum(value: Any, enum: Any, what: str) -> str:
    """``value`` as one of the enum's names (not UNSPECIFIED or UNKNOWN)."""
    text = str(value or "").strip().upper()
    names = [n for n in next(m for m in vars(enum).values() if hasattr(m, "__members__")).__members__ if n not in _engine.UNSET_ENUMS]
    if text not in names:
        raise ValueError(f"{what} must be one of {', '.join(names)}.")
    return text


def _operation(item: dict[str, Any]) -> str:
    op = str(item.get("operation") or "").upper()
    if op not in ("ADD", "UPDATE", "REMOVE"):
        raise ValueError(f"{item.get('kind')}: operation must be ADD, UPDATE or REMOVE.")
    return op


def _number(value: Any, what: str, *, over_zero: bool = False) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number.") from None
    if out < 0 or (over_zero and out == 0) or out != out or out in (float("inf"),):
        raise ValueError(f"{what} must be {'more than' if over_zero else 'at least'} 0.")
    return out


def _rns(item: dict[str, Any], key: str, cid: str, segment: str, prefix: str = "customers/{cid}/") -> list[str]:
    ids = item.get(key)
    if not isinstance(ids, list) or not ids:
        raise ValueError(f"{key} must be a list of ids.")
    return [prefix.format(cid=cid) + f"{segment}/{_area.digits(i, key)}" for i in ids]


def _conversion_action(client: Any, cid: str, item: dict[str, Any], currency: str) -> tuple[ItemChange, _area.Parts | None]:
    op = _operation(item)
    if op == "REMOVE":
        rn = f"customers/{cid}/conversionActions/{_area.digits(item.get('conversion_action_id'), 'conversion_action_id')}"
        return _area.removal(client, cid, rn, "conversion action"), [(rn, "conversion action")]
    fields: dict[str, Any] = {}
    if item.get("name"):
        fields["name"] = str(item["name"]).strip()
    if item.get("category"):
        fields["category"] = _enum(item["category"], ConversionActionCategoryEnum, "category")
    if item.get("counting"):
        fields["counting_type"] = _enum(item["counting"], ConversionActionCountingTypeEnum, "counting")
    if item.get("attribution"):
        fields["attribution_model_settings.attribution_model"] = _enum(item["attribution"], AttributionModelEnum, "attribution")
    for ask, path in (("click_lookback_days", "click_through_lookback_window_days"), ("view_lookback_days", "view_through_lookback_window_days")):
        if item.get(ask) is not None:
            fields[path] = int(_number(item[ask], ask, over_zero=True))
    if item.get("primary") is not None:
        fields["primary_for_goal"] = settings.switch(item["primary"], "primary")
    if item.get("default_value") is not None:
        fields["value_settings.default_value"] = _number(item["default_value"], "default_value")
        if currency:
            fields["value_settings.default_currency_code"] = currency
    if item.get("always_use_default_value") is not None:
        fields["value_settings.always_use_default_value"] = settings.switch(item["always_use_default_value"], "always_use_default_value")
    labels = {"value_settings.default_currency_code": "", "type": "", "primary_for_goal": "primary for goal",
              "value_settings.default_value": f"default value ({currency})" if currency else "default value",
              "value_settings.always_use_default_value": "always use the default value"}
    if op == "ADD":
        if "name" not in fields or "category" not in fields:
            raise ValueError("A new conversion action needs a name and a category.")
        fields["type"] = "WEBPAGE"  # ecommerce sales reach Google through the website tag (D75)
        return ItemChange(resource="conversion_action", key=f"customers/{cid}/conversionActions/-1", operation="CREATE", fields=fields,
                          entity="Conversion action", name=fields["name"], labels=labels,
                          warnings=["Made as a website tag conversion; Google Ads gives the tag to install."]), None
    rn = f"customers/{cid}/conversionActions/{_area.digits(item.get('conversion_action_id'), 'conversion_action_id')}"
    if item.get("status"):
        fields["status"] = _area.status(item["status"], ("ENABLED", "HIDDEN"))
    if not fields:
        raise ValueError("Give what to change on the conversion action.")
    return (ItemChange(resource="conversion_action", key=rn, operation="UPDATE", fields=fields, entity="Conversion action", labels=labels),
            [(rn, "conversion action")])


def _account_goal(cid: str, item: dict[str, Any]) -> tuple[ItemChange, _area.Parts | None]:
    category = _enum(item.get("category"), ConversionActionCategoryEnum, "category")
    origin = _enum(item.get("origin"), ConversionOriginEnum, "origin")
    if not isinstance(item.get("biddable"), bool):
        raise ValueError("biddable must be true or false.")
    words = f"{_engine._enum_words(category)} from {_engine._enum_words(origin).lower()}"
    return ItemChange(resource="customer_conversion_goal", key=f"customers/{cid}/customerConversionGoals/{category}~{origin}",
                      operation="UPDATE", fields={"biddable": item["biddable"]}, entity="Account conversion goal", name=words,
                      warnings=["Account-wide: every campaign that uses the account's goals follows this."]), None


def _custom_goal(client: Any, cid: str, item: dict[str, Any], found: dict[str, str]) -> tuple[ItemChange, _area.Parts | None]:
    op = _operation(item)
    if op != "ADD":
        rn = f"customers/{cid}/customConversionGoals/{_area.digits(item.get('custom_goal_id'), 'custom_goal_id')}"
        if op == "REMOVE":
            return _area.removal(client, cid, rn, "custom conversion goal"), [(rn, "custom conversion goal")]
    fields: dict[str, Any] = {}
    if item.get("name"):
        fields["name"] = str(item["name"]).strip()
    shown: dict[str, str] = {}
    if item.get("conversion_action_ids") is not None:
        actions = _rns(item, "conversion_action_ids", cid, "conversionActions")
        fields["conversion_actions"] = actions
        shown = {rn: found.get(rn) or rn.rsplit("/", 1)[-1] for rn in actions}
    if op == "ADD":
        if "name" not in fields or "conversion_actions" not in fields:
            raise ValueError("A new custom goal needs a name and conversion_action_ids.")
        return ItemChange(resource="custom_conversion_goal", key=f"customers/{cid}/customConversionGoals/-1", operation="CREATE",
                          fields=fields, entity="Custom conversion goal", name=fields["name"], shown_as=shown,
                          labels={"conversion_actions": "conversion actions"}), None
    if item.get("status"):
        fields["status"] = _area.status(item["status"], ("ENABLED",))  # removing is operation REMOVE: permanent
    if not fields:
        raise ValueError("Give the custom goal's new name or conversion_action_ids.")
    return (ItemChange(resource="custom_conversion_goal", key=rn, operation="UPDATE", fields=fields, entity="Custom conversion goal",
                       shown_as=shown, labels={"conversion_actions": "conversion actions"}), [(rn, "custom conversion goal")])


def _value_rule(client: Any, cid: str, item: dict[str, Any], found: dict[str, str],
                currency: str = "") -> tuple[ItemChange, _area.Parts | None]:
    op = _operation(item)
    rn = f"customers/{cid}/conversionValueRules/{_area.digits(item.get('value_rule_id'), 'value_rule_id')}" if op != "ADD" else ""
    if op == "REMOVE":
        return _area.removal(client, cid, rn, "value rule"), [(rn, "value rule")]
    fields: dict[str, Any] = {}
    if item.get("adjust"):
        fields["action.operation"] = _enum(item["adjust"], ValueRuleOperationEnum, "adjust")
    if item.get("adjust_value") is not None:
        fields["action.value"] = _number(item["adjust_value"], "adjust_value", over_zero=True)
    shown: dict[str, str] = {}
    for ask, path, segment, prefix in (
        ("geo_target_ids", "geo_location_condition.geo_target_constants", "geoTargetConstants", ""),
        ("excluded_geo_target_ids", "geo_location_condition.excluded_geo_target_constants", "geoTargetConstants", ""),
        ("user_list_ids", "audience_condition.user_lists", "userLists", "customers/{cid}/"),
        ("user_interest_ids", "audience_condition.user_interests", "userInterests", "customers/{cid}/"),
    ):
        if item.get(ask) is not None:
            fields[path] = _rns(item, ask, cid, segment, prefix)
            shown |= {r: found.get(r) or r.rsplit("/", 1)[-1] for r in fields[path]}
    if item.get("device_types") is not None:
        kinds = item["device_types"]
        if not isinstance(kinds, list) or not kinds:
            raise ValueError("device_types must be a list.")
        fields["device_condition.device_types"] = [_enum(k, ValueRuleDeviceTypeEnum, "device_types") for k in kinds]
        shown |= {k: k.lower() for k in fields["device_condition.device_types"]}
    for ask, path, group in (("geo_match_type", "geo_location_condition.geo_match_type", "geo_target_constants"),
                             ("excluded_geo_match_type", "geo_location_condition.excluded_geo_match_type", "excluded_geo_target_constants")):
        if item.get(ask):
            fields[path] = _enum(item[ask], ValueRuleGeoLocationMatchTypeEnum, ask)
        elif op == "ADD" and f"geo_location_condition.{group}" in fields:
            fields[path] = "ANY"
    money = currency and fields.get("action.operation") in ("ADD", "SET")  # MULTIPLY's value is a factor
    labels = {"action.operation": "action", "action.value": f"value ({currency})" if money else "value", "geo_location_condition.geo_target_constants": "locations",
              "geo_location_condition.excluded_geo_target_constants": "excluded locations",
              "geo_location_condition.geo_match_type": "location match", "geo_location_condition.excluded_geo_match_type": "excluded location match",
              "device_condition.device_types": "devices", "audience_condition.user_lists": "audience lists",
              "audience_condition.user_interests": "audience interests"}
    shown |= {"ANY": "presence or interest", "LOCATION_OF_PRESENCE": "location of presence"}
    if op == "ADD":
        if "action.operation" not in fields or "action.value" not in fields:
            raise ValueError("A value rule needs adjust (ADD, MULTIPLY or SET) and adjust_value.")
        if not any(p.split(".")[0] in ("geo_location_condition", "device_condition", "audience_condition") for p in fields):
            raise ValueError("A value rule needs a condition: locations, device_types or user_list_ids.")
        fields["status"] = _area.status(item.get("status") or "PAUSED", ("ENABLED", "PAUSED"))
        word = {"ADD": "add", "MULTIPLY": "multiply by", "SET": "set to"}[fields["action.operation"]]
        return ItemChange(resource="conversion_value_rule", key=f"customers/{cid}/conversionValueRules/-1", operation="CREATE",
                          fields=fields, entity="Value rule", name=f"Value rule: {word} {fields['action.value']:g}", shown_as=shown,
                          labels=labels,
                          warnings=["A rule applies only once it is in a value rule set: add one with kind VALUE_RULE_SET."]), None
    if item.get("status"):
        fields["status"] = _area.status(item["status"], ("ENABLED", "PAUSED"))
    if not fields:
        raise ValueError("Give what to change on the value rule.")
    return (ItemChange(resource="conversion_value_rule", key=rn, operation="UPDATE", fields=fields, entity="Value rule",
                       shown_as=shown, labels=labels), [(rn, "value rule")])


def _rule_words(client: Any, cid: str, rule_ids: list[str]) -> dict[str, str]:
    """Rule resource name -> the rule in words ("value rule: multiply by 1.3")."""
    out = {}
    for rid in dict.fromkeys(rule_ids):
        rn = f"customers/{cid}/conversionValueRules/{rid}"
        now = _area.current(client, cid, "conversion_value_rule", rn, ["action.operation", "action.value"])
        word = {"ADD": "add", "MULTIPLY": "multiply by", "SET": "set to"}.get(str(now.get("action.operation")), "")
        out[rn] = f"value rule {rid}" + (f" ({word} {float(now.get('action.value') or 0):g})" if word else "")
    return out


def _ids(item: dict[str, Any], key: str) -> list[str]:
    return [_area.digits(i, key) for i in (item.get(key) or [])]


def _value_rule_set(client: Any, cid: str, item: dict[str, Any], found: dict[str, str]) -> list[tuple[ItemChange, _area.Parts | None]]:
    op = _operation(item)
    base = f"customers/{cid}/conversionValueRuleSets"
    if op == "REMOVE":
        rn = f"{base}/{_area.digits(item.get('value_rule_set_id'), 'value_rule_set_id')}"
        return [(_area.removal(client, cid, rn, "value rule set"), [(rn, "value rule set")])]
    labels = {"conversion_value_rules": "rules", "dimensions": "split by", "conversion_action_categories": "applies to"}
    dims = [_enum(d, ValueRuleSetDimensionEnum, "dimensions") for d in item.get("dimensions") or []]
    shown = {d: d.replace("_", " ").lower() for d in dims}
    if op == "ADD":
        rule_ids = _ids(item, "rule_ids")
        if not rule_ids or not dims:
            raise ValueError("A new value rule set needs rule_ids and dimensions (GEO_LOCATION, DEVICE, AUDIENCE or NO_CONDITION).")
        fields: dict[str, Any] = {"conversion_value_rules": [f"customers/{cid}/conversionValueRules/{r}" for r in rule_ids],
                                  "dimensions": dims}
        if item.get("categories"):
            cats = [_enum(c, ConversionActionCategoryEnum, "categories") for c in item["categories"]]
            fields["conversion_action_categories"] = cats
            shown |= {c: _engine._enum_words(c) for c in cats}
        words = _rule_words(client, cid, rule_ids)
        shown |= {rn: w for rn, w in words.items()}
        out = []
        for campaign in _ids(item, "campaign_ids") or [""]:
            where = {"attachment_type": "CAMPAIGN", "campaign": f"customers/{cid}/campaigns/{campaign}"} if campaign else {"attachment_type": "CUSTOMER"}
            rn = f"customers/{cid}/campaigns/{campaign}"
            name = f"Value rule set for {_area.called(found, rn, 'campaign')}" if campaign else "Value rule set for the whole account"
            out.append((ItemChange(resource="conversion_value_rule_set", key=f"{base}/-1", operation="CREATE", fields={**fields, **where},
                                   entity="Value rule set", name=name, shown_as=shown, labels={**labels, "attachment_type": "", "campaign": ""}), None))
        return out
    rn = f"{base}/{_area.digits(item.get('value_rule_set_id'), 'value_rule_set_id')}"
    if item.get("categories") or item.get("campaign_ids"):
        raise ValueError("What a value rule set applies to (categories, campaigns) can't be changed once it is made; make a new set.")
    fields = {}
    add, drop = _ids(item, "add_rule_ids"), _ids(item, "remove_rule_ids")
    if add or drop:
        now = _area.current(client, cid, "conversion_value_rule_set", rn, ["conversion_value_rules"]).get("conversion_value_rules") or []
        removed = {f"customers/{cid}/conversionValueRules/{r}" for r in drop}
        rules = [r for r in now if r not in removed]
        rules += [r for r in (f"customers/{cid}/conversionValueRules/{a}" for a in add) if r not in rules]
        if not rules:
            raise ValueError("A value rule set keeps at least one rule; remove the set instead.")
        fields["conversion_value_rules"] = rules
        shown |= _rule_words(client, cid, [r.rsplit("/", 1)[-1] for r in [*now, *rules]])
    if dims:
        fields["dimensions"] = dims
    if not fields:
        raise ValueError("Give add_rule_ids, remove_rule_ids or dimensions to change.")
    return [(ItemChange(resource="conversion_value_rule_set", key=rn, operation="UPDATE", fields=fields, entity="Value rule set",
                        shown_as=shown, labels=labels), [(rn, "value rule set")])]


def _customer_goal(client: Any, cid: str, item: dict[str, Any], goals: dict[str, str]) -> ItemChange:
    if item.get("goal") not in GOALS:
        raise ValueError("goal is customer_acquisition or retention.")
    goal_type, setting, title = GOALS[item["goal"]]
    fields: dict[str, Any] = {}
    for leaf in GOAL_VALUES:
        if item.get(leaf) is not None:
            fields[f"{setting}.value_settings.{leaf}"] = _number(item[leaf], leaf, over_zero=True)
    for pair in (("value_multiplier", "additional_value"), ("high_lifetime_value_multiplier", "additional_high_lifetime_value")):
        if all(f"{setting}.value_settings.{leaf}" in fields for leaf in pair):
            raise ValueError(f"Give {pair[0]} or {pair[1]}, not both.")
    if not fields:
        raise ValueError("Give the goal's value_multiplier or additional_value.")
    labels = {f"{setting}.value_settings.{leaf}": words for leaf, words in GOAL_VALUES.items()}
    exists = goal_type in goals
    return ItemChange(resource="goal", key=goals[goal_type] if exists else f"customers/{cid}/goals/-1",
                      operation="UPDATE" if exists else "CREATE", fields=fields, entity=title, name=title, labels=labels,
                      warnings=["Campaigns use this goal once they are pointed at it (manage_customer_goals)."])


def _all_resource_names(cid: str, items: list[dict[str, Any]]) -> list[str]:
    """Every item a card names (conversion actions, places, lists), read once for their names."""
    out: list[str] = []
    for item in items:
        for key, segment, prefix in (("campaign_ids", "campaigns", f"customers/{cid}/"), ("conversion_action_ids", "conversionActions", f"customers/{cid}/"), ("geo_target_ids", "geoTargetConstants", ""),
                                     ("excluded_geo_target_ids", "geoTargetConstants", ""), ("user_list_ids", "userLists", f"customers/{cid}/")):
            if isinstance(item.get(key), list):
                out += [f"{prefix}{segment}/{i}" for i in item[key] if str(i).isdigit()]
        if str(item.get("conversion_action_id") or "").isdigit():
            out.append(f"customers/{cid}/conversionActions/{item['conversion_action_id']}")
    return out


def _adjustment_time(value: Any) -> str:
    try:
        moment = datetime.fromisoformat(str(value or "").strip())
    except ValueError:
        raise ValueError("adjusted_at must look like 2026-12-10 14:30:00-05:00 (date, time and the account's time zone).") from None
    if moment.utcoffset() is None:
        raise ValueError("adjusted_at needs the account's time zone, like 2026-12-10 14:30:00-05:00.")
    return moment.isoformat(sep=" ", timespec="seconds")


def _adjustment_rows(cid: str, items: list[dict[str, Any]], currency: str) -> list[dict[str, Any]]:
    rows = []
    for item in items:
        order = str(item.get("order_id") or "").strip()
        if not order:
            raise ValueError("order_id is required on each adjustment.")
        kind = str(item.get("type") or "").upper()
        if kind not in ADJUSTMENTS:
            raise ValueError("type is RETRACT or RESTATE.")
        row: dict[str, Any] = {
            "conversion_action": f"customers/{cid}/conversionActions/{_area.digits(item.get('conversion_action_id'), 'conversion_action_id')}",
            "adjustment_type": ADJUSTMENTS[kind], "order_id": order, "adjustment_date_time": _adjustment_time(item.get("adjusted_at"))}
        if kind == "RETRACT" and item.get("new_value") is not None:
            raise ValueError("RETRACT takes no new_value; it removes the order's conversion. Use RESTATE to change the value.")
        if kind == "RESTATE":
            if item.get("new_value") is None:
                raise ValueError("RESTATE needs new_value, the order's value after the return.")
            # Without the account's currency, Google uses the conversion action's own.
            row["restatement_value"] = {"adjusted_value": _number(item["new_value"], "new_value", over_zero=True),
                                        **({"currency_code": currency} if currency else {})}
        rows.append(row)
    return rows


def _adjustments(client: Any, arguments: dict[str, Any], cid: str, items: list[dict[str, Any]]) -> list[TextContent]:
    currency = str(arguments.get("_account_currency") or "")
    rows = _adjustment_rows(cid, items, currency)
    found = _area.names(client, cid, [r["conversion_action"] for r in rows])
    lines = []
    for row in rows:
        action = _area.called(found, row["conversion_action"], "conversion action")
        what = (f"Retract order {row['order_id']} on {action}: its conversion is removed" if row["adjustment_type"] == "RETRACTION"
                else f"Restate order {row['order_id']} on {action} to {row['restatement_value']['adjusted_value']:,.2f} {currency}".rstrip())
        lines.append({"operation": "UPDATE", "entity_readable": "Conversion adjustment", "primary_key_readable": row["order_id"],
                      "field_readable": "order", "value_readable": what, "original_value_readable": "",
                      "item_key": f"{row['conversion_action']}/orders/{row['order_id']}",
                      "warnings": ["Google matches the order by the order ID sent with the original conversion; an order it doesn't know is refused."]})
    expected = hashlib.sha256(json.dumps([cid, rows], sort_keys=True).encode()).hexdigest()[:16]
    if arguments.get("validate_only", True) is not False:
        return [TextContent(type="text", text=json.dumps({
            "status": "PROPOSED", "validate_only": True, "customer_id": cid, "checksum": expected, "change_items": lines,
            "message": "Nothing has been sent (Google has no dry run for corrections). Show change_items to the user and wait for "
                       "approval, then call again with validate_only=false, the same parameters and this checksum."}))]
    if not arguments.get("checksum"):
        raise ValueError("A checksum from a validate_only=true call is required to apply.")
    if str(arguments["checksum"]).strip().lower() != expected:
        return [TextContent(type="text", text=json.dumps(_engine.stale(cid)))]
    failed: dict[int, str] = {}
    reason, results = "", []
    try:
        response = client.get_service("ConversionAdjustmentUploadService").upload_conversion_adjustments(
            request={"customer_id": cid, "conversion_adjustments": rows, "partial_failure": True})
        failed, loose = _engine._partial_failures(response)
        results = list(response.results)
        reason = loose[:200]
    except GoogleAdsException as exc:
        if _engine._transient(exc):
            reason = google_ads_error_message(exc)[:200]
        else:
            failed = dict.fromkeys(range(len(rows)), google_ads_error_message(exc)[:300])
    except Exception as exc:  # transport: the upload may or may not have reached Google
        reason = f"{type(exc).__name__}: {exc}"[:200]
    settled = []
    for i, (row, line) in enumerate(zip(rows, lines, strict=True)):
        base = {"item_key": line["item_key"], "name": row["order_id"], "operation": "ADJUST"}
        if i in failed:
            settled.append({**base, "outcome": "not_applied", "reason": failed[i]})
        elif i < len(results) and results[i].order_id and not reason:
            settled.append({**base, "outcome": "applied"})
        elif i < len(results) and not results[i].order_id and not reason:
            settled.append({**base, "outcome": "not_applied", "reason": "Google returned no result for this order."})
        else:
            settled.append({**base, "outcome": "unknown", "reason": f"No answer from Google ({reason}); check before sending again."})
    outcomes = {s["outcome"] for s in settled}
    status = ("UNKNOWN" if "unknown" in outcomes else "APPLIED" if outcomes == {"applied"}
              else "PARTIAL" if "applied" in outcomes else "NOT_APPLIED")
    return [TextContent(type="text", text=json.dumps({"status": status, "customer_id": cid, "results": settled}))]


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    items = _area.items_of(arguments)
    kinds = [str(item.get("kind") or "").upper() for item in items]
    if not set(kinds) <= set(KINDS):
        raise ValueError(f"Each item's kind is one of {', '.join(KINDS)}.")
    for alone in ("ADJUSTMENT", "CUSTOMER_GOAL"):
        if alone in kinds and set(kinds) != {alone}:
            raise ValueError(f"{alone} items are sent on their own, not together with other kinds.")
    if "ADJUSTMENT" in kinds:
        return _adjustments(client, arguments, cid, items)
    currency = str(arguments.get("_account_currency") or "")
    found = _area.names(client, cid, _all_resource_names(cid, items))
    goals = _account_goals(client, cid) if "CUSTOMER_GOAL" in kinds else {}
    changes: list[ItemChange] = []
    pending: list[tuple[ItemChange, _area.Parts]] = []
    for kind, item in zip(kinds, items, strict=True):
        parts = None
        if kind == "CONVERSION_ACTION":
            change, parts = _conversion_action(client, cid, item, currency)
        elif kind == "ACCOUNT_GOAL":
            change, parts = _account_goal(cid, item)
        elif kind == "CUSTOM_GOAL":
            change, parts = _custom_goal(client, cid, item, found)
        elif kind == "VALUE_RULE":
            change, parts = _value_rule(client, cid, item, found, currency)
        elif kind == "VALUE_RULE_SET":
            for change, parts in _value_rule_set(client, cid, item, found):
                changes.append(change)
                if parts:
                    pending.append((change, parts))
            continue
        else:
            change = _customer_goal(client, cid, item, goals)
        changes.append(change)
        if parts:
            pending.append((change, parts))
    # Each create gets its own temporary key: the approval card groups lines by key, so a shared ".../-1" showed only
    # the first of several new items (two actions, or one value rule set per campaign).
    for n, change in enumerate((c for c in changes if c.key.endswith("/-1")), 1):
        change.key = f"{change.key[:-1]}{n}"
    _area.name_all(client, cid, pending)
    return _area.respond(client, arguments, cid, changes)
