"""The shared write engine: preview, the check just before writing, the write, and the after-read.

Run with: ``uv run python -m unittest tests.test_engine``
"""

from __future__ import annotations

import re
import unittest
from types import SimpleNamespace
from unittest import mock

from google_ads_mcp.tools import _engine
from google_ads_mcp.tools._engine import ItemChange

CID = "6584437513"
CAMPAIGN = f"customers/{CID}/campaigns/11"
BUDGET = f"customers/{CID}/campaignBudgets/22"


def _row(resource: str, rn: str, values: dict) -> SimpleNamespace:
    """A search row: ``row.<resource>.<field>`` with enums as objects carrying ``.name``."""
    obj: dict = {"resource_name": rn}
    for path, value in values.items():
        node = obj
        parts = path.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = SimpleNamespace(name=value) if isinstance(value, str) and value.isupper() else value

    def build(d):
        return SimpleNamespace(**{k: build(v) if isinstance(v, dict) else v for k, v in d.items()})

    return SimpleNamespace(**{resource: build(obj)})


class FakeAds:
    """GoogleAdsService: ``state`` maps resource name -> (resource, {field: value}); mutate applies updates."""

    def __init__(self, state: dict, *, apply=True, raise_on_commit: Exception | None = None):
        self.state = state
        self.apply = apply
        self.raise_on_commit = raise_on_commit
        self.requests: list[dict] = []

    def search(self, customer_id, query):
        names = re.findall(r"'([^']+)'", query)
        return [_row(res, rn, values) for rn, (res, values) in self.state.items() if rn in names]

    def mutate(self, request):
        self.requests.append(request)
        if request.get("validate_only"):
            return SimpleNamespace(mutate_operation_responses=[], partial_failure_error=None)
        if self.raise_on_commit:
            raise self.raise_on_commit
        responses = []
        for op in request["mutate_operations"]:
            (_kind, body), = op.items()
            if self.apply and "update" in body:
                rn = body["update"]["resource_name"]
                for path in body["update_mask"]["paths"]:
                    value = body["update"]
                    for part in path.split("."):
                        value = value[part]
                    self.state[rn][1][path] = value
            responses.append(SimpleNamespace(resource_name=body.get("update", {}).get("resource_name", "")))
        return SimpleNamespace(mutate_operation_responses=responses, partial_failure_error=None)


def _client(ads: FakeAds) -> SimpleNamespace:
    return SimpleNamespace(get_service=lambda name: ads)


def _budget_state(amount=15_000_000, name="Custom Runners budget"):
    return {BUDGET: ("campaign_budget", {"name": name, "amount_micros": amount})}


def _budget_change(new_micros: int) -> ItemChange:
    return ItemChange(
        resource="campaign_budget",
        key=BUDGET,
        operation="UPDATE",
        fields={"amount_micros": new_micros},
        entity="Campaign budget",
        name_field="name",
    )


class ProposeTests(unittest.TestCase):
    def test_preview_shows_current_and_new_in_currency_with_a_checksum(self):
        ads = FakeAds(_budget_state())
        out = _engine.run(_client(ads), CID, [_budget_change(18_000_000)], validate_only=True, checksum=None, currency="USD")
        self.assertEqual(out["status"], "PROPOSED")
        self.assertEqual(
            out["change_items"],
            [
                {
                    "operation": "UPDATE",
                    "entity_readable": "Campaign budget",
                    "primary_key_readable": "Custom Runners budget",
                    "field_readable": "amount",
                    "value_readable": "18.00 USD",
                    "original_value_readable": "15.00 USD",
                    "item_key": BUDGET,
                    "warnings": [],
                }
            ],
        )
        self.assertRegex(out["checksum"], r"^[0-9a-f]{64}$")
        self.assertTrue(ads.requests[0]["validate_only"])

    def test_only_the_asked_fields_are_in_the_update_mask(self):
        ads = FakeAds(_budget_state())
        _engine.run(_client(ads), CID, [_budget_change(18_000_000)], validate_only=True, checksum=None, currency="USD")
        op = ads.requests[0]["mutate_operations"][0]["campaign_budget_operation"]
        self.assertEqual(op["update_mask"], {"paths": ["amount_micros"]})
        self.assertEqual(op["update"], {"resource_name": BUDGET, "amount_micros": 18_000_000})

    def test_a_big_jump_is_refused_unless_allowed(self):
        ads = FakeAds(_budget_state())
        with self.assertRaisesRegex(ValueError, "more than 5"):
            _engine.run(_client(ads), CID, [_budget_change(150_000_000)], validate_only=True, checksum=None, currency="USD")
        out = _engine.run(
            _client(ads), CID, [_budget_change(150_000_000)], validate_only=True, checksum=None, currency="USD",
            allow_large_change=True,
        )
        self.assertIn("more than 5", out["change_items"][0]["warnings"][0])

    def test_an_update_of_an_item_that_does_not_exist_is_refused(self):
        ads = FakeAds({})
        with self.assertRaisesRegex(ValueError, "not found"):
            _engine.run(_client(ads), CID, [_budget_change(18_000_000)], validate_only=True, checksum=None, currency="USD")


class CommitTests(unittest.TestCase):
    def _propose_then(self, ads: FakeAds, new=18_000_000, **kw):
        proposal = _engine.run(_client(ads), CID, [_budget_change(new)], validate_only=True, checksum=None, currency="USD")
        return _engine.run(
            _client(ads), CID, [_budget_change(new)], validate_only=False, checksum=proposal["checksum"], currency="USD", **kw
        )

    def test_confirm_writes_then_reads_back(self):
        ads = FakeAds(_budget_state())
        out = self._propose_then(ads)
        self.assertEqual(out["status"], "APPLIED")
        self.assertEqual(out["results"][0]["outcome"], "applied")
        self.assertEqual(out["results"][0]["now"], "18.00 USD")
        self.assertTrue(ads.requests[-1]["partial_failure"])

    def test_confirm_without_checksum_is_refused(self):
        ads = FakeAds(_budget_state())
        with self.assertRaisesRegex(ValueError, "checksum"):
            _engine.run(_client(ads), CID, [_budget_change(18_000_000)], validate_only=False, checksum=None, currency="USD")

    def test_a_change_in_google_since_the_preview_is_stale_and_nothing_is_written(self):
        ads = FakeAds(_budget_state())
        proposal = _engine.run(_client(ads), CID, [_budget_change(18_000_000)], validate_only=True, checksum=None, currency="USD")
        ads.state[BUDGET][1]["amount_micros"] = 16_000_000  # someone edited it in the console
        out = _engine.run(
            _client(ads), CID, [_budget_change(18_000_000)], validate_only=False, checksum=proposal["checksum"], currency="USD"
        )
        self.assertEqual(out["status"], "STALE")
        self.assertEqual(len(ads.requests), 1)  # only the preview reached Mutate

    def test_google_keeping_the_old_value_is_not_applied(self):
        ads = FakeAds(_budget_state(), apply=False)
        out = self._propose_then(ads)
        self.assertEqual((out["status"], out["results"][0]["outcome"]), ("NOT_APPLIED", "not_applied"))
        self.assertIn("15.00 USD", out["results"][0]["reason"])

    def test_a_lost_connection_is_settled_by_the_after_read(self):
        ads = FakeAds(_budget_state(), raise_on_commit=TimeoutError("deadline exceeded"))
        out = self._propose_then(ads)
        # Nothing changed at Google (the fake never applied), so the after-read settles it as not applied.
        self.assertEqual(out["results"][0]["outcome"], "not_applied")

    def test_a_lost_connection_with_an_unreadable_item_is_unknown(self):
        ads = FakeAds(_budget_state(), raise_on_commit=TimeoutError("deadline exceeded"))
        proposal = _engine.run(_client(ads), CID, [_budget_change(18_000_000)], validate_only=True, checksum=None, currency="USD")
        real_read = _engine.read_current
        calls = {"n": 0}

        def flaky_read(*a, **k):
            calls["n"] += 1
            if calls["n"] >= 2:  # the read just before writing works, the after-read does not
                raise TimeoutError("still down")
            return real_read(*a, **k)

        with mock.patch.object(_engine, "read_current", side_effect=flaky_read):
            out = _engine.run(
                _client(ads), CID, [_budget_change(18_000_000)], validate_only=False, checksum=proposal["checksum"],
                currency="USD",
            )
        self.assertEqual((out["status"], out["results"][0]["outcome"]), ("UNKNOWN", "unknown"))

    def test_a_per_item_refusal_is_not_applied_with_googles_reason(self):
        ads = FakeAds(_budget_state())
        with mock.patch.object(_engine, "_partial_failures", return_value=({0: "Too low."}, "")):
            out = self._propose_then(ads)
        self.assertEqual(out["results"][0]["outcome"], "not_applied")
        self.assertEqual(out["results"][0]["reason"], "Too low.")


class FailedIndexesTests(unittest.TestCase):
    def test_reads_googles_partial_failure_details(self):
        from google.ads.googleads.v26.errors.types.errors import (
            ErrorLocation,
            GoogleAdsError,
            GoogleAdsFailure,
        )
        from google.protobuf.any_pb2 import Any as AnyPb

        failure = GoogleAdsFailure(
            errors=[
                GoogleAdsError(
                    message="Too low.",
                    location=ErrorLocation(field_path_elements=[ErrorLocation.FieldPathElement(field_name="mutate_operations", index=1)]),
                )
            ]
        )
        detail = AnyPb(type_url="type.googleapis.com/google.ads.googleads.v26.errors.GoogleAdsFailure",
                       value=GoogleAdsFailure.serialize(failure))
        response = SimpleNamespace(partial_failure_error=SimpleNamespace(code=3, details=[detail]))
        self.assertEqual(_engine._failed_indexes(response), {1: "Too low."})

    def test_an_error_tied_to_no_operation_is_reported_apart(self):
        from google.ads.googleads.v26.errors.types.errors import GoogleAdsError, GoogleAdsFailure
        from google.protobuf.any_pb2 import Any as AnyPb

        failure = GoogleAdsFailure(errors=[GoogleAdsError(message="Request level.")])
        detail = AnyPb(type_url="type.googleapis.com/google.ads.googleads.v26.errors.GoogleAdsFailure",
                       value=GoogleAdsFailure.serialize(failure))
        response = SimpleNamespace(partial_failure_error=SimpleNamespace(code=3, details=[detail]))
        self.assertEqual(_engine._partial_failures(response), ({}, "Request level."))
        self.assertEqual(_engine._partial_failures(SimpleNamespace(partial_failure_error=SimpleNamespace(code=3, details=[], message="Bad."))),
                         ({}, "Bad."))

    def test_a_create_is_unknown_when_google_reports_an_error_it_cannot_place(self):
        from google.ads.googleads.v26.errors.types.errors import GoogleAdsError, GoogleAdsFailure
        from google.protobuf.any_pb2 import Any as AnyPb

        class Loose(FakeAds):
            def mutate(self, request):
                out = super().mutate(request)
                if request.get("validate_only"):
                    return out
                failure = GoogleAdsFailure(errors=[GoogleAdsError(message="Request level.")])
                detail = AnyPb(type_url="type.googleapis.com/google.ads.googleads.v26.errors.GoogleAdsFailure",
                               value=GoogleAdsFailure.serialize(failure))
                out.partial_failure_error = SimpleNamespace(code=3, details=[detail])
                return out

        ads = Loose({})
        item = ItemChange(resource="campaign_budget", key=f"customers/{CID}/campaignBudgets/-1", operation="CREATE",
                          fields={"name": "B", "amount_micros": 5_000_000}, entity="Campaign budget")
        kw = dict(currency="USD")
        preview = _engine.run(_client(ads), CID, [item], validate_only=True, checksum=None, **kw)
        out = _engine.run(_client(ads), CID, [item], validate_only=False, checksum=preview["checksum"], **kw)
        self.assertEqual(out["results"][0]["outcome"], "unknown")
        self.assertIn("Request level.", out["results"][0]["reason"])

    def test_no_partial_failure_is_empty(self):
        self.assertEqual(_engine._failed_indexes(SimpleNamespace(partial_failure_error=None)), {})


class ChecksumTests(unittest.TestCase):
    def test_image_bytes_are_hashed_not_spelled_out(self):
        big = b"\x89PNG" + bytes(range(256)) * 4000
        ops = [{"asset_operation": {"create": {"image_asset": {"data": big}}}}]
        same = _engine.checksum(CID, ops, {})
        self.assertEqual(same, _engine.checksum(CID, [{"asset_operation": {"create": {"image_asset": {"data": bytes(big)}}}}], {}))
        other = [{"asset_operation": {"create": {"image_asset": {"data": big + b"x"}}}}]
        self.assertNotEqual(same, _engine.checksum(CID, other, {}))
        with mock.patch.object(_engine.hashlib, "sha256", wraps=_engine.hashlib.sha256) as sha:
            _engine.checksum(CID, ops, {})
        payload = sha.call_args_list[-1].args[0]
        self.assertLess(len(payload), 1000)  # the image is a digest in the payload, not 1 MB of repr


if __name__ == "__main__":
    unittest.main()


class RealEnumTests(unittest.TestCase):
    def test_googles_enums_read_as_their_names_not_numbers(self):
        from google.ads.googleads.v26.enums.types.campaign_status import (
            CampaignStatusEnum,
        )

        self.assertEqual(_engine._plain(CampaignStatusEnum.CampaignStatus.ENABLED), "ENABLED")

    def test_an_item_can_name_its_fields_for_people(self):
        item = ItemChange(resource="campaign", key="k", operation="UPDATE",
                          fields={"network_settings.target_search_network": False},
                          labels={"network_settings.target_search_network": "search partners"})
        self.assertEqual(_engine._change_items([item], {"k": {}}, "USD")[0]["field_readable"], "search partners")


class NotSetTests(unittest.TestCase):
    def test_a_zero_amount_reads_as_not_set(self):
        self.assertEqual(_engine._readable("target_cpa_micros", 0, "USD"), "not set")


class WordsTests(unittest.TestCase):
    def test_a_switch_reads_on_or_off(self):
        self.assertEqual([_engine._readable("ai_max_setting.enable_ai_max", v, "USD") for v in (True, False)], ["on", "off"])

    def test_lead_form_field_words_go_only_on_the_lead_form_path(self):
        fields = [{"input_type": "FULL_NAME"}, {"input_type": "EMAIL"}]
        self.assertEqual(_engine._readable("lead_form_asset.fields", fields, "USD"), "full name, email")
        self.assertNotEqual(_engine._readable("fields", fields, "USD"), "full name, email")

    def test_product_names_keep_googles_casing(self):
        self.assertEqual(_engine._enum_words("PERFORMANCE_MAX_OPT_IN"), "Performance Max opt in")
        self.assertEqual([_engine.lower_words(v) for v in ("PERFORMANCE_MAX", "DEMAND_GEN", "SEARCH", "YOUTUBE_VIDEO")],
                         ["Performance Max", "Demand Gen", "search", "YouTube video"])

    def test_maximize_clicks_is_named_as_google_names_it(self):
        self.assertEqual(_engine._readable("bidding_strategy_type", "TARGET_SPEND", "USD"), "Maximize clicks")

    def test_int64_digit_strings_compare_exactly(self):
        big = 2 ** 53 + 1
        self.assertFalse(_engine._same({"amount_micros": str(big)}, {"amount_micros": big - 1}))  # equal as floats
        self.assertTrue(_engine._same({"amount_micros": str(big)}, {"amount_micros": big}))
        self.assertTrue(_engine._same({"bid": 2.0, "x": [1]}, {"bid": "2", "x": [1.0]}))


class OwnServiceMixTests(unittest.TestCase):
    def test_an_own_service_kind_is_still_refused_beside_others_without_a_custom_send(self):
        audience = ItemChange(resource="custom_audience", key=f"customers/{CID}/customAudiences/-1", operation="CREATE",
                              fields={"name": "x"})
        with self.assertRaisesRegex(ValueError, "sent on their own"):
            _engine.run(_client(FakeAds(_budget_state())), CID, [_budget_change(18_000_000), audience], validate_only=True,
                        checksum=None, currency="USD")


class ListValueTests(unittest.TestCase):
    def test_a_list_of_text_assets_reads_and_compares_as_texts(self):
        read = _engine._plain([SimpleNamespace(text="A"), SimpleNamespace(text="B")])
        self.assertEqual(read, ["A", "B"])
        self.assertEqual(_engine._comparable([{"text": "A"}, {"text": "B"}]), ["A", "B"])


class ExemptionTests(unittest.TestCase):
    KEY = {"policy_name": "X", "violating_text": "y"}

    def test_keys_go_where_each_operation_takes_them(self):
        new_kw = ItemChange(resource="ad_group_criterion", key="customers/1/adGroupCriteria/7~-1", operation="CREATE",
                            fields={"keyword.text": "x"})
        ad = ItemChange(resource="ad_group_ad", key="customers/1/adGroupAds/7~9", operation="UPDATE", fields={"status": "PAUSED"})
        budget = ItemChange(resource="campaign_budget", key=BUDGET, operation="UPDATE", fields={"amount_micros": 1})
        removed = ItemChange(resource="ad_group_ad", key="customers/1/adGroupAds/7~9", operation="REMOVE")
        self.assertEqual(_engine._operation(new_kw, [self.KEY])["ad_group_criterion_operation"]["exempt_policy_violation_keys"],
                         [self.KEY])
        self.assertEqual(_engine._operation(ad, [self.KEY])["ad_group_ad_operation"]["policy_validation_parameter"],
                         {"exempt_policy_violation_keys": [self.KEY]})
        self.assertNotIn("policy_validation_parameter", _engine._operation(budget, [self.KEY])["campaign_budget_operation"])
        self.assertEqual(_engine._operation(removed, [self.KEY]), {"ad_group_ad_operation": {"remove": removed.key}})


class DisplayTests(unittest.TestCase):
    def test_a_removal_reads_as_removed(self):
        item = ItemChange(resource="ad_group_criterion", key="k", operation="REMOVE", entity="Keyword", name="wool rugs")
        line = _engine._change_items([item], {"k": {}}, "USD")[0]
        self.assertEqual((line["field_readable"], line["original_value_readable"], line["value_readable"]),
                         ("keyword", "wool rugs", "removed"))

    def test_references_to_other_items_are_not_shown_as_lines(self):
        item = ItemChange(resource="ad_group_criterion", key="k", operation="CREATE",
                          fields={"ad_group": "customers/1/adGroups/7", "keyword.text": "rugs"}, name="rugs")
        self.assertEqual([line["field_readable"] for line in _engine._change_items([item], {}, "USD")], ["keyword text"])

    def test_the_jump_message_uses_the_items_label(self):
        ads = FakeAds({BUDGET: ("campaign_budget", {"name": "B", "amount_micros": 10_000})})
        change = ItemChange(resource="campaign_budget", key=BUDGET, operation="UPDATE", fields={"amount_micros": 1_500_000},
                            labels={"amount_micros": "daily budget"})
        with self.assertRaisesRegex(ValueError, "^daily budget"):
            _engine.run(_client(ads), CID, [change], validate_only=True, checksum=None, currency="USD")

    def test_moving_onto_another_item_is_still_shown_on_an_update(self):
        item = ItemChange(resource="campaign", key="k", operation="UPDATE", fields={"campaign_budget": "customers/1/campaignBudgets/9"})
        self.assertEqual(len(_engine._change_items([item], {"k": {}}, "USD")), 1)

    def test_a_field_labelled_empty_is_not_shown(self):
        item = ItemChange(resource="campaign_criterion", key="k", operation="CREATE",
                          fields={"negative": True, "keyword.text": "x"}, labels={"negative": ""})
        self.assertEqual([line["field_readable"] for line in _engine._change_items([item], {}, "USD")], ["keyword text"])

    def test_no_bid_adjustment_reads_as_none_not_zero(self):
        item = ItemChange(resource="campaign_criterion", key="k", operation="UPDATE", fields={"bid_modifier": 0.8})
        self.assertEqual(_engine._change_items([item], {"k": {"bid_modifier": 0.0}}, "USD")[0]["original_value_readable"], "none")

    def test_a_read_name_wins_over_a_fallback_name(self):
        ads = FakeAds({BUDGET: ("campaign_budget", {"name": "Real name", "amount_micros": 15_000_000})})
        change = _budget_change(16_000_000)
        change.name = "Fallback"
        out = _engine.run(_client(ads), CID, [change], validate_only=True, checksum=None, currency="USD")
        self.assertEqual(out["change_items"][0]["primary_key_readable"], "Real name")


class CustomSendTests(unittest.TestCase):
    def test_a_custom_send_skips_googles_dry_run_and_is_used_to_apply(self):
        ads = FakeAds(_budget_state())
        sent = []

        def send():
            sent.append(1)
            ads.state[BUDGET][1]["amount_micros"] = 18_000_000
            return {}, [SimpleNamespace(resource_name="customers/1/recommendations/9")]

        proposal = _engine.run(_client(ads), CID, [_budget_change(18_000_000)], validate_only=True, checksum=None,
                               currency="USD", send=send)
        self.assertEqual((ads.requests, sent), ([], []))  # no Mutate dry run, nothing sent
        out = _engine.run(_client(ads), CID, [_budget_change(18_000_000)], validate_only=False,
                          checksum=proposal["checksum"], currency="USD", send=send)
        self.assertEqual((out["status"], sent), ("APPLIED", [1]))

    def test_an_unset_target_roas_reads_as_not_set(self):
        self.assertEqual(_engine._readable("maximize_conversion_value.target_roas", 0.0, "USD"), "not set")


class LinkedCreateTests(unittest.TestCase):
    def test_a_temporary_id_goes_into_the_create_and_atomic_turns_off_partial_failure(self):
        ads = FakeAds({})
        asset = ItemChange(resource="asset", key=f"customers/{CID}/assets/-1", operation="CREATE",
                           fields={"callout_asset.callout_text": "Free shipping"}, temp_id=True)
        link = ItemChange(resource="campaign_asset", key="link", operation="CREATE",
                          fields={"campaign": CAMPAIGN, "asset": f"customers/{CID}/assets/-1", "field_type": "CALLOUT"})
        proposal = _engine.run(_client(ads), CID, [asset, link], validate_only=True, checksum=None, currency="USD", atomic=True)
        self.assertEqual(ads.requests[0]["mutate_operations"][0]["asset_operation"]["create"]["resource_name"], f"customers/{CID}/assets/-1")
        _engine.run(_client(ads), CID, [asset, link], validate_only=False, checksum=proposal["checksum"], currency="USD", atomic=True)
        self.assertFalse(ads.requests[-1]["partial_failure"])


class CreatedIdTests(unittest.TestCase):
    def test_a_create_answers_with_the_new_items_id_for_a_later_step(self):
        class Creates(FakeAds):
            def mutate(self, request):
                self.requests.append(request)
                return SimpleNamespace(mutate_operation_responses=[SimpleNamespace(resource_name=f"customers/{CID}/campaignBudgets/99")],
                                       partial_failure_error=None)

        ads = Creates({})
        item = ItemChange(resource="campaign_budget", key=f"customers/{CID}/campaignBudgets/-1", operation="CREATE",
                          fields={"name": "Brand only", "amount_micros": 20_000_000})
        proposal = _engine.run(_client(ads), CID, [item], validate_only=True, checksum=None, currency="USD")
        out = _engine.run(_client(ads), CID, [item], validate_only=False, checksum=proposal["checksum"], currency="USD")
        self.assertEqual(out["results"][0]["item_key"], f"customers/{CID}/campaignBudgets/99")
        self.assertEqual(out["results"][0]["id"], "99")


class CeilingTests(unittest.TestCase):
    def test_an_absurd_bid_with_nothing_to_compare_is_refused(self):
        ads = FakeAds({"kw": ("ad_group_criterion", {"cpc_bid_micros": 0})})
        change = ItemChange(resource="ad_group_criterion", key="kw", operation="UPDATE", fields={"cpc_bid_micros": 20_000_000_000})
        with self.assertRaisesRegex(ValueError, "safety ceiling"):
            _engine.run(_client(ads), CID, [change], validate_only=True, checksum=None, currency="USD", allow_large_change=True)


class ReviewFixTests(unittest.TestCase):
    def test_a_recommendation_result_has_no_response_oneof_but_still_names_itself(self):
        from google.ads.googleads.v26.services.types.recommendation_service import ApplyRecommendationResult

        result = ApplyRecommendationResult(resource_name="customers/1/recommendations/9")
        self.assertEqual(_engine._result_name(result), "customers/1/recommendations/9")

    def test_numbers_compare_as_numbers_not_text(self):
        item = ItemChange(resource="campaign", key="k", operation="UPDATE", fields={"maximize_conversion_value.target_roas": 0})
        out = _engine._settle(item, 0, {}, [], {"k": {"maximize_conversion_value.target_roas": 0.0}}, "", "USD")
        self.assertEqual(out["outcome"], "applied")

    def test_an_item_can_allow_googles_rounding(self):
        item = ItemChange(resource="campaign", key="k", operation="UPDATE", fields={"target_cpa.target_cpa_micros": 80_123_456},
                          tolerance={"target_cpa.target_cpa_micros": 10_000})
        out = _engine._settle(item, 0, {}, [], {"k": {"target_cpa.target_cpa_micros": 80_120_000}}, "", "USD")
        self.assertEqual(out["outcome"], "applied")


class ResourceNameTests(unittest.TestCase):
    def test_a_quote_never_reaches_a_query(self):
        from google_ads_mcp.tools import _area

        self.assertEqual(_area.resource_name("customers/1/campaignCriteria/5~9", "1", "campaignCriteria"),
                         "customers/1/campaignCriteria/5~9")
        with self.assertRaisesRegex(ValueError, "resource name"):
            _area.resource_name("customers/1/campaignCriteria/5' OR 'x", "1", "campaignCriteria")


class CreateCeilingTests(unittest.TestCase):
    """A create has no current value, but its amounts still meet the safety ceilings (a typo of 25000 for 25.00)."""

    def _prepare(self, item):
        _engine._prepare([item], {}, "USD", allow_large_change=False)

    def test_a_new_budget_over_the_ceiling_is_refused(self):
        from google_ads_mcp.tools import _limits

        item = ItemChange(resource="campaign_budget", key=f"customers/{CID}/campaignBudgets/-1", operation="CREATE",
                          fields={"amount_micros": _limits.max_amount_micros("USD") + 1}, name="Summer budget", temp_id=True)
        with self.assertRaises(ValueError) as ctx:
            self._prepare(item)
        self.assertIn("Summer budget", str(ctx.exception))
        self.assertIn("ceiling", str(ctx.exception))

    def test_a_new_keyword_bid_over_the_ceiling_is_refused(self):
        from google_ads_mcp.tools import _limits

        item = ItemChange(resource="ad_group_criterion", key=f"customers/{CID}/adGroupCriteria/1~-2", operation="CREATE",
                          fields={"keyword.text": "shoes", "cpc_bid_micros": _limits.max_cpc_bid_micros("USD") + 1},
                          name="keyword 'shoes'")
        with self.assertRaises(ValueError) as ctx:
            self._prepare(item)
        self.assertIn("keyword 'shoes'", str(ctx.exception))

    def test_krw_budget_under_ceiling(self):
        """Review Focus 4: an ordinary budget in a currency of small units is not a typo. 20 million won a day (about
        14,000 dollars) was over the dollar ceiling as a number; scaled to won it passes, and the ceiling still holds."""
        from google_ads_mcp.tools import _limits

        budget = 20_000_000 * 1_000_000
        self.assertGreater(budget, _limits.max_amount_micros("USD"))
        item = ItemChange(resource="campaign_budget", key=f"customers/{CID}/campaignBudgets/-1", operation="CREATE",
                          fields={"amount_micros": budget}, name="Seoul budget", temp_id=True)
        _engine._prepare([item], {}, "KRW", allow_large_change=False)
        item.fields["amount_micros"] = _limits.max_amount_micros("KRW") + 1
        with self.assertRaisesRegex(ValueError, "Seoul budget.*ceiling"):
            _engine._prepare([item], {}, "KRW", allow_large_change=False)
        self.assertEqual(_limits.max_cpc_bid_micros("krw"), _limits.max_cpc_bid_micros("USD") * 1000)

    def test_usd_ceiling_unchanged(self):
        from google_ads_mcp.tools import _limits

        self.assertEqual((_limits.max_amount_micros("USD"), _limits.max_cpc_bid_micros("USD")),
                         (10_000_000_000_000, 10_000_000_000))
        _limits._factor.cache_clear()  # it warns once per currency: an earlier test may have asked already
        with self.assertLogs("google_ads_mcp.tools._limits", "WARNING") as logged:
            self.assertEqual(_limits.max_amount_micros("XYZ"), 10_000_000_000_000)  # unknown: the dollar value
        self.assertIn("XYZ", logged.output[0])

    def test_a_create_under_the_ceiling_passes(self):
        item = ItemChange(resource="campaign_budget", key=f"customers/{CID}/campaignBudgets/-1", operation="CREATE",
                          fields={"amount_micros": 25_000_000}, name="Summer budget", temp_id=True)
        self._prepare(item)


def _google_refusal(*errors):
    """A real GoogleAdsException carrying ``errors`` (each: message, operation index or None, error_code, details)."""
    from google.ads.googleads.errors import GoogleAdsException
    from google.ads.googleads.v26.errors.types.errors import ErrorLocation, GoogleAdsError, GoogleAdsFailure

    built = []
    for message, index, code, details in errors:
        location = ErrorLocation(field_path_elements=[ErrorLocation.FieldPathElement(field_name="mutate_operations", index=index)]) if index is not None else None
        kwargs = {"message": message}
        if location is not None:
            kwargs["location"] = location
        if code is not None:
            kwargs["error_code"] = code
        if details is not None:
            kwargs["details"] = details
        built.append(GoogleAdsError(**kwargs))
    return GoogleAdsException(None, None, GoogleAdsFailure(errors=built), "req-1")


class RefusingAds(FakeAds):
    """Refuses the preview (``on_validate``) or the send (``on_commit``) with a GoogleAdsException."""

    def __init__(self, state, *, on_validate=None, on_commit=None):
        super().__init__(state)
        self.on_validate, self.on_commit = on_validate, on_commit

    def mutate(self, request):
        self.requests.append(request)
        if request.get("validate_only") and self.on_validate:
            raise self.on_validate
        if not request.get("validate_only") and self.on_commit:
            raise self.on_commit
        return SimpleNamespace(mutate_operation_responses=[], partial_failure_error=None)


def _creates(n=3):
    return [ItemChange(resource="ad_group", key=f"customers/{CID}/adGroups/-{i + 1}", operation="CREATE",
                       fields={"name": f"Group {i + 1}"}, name=f"ad group 'Group {i + 1}'", temp_id=True) for i in range(n)]


class RefusalTests(unittest.TestCase):
    def test_preview_refusal_names_the_item(self):
        ads = RefusingAds({}, on_validate=_google_refusal(("Too long.", 2, None, None)))
        out = _engine.run(_client(ads), CID, _creates(), validate_only=True, checksum=None, currency="USD", atomic=True)
        self.assertEqual(out["status"], "REFUSED")
        self.assertEqual(out["refusals"][0]["index"], 2)
        self.assertEqual(out["refusals"][0]["name"], "ad group 'Group 3'")
        self.assertIn("Too long.", out["refusals"][0]["reason"])

    def test_atomic_apply_refusal_names_the_cause_and_marks_the_rest(self):
        items = _creates()
        preview = _engine.run(_client(FakeAds({})), CID, items, validate_only=True, checksum=None, currency="USD", atomic=True)
        ads = RefusingAds({}, on_commit=_google_refusal(("Duplicate name.", 1, None, None)))
        out = _engine.run(_client(ads), CID, _creates(), validate_only=False, checksum=preview["checksum"], currency="USD", atomic=True)
        by_name = {r["name"]: r for r in out["results"]}
        self.assertEqual({r["outcome"] for r in out["results"]}, {"not_applied"})
        self.assertIn("Duplicate name.", by_name["ad group 'Group 2'"]["reason"])
        self.assertIn("another item in this launch was refused", by_name["ad group 'Group 1'"]["reason"])
        self.assertIn("ad group 'Group 2'", by_name["ad group 'Group 1'"]["reason"])

    def test_policy_finding_is_exemptible_with_its_key(self):
        from google.ads.googleads.v26.common.types.policy import PolicyTopicEntry, PolicyViolationKey
        from google.ads.googleads.v26.errors.types.errors import ErrorDetails, PolicyFindingDetails, PolicyViolationDetails

        details = ErrorDetails(
            policy_violation_details=PolicyViolationDetails(
                external_policy_name="Trademarks", is_exemptible=True,
                key=PolicyViolationKey(policy_name="TRADEMARKS", violating_text="Acme"),
            ),
            policy_finding_details=PolicyFindingDetails(policy_topic_entries=[PolicyTopicEntry(topic="TRADEMARKS")]),
        )
        ads = RefusingAds({}, on_validate=_google_refusal(("Policy finding.", 0, None, details)))
        out = _engine.run(_client(ads), CID, _creates(1), validate_only=True, checksum=None, currency="USD", atomic=True)
        policy = out["refusals"][0]["policy"]
        self.assertEqual(policy["topic"], "TRADEMARKS")
        self.assertTrue(policy["exemptible"])
        self.assertEqual(policy["key"], {"policy_name": "TRADEMARKS", "violating_text": "Acme"})

    def test_eu_declaration_block_has_the_fix_text(self):
        from google.ads.googleads.v26.errors.types.errors import ErrorCode
        from google.ads.googleads.v26.errors.types.mutate_error import MutateErrorEnum

        code = ErrorCode(mutate_error=MutateErrorEnum.MutateError.EU_POLITICAL_ADVERTISING_DECLARATION_REQUIRED)
        ads = RefusingAds({}, on_validate=_google_refusal(("Declare EU political ads.", None, code, None)))
        out = _engine.run(_client(ads), CID, _creates(1), validate_only=True, checksum=None, currency="USD", atomic=True)
        refusal = out["refusals"][0]
        self.assertIsNone(refusal["index"])
        self.assertEqual(refusal["item_key"], "")
        self.assertIn("campaign.missing_eu_political_advertising_declaration", refusal["reason"])

    def test_manage_tool_refused_preview_is_still_a_tool_error(self):
        from google_ads_mcp.tools import _area

        ads = RefusingAds({}, on_validate=_google_refusal(("Too long.", 0, None, None)))
        with self.assertRaises(ValueError) as ctx:
            _area.respond(_client(ads), {"validate_only": True}, CID, _creates(1))
        self.assertIn("ad group 'Group 1'", str(ctx.exception))
        self.assertIn("Too long.", str(ctx.exception))


class CreatingAds(FakeAds):
    """Creates as Google does: each create gets a real id and is readable afterwards (``stored`` overrides what Google
    keeps for a field; ``unreadable`` makes every read after the send fail)."""

    def __init__(self, state=None, *, stored=None, unreadable=False):
        super().__init__(dict(state or {}))
        self.stored, self.unreadable, self.sent = dict(stored or {}), unreadable, False
        self.next_id = 100
        self.queries: list[str] = []

    def search(self, customer_id, query):
        self.queries.append(query)
        if self.unreadable and self.sent:
            raise RuntimeError("read failed")
        return super().search(customer_id, query)

    def mutate(self, request):
        self.requests.append(request)
        if request.get("validate_only"):
            return SimpleNamespace(mutate_operation_responses=[], partial_failure_error=None)
        self.sent = True
        responses = []
        for op in request["mutate_operations"]:
            (kind, body), = op.items()
            resource = kind.removesuffix("_operation")
            create = body["create"]
            segment = {"campaign_budget": "campaignBudgets", "ad_group": "adGroups"}[resource]
            rn = f"customers/{CID}/{segment}/{self.next_id}"
            self.next_id += 1
            values = {}

            def flat(node, prefix=""):
                for key, value in node.items():
                    if key == "resource_name":
                        continue
                    if isinstance(value, dict):
                        flat(value, f"{prefix}{key}.")
                    else:
                        values[f"{prefix}{key}"] = value

            flat(create)
            values.update(self.stored)
            self.state[rn] = (resource, values)
            responses.append(SimpleNamespace(resource_name=rn))
        return SimpleNamespace(mutate_operation_responses=responses, partial_failure_error=None)


class CreateReadBackTests(unittest.TestCase):
    def _budget(self):
        return ItemChange(resource="campaign_budget", key=f"customers/{CID}/campaignBudgets/-1", operation="CREATE",
                          fields={"name": "Brand only", "amount_micros": 20_000_000}, name="budget 'Brand only'", temp_id=True)

    def _apply(self, ads):
        proposal = _engine.run(_client(ads), CID, [self._budget()], validate_only=True, checksum=None, currency="USD")
        return _engine.run(_client(ads), CID, [self._budget()], validate_only=False, checksum=proposal["checksum"], currency="USD")

    def test_created_item_is_read_back(self):
        ads = CreatingAds()
        out = self._apply(ads)
        self.assertEqual(out["results"][0]["outcome"], "applied")
        self.assertEqual(out["results"][0]["id"], "100")
        self.assertTrue(any("campaignBudgets/100" in q and "amount_micros" in q for q in ads.queries),
                        "the new budget was not read back")

    def test_a_field_google_changed_is_not_applied(self):
        out = self._apply(CreatingAds(stored={"amount_micros": 10_000_000}))
        result = out["results"][0]
        self.assertEqual(result["outcome"], "not_applied")
        self.assertIn("Google created it with", result["reason"])
        self.assertEqual(result["id"], "100")

    def test_read_failure_after_create_is_unknown_not_applied(self):
        result = self._apply(CreatingAds(unreadable=True))["results"][0]
        self.assertEqual(result["outcome"], "unknown")
        self.assertEqual(result["id"], "100")


class OnNewTests(unittest.TestCase):
    """An update on something Google makes with a create in the same request (a new campaign's conversion goals)."""

    def _items(self):
        campaign = ItemChange(resource="campaign", key=f"customers/{CID}/campaigns/-1", operation="CREATE",
                              fields={"name": "Shoes"}, name="campaign 'Shoes'", temp_id=True)
        goal = ItemChange(resource="campaign_conversion_goal", operation="UPDATE", on_new=True,
                          key=f"customers/{CID}/campaignConversionGoals/-1~PURCHASE~WEBSITE", fields={"biddable": True},
                          name="conversion goal PURCHASE")
        return [campaign, goal]

    def test_preview_does_not_look_for_it(self):
        ads = CampaignCreatingAds()
        out = _engine.run(_client(ads), CID, self._items(), validate_only=True, checksum=None, currency="USD", atomic=True)
        self.assertEqual(out["status"], "PROPOSED")
        self.assertFalse(any("campaignConversionGoals" in q for q in ads.queries))

    def test_it_is_read_back_under_the_real_id(self):
        ads = CampaignCreatingAds()
        preview = _engine.run(_client(ads), CID, self._items(), validate_only=True, checksum=None, currency="USD", atomic=True)
        out = _engine.run(_client(ads), CID, self._items(), validate_only=False, checksum=preview["checksum"], currency="USD", atomic=True)
        goal = out["results"][1]
        self.assertEqual(goal["outcome"], "applied", goal)
        self.assertEqual(goal["item_key"], f"customers/{CID}/campaignConversionGoals/100~PURCHASE~WEBSITE")


class CampaignCreatingAds(CreatingAds):
    """Creates a campaign (id 100), and updates its conversion goal as Google does."""

    def mutate(self, request):
        self.requests.append(request)
        if request.get("validate_only"):
            return SimpleNamespace(mutate_operation_responses=[], partial_failure_error=None)
        self.sent = True
        responses = []
        for op in request["mutate_operations"]:
            (kind, body), = op.items()
            if "create" in body:
                rn = f"customers/{CID}/campaigns/100"
                self.state[rn] = ("campaign", {"name": body["create"]["name"]})
            else:
                rn = body["update"]["resource_name"].replace("/-1~", "/100~")
                self.state[rn] = ("campaign_conversion_goal", {"biddable": body["update"]["biddable"]})
            responses.append(SimpleNamespace(resource_name=rn))
        return SimpleNamespace(mutate_operation_responses=responses, partial_failure_error=None)


class GaqlNameTests(unittest.TestCase):
    """Reads use Google's query names: the library's ``type_`` is GAQL's ``type`` (a read with ``type_`` is refused,
    and with it every read-back of a launch)."""

    def test_read_current_selects_gaql_names(self):
        ads = CreatingAds({"customers/1/adGroups/5": ("ad_group", {"type_": "SEARCH_STANDARD", "name": "G"})})
        ads.search = lambda customer_id, query: (ads.queries.append(query), [])[1]
        item = ItemChange(resource="ad_group", key="customers/1/adGroups/5", operation="UPDATE",
                          fields={"type_": "SEARCH_STANDARD", "device.type_": "MOBILE"})
        _engine.read_current(_client(ads), CID, [item])
        self.assertTrue(ads.queries)
        self.assertNotIn("type_", ads.queries[0])
        self.assertIn("ad_group.type", ads.queries[0])
        self.assertIn("ad_group.device.type", ads.queries[0])


class AssetReferenceTests(unittest.TestCase):
    """An update can name assets (an ad's images or videos), some of them made in the same request."""

    def test_an_asset_reference_reads_as_its_resource_name(self):
        read = [SimpleNamespace(asset=f"customers/{CID}/assets/5"), SimpleNamespace(asset=f"customers/{CID}/assets/6")]
        self.assertEqual(_engine._plain(read), [f"customers/{CID}/assets/5", f"customers/{CID}/assets/6"])
        self.assertTrue(_engine._same([{"asset": f"customers/{CID}/assets/5"}, {"asset": f"customers/{CID}/assets/6"}],
                                      _engine._plain(read)))

    def test_an_update_naming_an_asset_made_in_the_same_request_is_applied(self):
        ad = f"customers/{CID}/ads/99"
        temp = f"customers/{CID}/assets/-1"

        class Google(FakeAds):
            def mutate(self, request):
                if request.get("validate_only"):
                    return SimpleNamespace(mutate_operation_responses=[], partial_failure_error=None)
                responses = []
                for op in request["mutate_operations"]:
                    (_kind, body), = op.items()
                    if "create" in body:
                        responses.append(SimpleNamespace(resource_name=f"customers/{CID}/assets/700"))
                        self.state[f"customers/{CID}/assets/700"] = ("asset", {"youtube_video_asset.youtube_video_id": "abcdefghijk"})
                    else:  # Google stores the real name of the asset made just before
                        videos = [{"asset": v["asset"].replace(temp, f"customers/{CID}/assets/700")}
                                  for v in body["update"]["demand_gen_video_responsive_ad"]["videos"]]
                        self.state[ad][1]["demand_gen_video_responsive_ad.videos"] = videos
                        responses.append(SimpleNamespace(resource_name=ad))
                return SimpleNamespace(mutate_operation_responses=responses, partial_failure_error=None)

        def items():
            return [ItemChange(resource="asset", key=temp, operation="CREATE", temp_id=True,
                               fields={"youtube_video_asset.youtube_video_id": "abcdefghijk"}),
                    ItemChange(resource="ad", key=ad, operation="UPDATE",
                               fields={"demand_gen_video_responsive_ad.videos": [{"asset": temp}]})]

        ads = Google({ad: ("ad", {"demand_gen_video_responsive_ad.videos": [{"asset": f"customers/{CID}/assets/5"}]})})
        preview = _engine.run(_client(ads), CID, items(), validate_only=True, checksum=None, currency="USD", atomic=True)
        out = _engine.run(_client(ads), CID, items(), validate_only=False, checksum=preview["checksum"], currency="USD",
                          atomic=True)
        self.assertEqual([r["outcome"] for r in out["results"]], ["applied", "applied"])

        # Google stored another asset than the one made in the request: the update is not applied.
        class Keeps(Google):
            def mutate(self, request):
                response = super().mutate(request)
                self.state[ad][1]["demand_gen_video_responsive_ad.videos"] = [{"asset": f"customers/{CID}/assets/5"}]
                return response

        ads = Keeps({ad: ("ad", {"demand_gen_video_responsive_ad.videos": [{"asset": f"customers/{CID}/assets/5"}]})})
        preview = _engine.run(_client(ads), CID, items(), validate_only=True, checksum=None, currency="USD", atomic=True)
        out = _engine.run(_client(ads), CID, items(), validate_only=False, checksum=preview["checksum"], currency="USD",
                          atomic=True)
        self.assertEqual([r["outcome"] for r in out["results"]], ["applied", "not_applied"])


class GoalConfigServiceTests(unittest.TestCase):
    def test_campaign_goal_configs_go_through_their_own_service(self):
        self.assertEqual(_engine.OWN_SERVICE["campaign_goal_config"],
                         ("CampaignGoalConfigService", "mutate_campaign_goal_configs"))
