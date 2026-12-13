"""manage_recommendations: apply (proven types only, previewed from reads) and dismiss.

Run with: ``uv run python -m unittest tests.test_area_recommendations``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace as NS

from google_ads_mcp.tools import manage_recommendations
from tests.test_engine import CID, FakeAds

REC = f"customers/{CID}/recommendations/9"
CAMP = f"customers/{CID}/campaigns/11"
BUDGET = f"customers/{CID}/campaignBudgets/22"


class RecFake(FakeAds):
    def __init__(self, state, rec):
        super().__init__(state)
        self.rec = rec

    def search(self, customer_id, query):
        if "FROM recommendation" in query:
            return [NS(recommendation=self.rec)]
        return super().search(customer_id, query)


class RecService:
    def __init__(self):
        self.applied, self.dismissed = [], []

    def apply_recommendation(self, request):
        self.applied.append(request)
        return NS(results=[NS(resource_name=REC)], partial_failure_error=None)

    def dismiss_recommendation(self, request):
        self.dismissed.append(request)
        return NS(results=[NS(resource_name=REC)], partial_failure_error=None)


def _client(ads, recs):
    return NS(get_service=lambda name: recs if name == "RecommendationService" else ads)


def _state():
    return {
        CAMP: ("campaign", {"name": "Brand", "bidding_strategy_type": "MAXIMIZE_CONVERSIONS",
                            "maximize_conversions.target_cpa_micros": 80_000_000, "campaign_budget": BUDGET, "bidding_strategy": ""}),
        BUDGET: ("campaign_budget", {"name": "Brand budget", "amount_micros": 40_000_000}),
    }


def _rec(kind, **blocks):
    return NS(resource_name=REC, type_=NS(name=kind), campaign=CAMP, campaign_budget=BUDGET, ad_group="", dismissed=False, **blocks)


def _call(ads, recs, **args):
    return json.loads(manage_recommendations.call(_client(ads, recs), {"customer_id": CID, "_account_currency": "USD", **args})[0].text)


class RecommendationTests(unittest.TestCase):
    def test_set_target_cpa_previews_target_and_budget_and_applies_exactly_those(self):
        rec = _rec("SET_TARGET_CPA", set_target_cpa_recommendation=NS(
            recommended_target_cpa_micros=87_000_000,
            campaign_budget=NS(current_amount_micros=40_000_000, recommended_new_amount_micros=52_000_000)))
        ads, recs = RecFake(_state(), rec), RecService()
        out = _call(ads, recs, operation="APPLY", items=[{"recommendation_id": "9"}])
        lines = [(l["field_readable"], l["original_value_readable"], l["value_readable"]) for l in out["change_items"]]
        self.assertEqual(lines, [("Target CPA", "80.00 USD", "87.00 USD"), ("daily budget", "40.00 USD", "52.00 USD")])
        self.assertEqual(recs.applied, [])
        recs_apply = RecService()

        def apply(request):
            recs_apply.applied.append(request)
            ads.state[CAMP][1]["maximize_conversions.target_cpa_micros"] = 87_000_000
            ads.state[BUDGET][1]["amount_micros"] = 52_000_000
            return NS(results=[NS(resource_name=REC)], partial_failure_error=None)

        recs_apply.apply_recommendation = apply
        done = _call(ads, recs_apply, operation="APPLY", items=[{"recommendation_id": "9"}], validate_only=False, checksum=out["checksum"])
        self.assertEqual(done["status"], "APPLIED")
        self.assertEqual(recs_apply.applied[0]["operations"][0],
                         {"resource_name": REC, "set_target_cpa": {"target_cpa_micros": 87_000_000, "campaign_budget_amount_micros": 52_000_000}})

    def test_a_target_on_a_portfolio_points_at_manage_bid_strategies(self):
        port = f"customers/{CID}/biddingStrategies/5"
        state = _state()
        state[CAMP][1]["bidding_strategy"] = port
        state[port] = ("bidding_strategy", {"name": "Brand portfolio"})
        rec = _rec("SET_TARGET_CPA", set_target_cpa_recommendation=NS(
            recommended_target_cpa_micros=87_000_000, campaign_budget=NS(current_amount_micros=0, recommended_new_amount_micros=0)))
        with self.assertRaisesRegex(ValueError, 'portfolio bid strategy "Brand portfolio".*manage_bid_strategies'):
            _call(RecFake(state, rec), RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])

    def test_an_unproven_type_is_refused(self):
        rec = _rec("SITELINK_ASSET")
        with self.assertRaisesRegex(ValueError, "not shown in full"):
            _call(RecFake(_state(), rec), RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])

    def test_a_multiplier_is_previewed_as_the_new_target(self):
        state = _state()
        state[CAMP][1].update({"bidding_strategy_type": "MAXIMIZE_CONVERSION_VALUE", "maximize_conversion_value.target_roas": 3.5})
        rec = _rec("LOWER_TARGET_ROAS", lower_target_roas_recommendation=NS(target_adjustment=NS(recommended_target_multiplier=0.8)))
        out = _call(RecFake(state, rec), RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        self.assertEqual([(l["original_value_readable"], l["value_readable"]) for l in out["change_items"]], [("350%", "280%")])

    def test_googles_opaque_ids_and_resource_names_are_accepted(self):
        self.assertEqual(manage_recommendations._resource(CID, "AbC-12_x~9"), f"customers/{CID}/recommendations/AbC-12_x~9")
        self.assertEqual(manage_recommendations._resource(CID, REC), REC)
        with self.assertRaisesRegex(ValueError, "recommendation_id"):
            manage_recommendations._resource(CID, "x' OR 1=1")

    def test_dismiss_any_type(self):
        rec = _rec("SITELINK_ASSET")
        out = _call(RecFake({REC: ("recommendation", {"dismissed": False})}, rec), RecService(), operation="DISMISS",
                    items=[{"recommendation_id": "9"}])
        self.assertEqual([(l["field_readable"], l["value_readable"]) for l in out["change_items"]], [("dismissed", "True")])


if __name__ == "__main__":
    unittest.main()
