"""manage_conversions: conversion actions, account and custom goals, value rules, the account's customer goal, and
refund and return corrections.

Run with: ``uv run python -m unittest tests.test_manage_conversions``
"""

from __future__ import annotations

import json
import re
import unittest
from types import SimpleNamespace

from google_ads_mcp.tools import manage_campaigns, manage_conversions
from tests.test_engine import CID, _row

SEGMENT = {"conversion_value_rule_set": "conversionValueRuleSets", "conversion_action": "conversionActions", "custom_conversion_goal": "customConversionGoals",
           "conversion_value_rule": "conversionValueRules"}
ACTION = f"customers/{CID}/conversionActions/31"
ACTION2 = f"customers/{CID}/conversionActions/32"
CAMP = f"customers/{CID}/campaigns/11"


def _flat(body, prefix=""):
    out = {}
    for key, value in body.items():
        if isinstance(value, dict):
            out |= _flat(value, f"{prefix}{key}.")
        else:
            out[f"{prefix}{key}"] = value
    return out


class Fake:
    """GoogleAdsService (search, mutate), GoalService and ConversionAdjustmentUploadService."""

    def __init__(self, state=None, goals=(), failed=()):
        self.state = {ACTION: ("conversion_action", {"name": "Purchase", "category": "PURCHASE", "primary_for_goal": False,
                                                      "status": "ENABLED"}),
                      ACTION2: ("conversion_action", {"name": "Add to cart"}),
                      **(state or {})}
        self.goals, self.failed = goals, failed
        self.requests, self.uploads, self.goal_requests = [], [], []

    def get_service(self, name):
        return self

    def search(self, customer_id, query):
        if "goal.goal_type IN" in query:
            return [SimpleNamespace(goal=SimpleNamespace(resource_name=rn, goal_type=SimpleNamespace(name=kind)))
                    for kind, rn in self.goals]
        names = re.findall(r"'([^']+)'", query)
        return [_row(res, rn, values) for rn, (res, values) in self.state.items() if rn in names]

    def _apply(self, kind, op, count):
        resource = kind.removesuffix("_operation")
        if "create" in op:
            rn = f"customers/{CID}/{SEGMENT[resource]}/{900 + count}"
            self.state[rn] = (resource, _flat(op["create"]))
        elif "update" in op:
            rn = op["update"]["resource_name"]
            self.state[rn][1].update({p: v for p, v in _flat(op["update"]).items() if p != "resource_name"})
        else:
            rn = op["remove"]
            self.state[rn][1]["status"] = "REMOVED"
        return SimpleNamespace(resource_name=rn)

    def mutate(self, request):
        self.requests.append(request)
        if request.get("validate_only"):
            return SimpleNamespace(mutate_operation_responses=[], partial_failure_error=None)
        out = []
        for i, op in enumerate(request["mutate_operations"]):
            (kind, body), = op.items()
            out.append(self._apply(kind, body, i))
        return SimpleNamespace(mutate_operation_responses=out, partial_failure_error=None)

    def mutate_goals(self, request):
        self.goal_requests.append(request)
        if request.get("validate_only"):
            return SimpleNamespace(results=[], partial_failure_error=None)
        op, = request["operations"]
        if "create" in op:
            rn = f"customers/{CID}/goals/77"
            self.state[rn] = ("goal", _flat(op["create"]))
        else:
            rn = op["update"]["resource_name"]
            self.state[rn][1].update({p: v for p, v in _flat(op["update"]).items() if p != "resource_name"})
        return SimpleNamespace(results=[SimpleNamespace(resource_name=rn)], partial_failure_error=None)

    def upload_conversion_adjustments(self, request):
        self.uploads.append(request)
        results = [SimpleNamespace(order_id="" if i in self.failed else a["order_id"], conversion_action=a["conversion_action"])
                   for i, a in enumerate(request["conversion_adjustments"])]
        if not self.failed:
            return SimpleNamespace(results=results, partial_failure_error=None)
        from google.ads.googleads.v26.errors.types.errors import ErrorLocation, GoogleAdsError, GoogleAdsFailure
        from google.protobuf.any_pb2 import Any as AnyPb

        failure = GoogleAdsFailure(errors=[GoogleAdsError(
            message="The order was not found.",
            location=ErrorLocation(field_path_elements=[ErrorLocation.FieldPathElement(field_name="conversion_adjustments", index=i)]))
            for i in self.failed])
        detail = AnyPb(type_url="type.googleapis.com/google.ads.googleads.v26.errors.GoogleAdsFailure",
                       value=GoogleAdsFailure.serialize(failure))
        return SimpleNamespace(results=results, partial_failure_error=SimpleNamespace(code=3, details=[detail]))


def _call(fake, **args):
    return json.loads(manage_conversions.call(fake, {"customer_id": CID, "_account_currency": "USD", **args})[0].text)


def _apply(fake, **args):
    preview = _call(fake, **args)
    assert preview["status"] == "PROPOSED", preview
    return preview, _call(fake, **args, validate_only=False, checksum=preview["checksum"])


def _lines(out):
    return [(c["field_readable"], c["original_value_readable"], c["value_readable"]) for c in out["change_items"]]


class ConversionActionTests(unittest.TestCase):
    def test_create_purchase_action(self):
        fake = Fake()
        preview, applied = _apply(fake, items=[{
            "kind": "CONVERSION_ACTION", "operation": "ADD", "name": "Website sale", "category": "PURCHASE",
            "counting": "MANY_PER_CLICK", "default_value": 25, "always_use_default_value": False,
            "attribution": "GOOGLE_SEARCH_ATTRIBUTION_DATA_DRIVEN", "click_lookback_days": 30, "view_lookback_days": 1}])
        body = fake.requests[0]["mutate_operations"][0]["conversion_action_operation"]["create"]
        self.assertEqual(body["name"], "Website sale")
        self.assertEqual(body["type"], "WEBPAGE")
        self.assertEqual(body["value_settings"], {"default_value": 25.0, "default_currency_code": "USD", "always_use_default_value": False})
        self.assertEqual(body["attribution_model_settings"], {"attribution_model": "GOOGLE_SEARCH_ATTRIBUTION_DATA_DRIVEN"})
        self.assertEqual(body["click_through_lookback_window_days"], 30)
        self.assertEqual(preview["change_items"][0]["primary_key_readable"], "Website sale")
        self.assertEqual(applied["status"], "APPLIED")
        self.assertEqual(applied["results"][0]["id"], "900")

    def test_make_primary(self):
        fake = Fake()
        preview, applied = _apply(fake, items=[{"kind": "CONVERSION_ACTION", "operation": "UPDATE", "conversion_action_id": "31",
                                                "primary": True}])
        self.assertEqual(_lines(preview), [("primary for goal", "off", "on")])
        self.assertEqual(fake.requests[-1]["mutate_operations"][0]["conversion_action_operation"]["update_mask"], {"paths": ["primary_for_goal"]})
        self.assertEqual(applied["status"], "APPLIED")

    def test_remove_says_it_is_permanent(self):
        out = _call(Fake(), items=[{"kind": "CONVERSION_ACTION", "operation": "REMOVE", "conversion_action_id": "31"}])
        self.assertTrue(out["change_items"][0]["permanent"])
        self.assertEqual(out["change_items"][0]["primary_key_readable"], 'conversion action "Purchase"')

    def test_two_creates_get_two_keys(self):
        out = _call(Fake(), items=[{"kind": "CONVERSION_ACTION", "operation": "ADD", "name": "Purchase B", "category": "PURCHASE"},
                                   {"kind": "CONVERSION_ACTION", "operation": "ADD", "name": "Lead", "category": "SUBMIT_LEAD_FORM"}])
        keys = {c["primary_key_readable"]: c["item_key"] for c in out["change_items"]}
        self.assertEqual(keys, {"Purchase B": f"customers/{CID}/conversionActions/-1",
                                "Lead": f"customers/{CID}/conversionActions/-2"})

    def test_money_lines_name_the_currency(self):
        out = _call(Fake(), items=[{"kind": "CONVERSION_ACTION", "operation": "UPDATE", "conversion_action_id": "31",
                                    "default_value": 25}])
        self.assertIn(("default value (USD)", "not set", "25.0"), _lines(out))

    def test_a_create_needs_a_name_and_category(self):
        with self.assertRaisesRegex(ValueError, "name and a category"):
            _call(Fake(), items=[{"kind": "CONVERSION_ACTION", "operation": "ADD", "name": "x"}])


class GoalTests(unittest.TestCase):
    def test_account_goal_biddable(self):
        key = f"customers/{CID}/customerConversionGoals/PURCHASE~WEBSITE"
        fake = Fake({key: ("customer_conversion_goal", {"biddable": True})})
        preview, applied = _apply(fake, items=[{"kind": "ACCOUNT_GOAL", "category": "PURCHASE", "origin": "WEBSITE", "biddable": False}])
        self.assertEqual(_lines(preview), [("biddable", "on", "off")])
        self.assertEqual(applied["status"], "APPLIED")

    def test_custom_goal_on_campaign(self):
        fake = Fake({f"customers/{CID}/conversionGoalCampaignConfigs/11": (
            "conversion_goal_campaign_config", {"goal_config_level": "CUSTOMER", "custom_conversion_goal": ""}),
            CAMP: ("campaign", {"name": "Spring"})})
        preview, applied = _apply(fake, items=[{"kind": "CUSTOM_GOAL", "operation": "ADD", "name": "Sales and carts",
                                                "conversion_action_ids": ["31", "32"]}])
        self.assertEqual(preview["change_items"][1]["value_readable"], "Purchase, Add to cart")
        goal_id = applied["results"][0]["id"]
        out = json.loads(manage_campaigns.call(fake, {"customer_id": CID, "_account_currency": "USD", "items": [
            {"campaign_id": "11", "custom_conversion_goal_id": goal_id}]})[0].text)
        self.assertIn(("Custom conversion goal", "not set", 'custom goal "Sales and carts"'), _lines(out))

    def test_custom_goal_update_and_remove(self):
        goal = f"customers/{CID}/customConversionGoals/55"
        fake = Fake({goal: ("custom_conversion_goal", {"name": "Old", "conversion_actions": [ACTION], "status": "ENABLED"})})
        out = _call(fake, items=[{"kind": "CUSTOM_GOAL", "operation": "UPDATE", "custom_goal_id": "55", "conversion_action_ids": ["31", "32"]}])
        self.assertEqual(_lines(out), [("conversion actions", "Purchase", "Purchase, Add to cart")])
        out = _call(fake, items=[{"kind": "CUSTOM_GOAL", "operation": "REMOVE", "custom_goal_id": "55"}])
        self.assertTrue(out["change_items"][0]["permanent"])
        with self.assertRaisesRegex(ValueError, "status must be ENABLED"):  # removing is REMOVE, with its permanent warning
            _call(fake, items=[{"kind": "CUSTOM_GOAL", "operation": "UPDATE", "custom_goal_id": "55", "status": "REMOVED"}])

    def test_customer_goal_is_created_then_changed(self):
        fake = Fake()
        preview, applied = _apply(fake, items=[{"kind": "CUSTOMER_GOAL", "goal": "customer_acquisition", "value_multiplier": 1.5}])
        self.assertEqual(fake.goal_requests[0]["operations"], [{"create": {
            "new_customer_acquisition_goal_settings": {"value_settings": {"value_multiplier": 1.5}}}}])
        self.assertEqual(applied["status"], "APPLIED")
        fake = Fake(goals=(("NEW_CUSTOMER_ACQUISITION", f"customers/{CID}/goals/41"),),
                    state={f"customers/{CID}/goals/41": ("goal", {
                        "new_customer_acquisition_goal_settings.value_settings.value_multiplier": 1.2})})
        preview = _call(fake, items=[{"kind": "CUSTOMER_GOAL", "goal": "customer_acquisition", "value_multiplier": 1.5}])
        self.assertEqual(_lines(preview), [("value multiplier", "1.2", "1.5")])
        self.assertEqual(fake.goal_requests[0]["operations"][0]["update_mask"],
                         {"paths": ["new_customer_acquisition_goal_settings.value_settings.value_multiplier"]})

    def test_customer_goal_is_sent_alone(self):
        with self.assertRaisesRegex(ValueError, "on their own"):
            _call(Fake(), items=[{"kind": "CUSTOMER_GOAL", "goal": "retention", "value_multiplier": 2},
                                 {"kind": "CONVERSION_ACTION", "operation": "REMOVE", "conversion_action_id": "31"}])


class ValueRuleTests(unittest.TestCase):
    def test_value_rule(self):
        fake = Fake({"geoTargetConstants/2840": ("geo_target_constant", {"name": "United States"})})
        preview, applied = _apply(fake, items=[{
            "kind": "VALUE_RULE", "operation": "ADD", "adjust": "MULTIPLY", "adjust_value": 1.3,
            "geo_target_ids": ["2840"], "device_types": ["MOBILE"]}])
        body = fake.requests[0]["mutate_operations"][0]["conversion_value_rule_operation"]["create"]
        self.assertEqual(body["action"], {"operation": "MULTIPLY", "value": 1.3})
        self.assertEqual(body["geo_location_condition"]["geo_target_constants"], ["geoTargetConstants/2840"])
        self.assertEqual(body["status"], "PAUSED")
        self.assertIn(("action", "", "Multiply"), _lines(preview))
        self.assertIn(("value", "", "1.3"), _lines(preview))  # a factor, no currency
        self.assertEqual(applied["status"], "APPLIED")

    def test_an_added_amount_names_the_currency(self):
        out = _call(Fake(), items=[{"kind": "VALUE_RULE", "operation": "ADD", "adjust": "ADD", "adjust_value": 5,
                                    "device_types": ["MOBILE"]}])
        self.assertIn(("value (USD)", "", "5.0"), _lines(out))

    def test_a_rule_needs_a_condition(self):
        with self.assertRaisesRegex(ValueError, "condition"):
            _call(Fake(), items=[{"kind": "VALUE_RULE", "operation": "ADD", "adjust": "ADD", "adjust_value": 5}])


RULE = f"customers/{CID}/conversionValueRules/61"
RULE2 = f"customers/{CID}/conversionValueRules/62"
SET = f"customers/{CID}/conversionValueRuleSets/71"
RULES = {RULE: ("conversion_value_rule", {"action.operation": "MULTIPLY", "action.value": 1.3}),
         RULE2: ("conversion_value_rule", {"action.operation": "ADD", "action.value": 5.0})}


class ValueRuleSetTests(unittest.TestCase):
    def test_value_rule_set_create_with_rules(self):
        fake = Fake({**RULES, CAMP: ("campaign", {"name": "Spring"})})
        preview, applied = _apply(fake, items=[{"kind": "VALUE_RULE_SET", "operation": "ADD", "rule_ids": ["61"],
                                                "dimensions": ["DEVICE"], "campaign_ids": ["11"], "categories": ["PURCHASE"]}])
        body = fake.requests[0]["mutate_operations"][0]["conversion_value_rule_set_operation"]["create"]
        self.assertEqual(body, {"conversion_value_rules": [RULE], "dimensions": ["DEVICE"], "conversion_action_categories": ["PURCHASE"],
                                "attachment_type": "CAMPAIGN", "campaign": CAMP})
        self.assertEqual(preview["change_items"][0]["primary_key_readable"], 'Value rule set for campaign "Spring"')
        self.assertIn(("rules", "", "value rule 61 (multiply by 1.3)"), _lines(preview))
        self.assertEqual(applied["status"], "APPLIED")

    def test_one_set_per_campaign_shows_as_two(self):
        fake = Fake({**RULES, CAMP: ("campaign", {"name": "Spring"}), f"customers/{CID}/campaigns/12": ("campaign", {"name": "Fall"})})
        out = _call(fake, items=[{"kind": "VALUE_RULE_SET", "operation": "ADD", "rule_ids": ["61"], "dimensions": ["DEVICE"],
                                  "campaign_ids": ["11", "12"]}])
        keys = {c["primary_key_readable"]: c["item_key"] for c in out["change_items"]}
        self.assertEqual(keys, {'Value rule set for campaign "Spring"': f"customers/{CID}/conversionValueRuleSets/-1",
                                'Value rule set for campaign "Fall"': f"customers/{CID}/conversionValueRuleSets/-2"})

    def test_value_rule_set_add_rule(self):
        fake = Fake({**RULES, SET: ("conversion_value_rule_set", {"conversion_value_rules": [RULE], "dimensions": ["DEVICE"]})})
        preview, applied = _apply(fake, items=[{"kind": "VALUE_RULE_SET", "operation": "UPDATE", "value_rule_set_id": "71",
                                                "add_rule_ids": ["62"]}])
        self.assertEqual(_lines(preview), [("rules", "value rule 61 (multiply by 1.3)",
                                            "value rule 61 (multiply by 1.3), value rule 62 (add 5)")])
        self.assertEqual(applied["status"], "APPLIED")
        with self.assertRaisesRegex(ValueError, "can't be changed"):
            _call(fake, items=[{"kind": "VALUE_RULE_SET", "operation": "UPDATE", "value_rule_set_id": "71", "categories": ["PURCHASE"]}])

    def test_value_rule_set_remove(self):
        out = _call(Fake({SET: ("conversion_value_rule_set", {"status": "ENABLED"})}),
                    items=[{"kind": "VALUE_RULE_SET", "operation": "REMOVE", "value_rule_set_id": "71"}])
        self.assertTrue(out["change_items"][0]["permanent"])


class AdjustmentTests(unittest.TestCase):
    ITEMS = [{"kind": "ADJUSTMENT", "order_id": "A-1001", "conversion_action_id": "31", "type": "RETRACT",
              "adjusted_at": "2026-12-10 14:30:00-05:00"},
             {"kind": "ADJUSTMENT", "order_id": "A-1002", "conversion_action_id": "31", "type": "RESTATE", "new_value": 40,
              "adjusted_at": "2026-12-10T14:30:00-05:00"}]

    def test_retract_refunded_order(self):
        fake = Fake()
        preview = _call(fake, items=self.ITEMS[:1])
        self.assertEqual(fake.uploads, [])  # no dry run: the preview only lists the orders
        line = preview["change_items"][0]
        self.assertEqual(line["value_readable"], 'Retract order A-1001 on conversion action "Purchase": its conversion is removed')
        applied = _call(fake, items=self.ITEMS[:1], validate_only=False, checksum=preview["checksum"])
        request = fake.uploads[0]
        self.assertTrue(request["partial_failure"])
        self.assertEqual(request["conversion_adjustments"], [{
            "conversion_action": ACTION, "adjustment_type": "RETRACTION", "order_id": "A-1001",
            "adjustment_date_time": "2026-12-10 14:30:00-05:00"}])
        self.assertEqual((applied["status"], applied["results"][0]["outcome"]), ("APPLIED", "applied"))

    def test_restate_partial_return(self):
        fake = Fake(failed=(1,))
        two = [self.ITEMS[1], {**self.ITEMS[1], "order_id": "A-1003"}]
        preview = _call(fake, items=two)
        self.assertIn("to 40.00 USD", preview["change_items"][0]["value_readable"])
        applied = _call(fake, items=two, validate_only=False, checksum=preview["checksum"])
        sent = fake.uploads[0]["conversion_adjustments"][0]
        self.assertEqual(sent["adjustment_type"], "RESTATEMENT")
        self.assertEqual(sent["restatement_value"], {"adjusted_value": 40.0, "currency_code": "USD"})
        self.assertEqual([r["outcome"] for r in applied["results"]], ["applied", "not_applied"])
        self.assertEqual(applied["results"][1]["reason"], "The order was not found.")
        self.assertEqual(applied["status"], "PARTIAL")

    def test_an_error_tied_to_no_row_is_never_applied(self):
        from google.ads.googleads.v26.errors.types.errors import GoogleAdsError, GoogleAdsFailure
        from google.protobuf.any_pb2 import Any as AnyPb

        fake = Fake()
        failure = GoogleAdsFailure(errors=[GoogleAdsError(message="Something broke.")])
        detail = AnyPb(type_url="type.googleapis.com/google.ads.googleads.v26.errors.GoogleAdsFailure",
                       value=GoogleAdsFailure.serialize(failure))
        original = fake.upload_conversion_adjustments
        fake.upload_conversion_adjustments = lambda request: SimpleNamespace(
            **{**vars(original(request)), "partial_failure_error": SimpleNamespace(code=3, details=[detail])})
        preview = _call(fake, items=self.ITEMS[:1])
        out = _call(fake, items=self.ITEMS[:1], validate_only=False, checksum=preview["checksum"])
        self.assertEqual((out["status"], out["results"][0]["outcome"]), ("UNKNOWN", "unknown"))
        self.assertIn("Something broke.", out["results"][0]["reason"])

    def test_an_empty_result_row_is_not_applied(self):
        fake = Fake(failed=())
        original = fake.upload_conversion_adjustments
        fake.upload_conversion_adjustments = lambda request: SimpleNamespace(
            results=[SimpleNamespace(order_id="", conversion_action="")], partial_failure_error=None) if original(request) else None
        preview = _call(fake, items=self.ITEMS[:1])
        out = _call(fake, items=self.ITEMS[:1], validate_only=False, checksum=preview["checksum"])
        self.assertEqual(out["results"][0]["outcome"], "not_applied")

    def test_restate_without_the_account_currency_uses_the_actions(self):
        fake = Fake()
        preview = json.loads(manage_conversions.call(fake, {"customer_id": CID, "items": self.ITEMS[1:]})[0].text)
        self.assertTrue(preview["change_items"][0]["value_readable"].endswith("to 40.00"))
        json.loads(manage_conversions.call(fake, {"customer_id": CID, "items": self.ITEMS[1:], "validate_only": False,
                                                  "checksum": preview["checksum"]})[0].text)
        self.assertEqual(fake.uploads[0]["conversion_adjustments"][0]["restatement_value"], {"adjusted_value": 40.0})

    def test_a_changed_list_is_stale(self):
        fake = Fake()
        preview = _call(fake, items=self.ITEMS[:1])
        out = _call(fake, items=self.ITEMS[1:], validate_only=False, checksum=preview["checksum"])
        self.assertEqual(out["status"], "STALE")
        self.assertEqual(fake.uploads, [])

    def test_refusals(self):
        for item, words in (
            ({**self.ITEMS[0], "adjusted_at": "2026-12-10 14:30:00"}, "time zone"),
            ({**self.ITEMS[0], "new_value": 5}, "RETRACT takes no new_value"),
            ({**self.ITEMS[1], "new_value": None}, "new_value"),
            ({**self.ITEMS[0], "order_id": ""}, "order_id"),
        ):
            with self.subTest(words=words), self.assertRaisesRegex(ValueError, words):
                _call(Fake(), items=[item])


if __name__ == "__main__":
    unittest.main()
