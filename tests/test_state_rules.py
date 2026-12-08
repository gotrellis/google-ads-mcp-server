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
        CAMP: ("campaign", {"name": "Brand", "bidding_strategy_type": kind, "bidding_strategy": "",
                            "maximize_conversions.target_cpa_micros": 0, "maximize_conversion_value.target_roas": 0.0,
                            "target_spend.cpc_bid_ceiling_micros": 0, "target_cpa.target_cpa_micros": 0,
                            "target_roas.target_roas": 0.0, "campaign_budget": BUDGET, **campaign}),
        AG: ("ad_group", {"name": "Shoes", "campaign": CAMP, "cpc_bid_micros": 1_000_000}),
        KW: ("ad_group_criterion", {"keyword.text": "running shoes", "cpc_bid_micros": 1_000_000}),
        LOC: ("campaign_criterion", {"display_name": "Canada", "bid_modifier": 1.0}),
        BUDGET: ("campaign_budget", {"name": "Brand budget", "amount_micros": 40_000_000}),
    }


def _call(tool, state, **args):
    return json.loads(tool.call(_client(FakeAds(state)), {"customer_id": CID, "_account_currency": "USD", **args})[0].text)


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
        with self.assertRaisesRegex(ValueError, "max CPC limit is only for Maximize clicks"):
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
        from google.ads.googleads.v24.errors.types.criterion_error import CriterionErrorEnum
        from google.ads.googleads.v24.errors.types.errors import ErrorCode, GoogleAdsError, GoogleAdsFailure

        error = GoogleAdsError(
            message="This operation is only allowed after you confirm if this campaign has European Union political ads.",
            error_code=ErrorCode(criterion_error=CriterionErrorEnum.CriterionError.MISSING_EU_POLITICAL_ADVERTISING_SELF_DECLARATION),
        )
        message = _errors.google_ads_error_message(NS(failure=GoogleAdsFailure(errors=[error]), request_id="r1"))
        self.assertIn("European Union political ads", message)
        self.assertIn("eu_political_ads", message)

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
