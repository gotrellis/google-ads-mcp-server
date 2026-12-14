"""Changes that depend on the account's current state: the tools read it and say what Google will do.

Run with: ``uv run python -m unittest tests.test_state_rules``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace as NS

from google_ads_mcp.tools import (
    _area,
    _errors,
    manage_ad_groups,
    manage_campaigns,
    manage_keywords,
    manage_recommendations,
    manage_targeting,
)
from tests.test_engine import CID, FakeAds, _client

CAMP = f"customers/{CID}/campaigns/11"
AG = f"customers/{CID}/adGroups/5"
KW = f"customers/{CID}/adGroupCriteria/5~77"
LOC = f"customers/{CID}/campaignCriteria/11~2124"
BUDGET = f"customers/{CID}/campaignBudgets/22"


def _state(kind="MANUAL_CPC", **campaign):
    return {
        CAMP: ("campaign", {"name": "Brand", "advertising_channel_type": "SEARCH", "bidding_strategy_type": kind,
                            "bidding_strategy": "",
                            "maximize_conversions.target_cpa_micros": 0, "maximize_conversion_value.target_roas": 0.0,
                            "target_spend.cpc_bid_ceiling_micros": 0, "target_cpa.target_cpa_micros": 0,
                            "target_roas.target_roas": 0.0, "campaign_budget": BUDGET, **campaign}),
        AG: ("ad_group", {"name": "Shoes", "campaign": CAMP, "cpc_bid_micros": 1_000_000}),
        KW: ("ad_group_criterion", {"keyword.text": "running shoes", "cpc_bid_micros": 1_000_000}),
        LOC: ("campaign_criterion", {"display_name": "Canada", "bid_modifier": 1.0}),
        BUDGET: ("campaign_budget", {"name": "Brand budget", "amount_micros": 40_000_000}),
    }


def _call(tool, state, _ads=None, **args):
    ads = _ads or FakeAds(state)
    return json.loads(tool.call(_client(ads), {"customer_id": CID, "_account_currency": "USD", **args})[0].text)


def _warnings(out):
    return [w for line in out["change_items"] for w in line["warnings"]]


class BidsIgnoredUnderAutomatedBiddingTests(unittest.TestCase):
    def test_an_ad_group_bid_under_maximize_clicks_says_google_ignores_it(self):
        out = _call(manage_ad_groups, _state("TARGET_SPEND"), items=[{"ad_group_id": "5", "cpc_bid": 1.5}])
        self.assertIn("Google ignores this bid", " ".join(_warnings(out)))

    def test_a_keyword_bid_under_maximize_conversions_says_google_ignores_it(self):
        out = _call(manage_keywords, _state("MAXIMIZE_CONVERSIONS"),
                    items=[{"ad_group_id": "5", "criterion_id": "77", "cpc_bid": 1.5}])
        self.assertIn("Google ignores this bid", " ".join(_warnings(out)))

    def test_a_bid_under_manual_cpc_has_no_such_warning(self):
        out = _call(manage_ad_groups, _state("MANUAL_CPC"), items=[{"ad_group_id": "5", "cpc_bid": 1.5}])
        self.assertEqual(_warnings(out), [])


    def test_an_ad_group_target_the_strategy_ignores_says_so(self):
        out = _call(manage_ad_groups, _state("MANUAL_CPC"), items=[{"ad_group_id": "5", "target_cpa": 20}])
        self.assertIn("Google ignores this target while the campaign bids with Manual CPC; it counts under Target CPA or "
                      "Maximize conversions.", _warnings(out))
        out = _call(manage_ad_groups, _state("TARGET_CPA"), items=[{"ad_group_id": "5", "target_cpm": 4}])
        self.assertIn("Google ignores this target", " ".join(_warnings(out)))
        for kind, item in (("MAXIMIZE_CONVERSIONS", {"target_cpa": 20}), ("TARGET_CPM", {"target_cpm": 4})):
            with self.subTest(kind=kind):
                self.assertEqual(_warnings(_call(manage_ad_groups, _state(kind), items=[{"ad_group_id": "5", **item}])), [])

    def test_a_bid_note_names_the_strategy_in_words(self):
        out = _call(manage_ad_groups, _state("TARGET_SPEND"), items=[{"ad_group_id": "5", "cpc_bid": 1.5}])
        self.assertIn("bids with Maximize clicks; switch the campaign to Manual CPC", " ".join(_warnings(out)))


class AdjustmentsIgnoredTests(unittest.TestCase):
    def test_a_location_adjustment_under_maximize_conversions_says_google_ignores_it(self):
        out = _call(manage_targeting, _state("MAXIMIZE_CONVERSIONS"), items=[
            {"campaign_id": "11", "kind": "LOCATION", "action": "SET_ADJUSTMENT", "criterion_id": "2124", "bid_adjustment": 1.2}])
        self.assertIn("Google ignores this adjustment", " ".join(_warnings(out)))

    def test_a_location_adjustment_under_maximize_clicks_is_used(self):
        out = _call(manage_targeting, _state("TARGET_SPEND"), items=[
            {"campaign_id": "11", "kind": "LOCATION", "action": "SET_ADJUSTMENT", "criterion_id": "2124", "bid_adjustment": 1.2}])
        self.assertEqual(_warnings(out), [])

    def test_device_rules(self):
        note = _area.adjustment_note
        self.assertIsNone(note("DEVICE", 0.0, "TARGET_ROAS", 0))  # excluding a device always counts
        self.assertIn("ignores", note("DEVICE", 1.2, "TARGET_ROAS", 0))
        self.assertIn("ignores", note("DEVICE", 1.2, "MAXIMIZE_CONVERSIONS", 0))
        self.assertIsNone(note("DEVICE", 1.2, "MAXIMIZE_CONVERSIONS", 40_000_000))  # target CPA uses device adjustments
        self.assertIsNone(note("DEVICE", 1.2, "TARGET_SPEND", 0))
        self.assertIsNone(note("LOCATION", 1.0, "TARGET_ROAS", 0))  # no adjustment at all


class CampaignBiddingInputsTests(unittest.TestCase):
    def test_a_max_cpc_limit_on_a_maximize_clicks_campaign_changes_the_limit(self):
        ads = FakeAds(_state("TARGET_SPEND"))
        manage_campaigns.call(_client(ads), {"customer_id": CID, "_account_currency": "USD",
                                             "items": [{"campaign_id": "11", "max_cpc_limit": 0.4}]})
        op = ads.requests[0]["mutate_operations"][0]["campaign_operation"]
        self.assertEqual(op["update_mask"], {"paths": ["target_spend.cpc_bid_ceiling_micros"]})

    def test_a_max_cpc_limit_on_another_strategy_is_refused_not_dropped(self):
        with self.assertRaisesRegex(ValueError, "bids with Manual CPC, which has no max CPC limit"):
            _call(manage_campaigns, _state("MANUAL_CPC"), items=[{"campaign_id": "11", "max_cpc_limit": 0.4}])

    def test_a_target_that_does_not_fit_the_new_strategy_is_refused_not_dropped(self):
        with self.assertRaisesRegex(ValueError, "MANUAL_CPC has no target CPA"):
            _call(manage_campaigns, _state("TARGET_SPEND"),
                  items=[{"campaign_id": "11", "bidding_strategy": "MANUAL_CPC", "target_cpa": 30}])

    def test_a_strategy_switch_says_google_relearns(self):
        out = _call(manage_campaigns, _state("TARGET_SPEND"),
                    items=[{"campaign_id": "11", "bidding_strategy": "MANUAL_CPC"}])
        self.assertIn("relearn", " ".join(_warnings(out)))


class RecommendedBudgetTests(unittest.TestCase):
    def _apply(self, budget_values):
        state = _state()
        state[BUDGET] = ("campaign_budget", {"name": "Brand budget", **budget_values})
        rec = NS(resource_name=f"customers/{CID}/recommendations/9", type_=NS(name="CAMPAIGN_BUDGET"), campaign=CAMP,
                 campaign_budget=BUDGET, ad_group="", dismissed=False,
                 campaign_budget_recommendation=NS(recommended_budget_amount_micros=2_000_000))

        class Fake(FakeAds):
            def search(self, customer_id, query):
                if "FROM recommendation" in query:
                    return [NS(recommendation=rec)]
                return super().search(customer_id, query)

        return json.loads(manage_recommendations.call(_client(Fake(state)), {
            "customer_id": CID, "_account_currency": "USD", "operation": "APPLY", "items": [{"recommendation_id": "9"}]})[0].text)

    def test_a_total_budget_gets_a_new_total(self):
        out = self._apply({"amount_micros": 0, "total_amount_micros": 1_000_000, "period": "CUSTOM_PERIOD"})
        self.assertEqual(out["change_items"][0]["field_readable"], "total budget (whole run)")


class GoogleRefusalsNameTheFixTests(unittest.TestCase):
    def test_a_refusal_google_explains_gets_the_next_step(self):
        from google.ads.googleads.v26.errors.types.criterion_error import CriterionErrorEnum
        from google.ads.googleads.v26.errors.types.errors import ErrorCode, GoogleAdsError, GoogleAdsFailure

        error = GoogleAdsError(
            message="This operation is only allowed after you confirm if this campaign has European Union political ads.",
            error_code=ErrorCode(criterion_error=CriterionErrorEnum.CriterionError.MISSING_EU_POLITICAL_ADVERTISING_SELF_DECLARATION),
        )
        message = _errors.google_ads_error_message(NS(failure=GoogleAdsFailure(errors=[error]), request_id="r1"))
        self.assertIn("European Union political ads", message)
        self.assertIn("eu_political_ads", message)

    def test_not_allowlisted_message(self):
        from google.ads.googleads.v26.errors.types.budget_network_setting_error import BudgetNetworkSettingErrorEnum
        from google.ads.googleads.v26.errors.types.errors import ErrorCode, GoogleAdsError, GoogleAdsFailure

        error = GoogleAdsError(message="Customer not allowlisted.", error_code=ErrorCode(
            budget_network_setting_error=BudgetNetworkSettingErrorEnum.BudgetNetworkSettingError.CUSTOMER_NOT_ALLOWLISTED))
        message = _errors.google_ads_error_message(NS(failure=GoogleAdsFailure(errors=[error]), request_id=None))
        self.assertIn("This account can only change channel prioritization in the Google Ads console.", message)

    def test_an_error_newer_than_the_api_version_names_the_field_it_hit(self):
        from google.ads.googleads.v26.errors.types.errors import (
            ErrorCode, ErrorLocation, GoogleAdsError, GoogleAdsFailure)
        from google.ads.googleads.v26.errors.types.request_error import RequestErrorEnum

        path = [ErrorLocation.FieldPathElement(field_name="operations", index=0),
                ErrorLocation.FieldPathElement(field_name="update"),
                ErrorLocation.FieldPathElement(field_name="bidding_strategy")]
        error = GoogleAdsError(message="The error code is not in this version.",
                               error_code=ErrorCode(request_error=RequestErrorEnum.RequestError.UNKNOWN),
                               location=ErrorLocation(field_path_elements=path))
        message = _errors.google_ads_error_message(NS(failure=GoogleAdsFailure(errors=[error]), request_id=None))
        self.assertIn("bidding_strategy", message)
        self.assertIn("newer", message)

    def test_an_unknown_refusal_is_left_as_google_wrote_it(self):
        message = _errors.google_ads_error_message(NS(failure=NS(errors=[NS(message="Too low.")]), request_id=None))
        self.assertEqual(message, "Google Ads API error: Too low.")


if __name__ == "__main__":
    unittest.main()


class BiddingReadsTests(unittest.TestCase):
    def test_an_ad_group_that_is_not_found_reads_no_campaign(self):
        ads = FakeAds({})
        ads.search = lambda customer_id, query: [] if "FROM ad_group" in query else self.fail(f"queried: {query}")
        self.assertEqual(_area.bidding_of(_client(ads), CID, ad_group=AG), ("", 0))

    def test_one_campaign_is_read_once_per_call(self):
        ads = FakeAds(_state("TARGET_SPEND"))
        queries = []
        search = ads.search
        ads.search = lambda customer_id, query: queries.append(query) or search(customer_id, query)
        manage_ad_groups.call(_client(ads), {"customer_id": CID, "_account_currency": "USD", "validate_only": True,
                                             "items": [{"ad_group_id": "5", "cpc_bid": 1.5}, {"ad_group_id": "5", "status": "PAUSED"},
                                                       {"ad_group_id": "5", "cpc_bid": 1.6}]})
        self.assertEqual(sum("FROM campaign " in q for q in queries), 1)


class ItemStateTests(unittest.TestCase):
    """Every answer carries Google's own state of the items it touches (and of what a new item goes into): status,
    primary_status and its reasons, so the caller can act on how things stand, not just on what was asked."""

    def _ads(self, ad_group_status="ENABLED", ad_group_serving="ELIGIBLE", reasons=()):
        from tests.test_area_adgroups_ads_keywords import KeywordFake, _state as kw_state
        state = kw_state()
        state["customers/6584437513/adGroups/7"][1].update(
            {"status": ad_group_status, "primary_status": ad_group_serving, "primary_status_reasons": list(reasons)})
        state["customers/6584437513/adGroupCriteria/7~555"][1].update(
            {"status": "PAUSED", "primary_status": "PAUSED", "primary_status_reasons": ["AD_GROUP_CRITERION_PAUSED"]})
        return KeywordFake(state)

    def test_adding_a_keyword_that_is_there_but_paused_says_so_with_its_id(self):
        out = _call(manage_keywords, None, operation="CREATE",
                    items=[{"ad_group_id": "7", "text": "Wool Rugs", "match_type": "PHRASE"}], _ads=self._ads())
        self.assertEqual(out["status"], "NOTHING_TO_DO")
        skip = out["skipped"][0]
        self.assertEqual(skip["criterion_id"], "555")
        self.assertEqual(skip["state"]["status"], "PAUSED")
        self.assertEqual(skip["state"]["primary_status_reasons"], ["AD_GROUP_CRITERION_PAUSED"])

    def test_a_preview_carries_the_state_of_the_item_it_changes(self):
        out = _call(manage_keywords, None, items=[{"ad_group_id": "7", "criterion_id": "555", "cpc_bid": 1.0}],
                    _ads=self._ads())
        self.assertEqual(out["state"]["customers/6584437513/adGroupCriteria/7~555"]["primary_status"], "PAUSED")

    def test_a_new_keyword_in_a_paused_ad_group_warns_it_will_not_run(self):
        out = _call(manage_keywords, None, operation="CREATE",
                    items=[{"ad_group_id": "7", "text": "jute rugs", "match_type": "EXACT"}],
                    _ads=self._ads("PAUSED", "PAUSED", ["AD_GROUP_PAUSED"]))
        self.assertEqual(out["state"]["customers/6584437513/adGroups/7"]["primary_status"], "PAUSED")
        self.assertIn("ad group isn't running (ad group paused)", " ".join(_warnings(out)))

    def test_a_new_keyword_in_a_running_ad_group_has_no_such_warning(self):
        out = _call(manage_keywords, None, operation="CREATE",
                    items=[{"ad_group_id": "7", "text": "jute rugs", "match_type": "EXACT"}], _ads=self._ads())
        self.assertEqual(_warnings(out), [])

    def test_a_failed_state_read_never_blocks_the_change(self):
        ads = self._ads()
        search = ads.search
        ads.search = lambda customer_id, query: (_ for _ in ()).throw(RuntimeError("boom")) if "primary_status" in query else search(customer_id, query)
        out = _call(manage_keywords, None, items=[{"ad_group_id": "7", "criterion_id": "555", "cpc_bid": 1.0}], _ads=ads)
        self.assertEqual(out["status"], "PROPOSED")
        self.assertEqual(out["state"], {})
