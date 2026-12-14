"""manage_bid_strategies: portfolio strategies, moving campaigns on and off, seasonality adjustments, data exclusions.

Run with: ``uv run python -m unittest tests.test_manage_bid_strategies``
"""

from __future__ import annotations

import json
import re
import unittest

from google_ads_mcp.tools import manage_bid_strategies
from tests.test_engine import CID, FakeAds, _client, _row

CAMP = f"customers/{CID}/campaigns/11"
CAMP2 = f"customers/{CID}/campaigns/12"
PORT = f"customers/{CID}/biddingStrategies/5"


class Fake(FakeAds):
    """Also answers 'campaigns on this portfolio'."""

    def search(self, customer_id, query):
        m = re.search(r"campaign\.bidding_strategy = '([^']+)'", query)
        if m:
            return [_row("campaign", rn, v) for rn, (res, v) in self.state.items() if res == "campaign" and v.get("bidding_strategy") == m.group(1)]
        return super().search(customer_id, query)


def _state(**extra):
    return {
        CAMP: ("campaign", {"name": "Brand", "advertising_channel_type": "SEARCH", "bidding_strategy_type": "TARGET_ROAS",
                            "bidding_strategy": PORT}),
        CAMP2: ("campaign", {"name": "Shoes", "advertising_channel_type": "SEARCH", "bidding_strategy_type": "TARGET_ROAS",
                             "bidding_strategy": PORT}),
        PORT: ("bidding_strategy", {"name": "Brand ROAS", "type_": "TARGET_ROAS", "target_roas.target_roas": 3.0,
                                    "target_roas.cpc_bid_ceiling_micros": 0, "target_roas.cpc_bid_floor_micros": 0,
                                    "target_roas.target_roas_tolerance_percent_millis": 0}),
        **extra,
    }


def _call(ads, **args):
    out = manage_bid_strategies.call(_client(ads), {"customer_id": CID, "_account_currency": "USD", **args})
    return json.loads(out[0].text)


def _op(ads, kind):
    return ads.requests[0]["mutate_operations"][0][kind]


class PortfolioTests(unittest.TestCase):
    def test_create_target_roas_portfolio_percent(self):
        ads = Fake({})
        out = _call(ads, operation="ADD", items=[{"kind": "PORTFOLIO", "name": "Shoes ROAS", "bidding_strategy": "TARGET_ROAS",
                                                  "target_roas": 400, "min_cpc_limit": 0.2, "max_cpc_limit": 3}])
        create = _op(ads, "bidding_strategy_operation")["create"]
        self.assertEqual(create["target_roas"], {"target_roas": 4.0, "cpc_bid_floor_micros": 200_000, "cpc_bid_ceiling_micros": 3_000_000})
        lines = {line["field_readable"]: line["value_readable"] for line in out["change_items"]}
        self.assertEqual(lines["Target ROAS"], "400%")
        self.assertEqual(lines["Lowest CPC bid"], "0.20 USD")

    def test_a_ratio_target_roas_is_refused(self):
        with self.assertRaisesRegex(ValueError, "Target ROAS is a percent"):
            _call(Fake({}), operation="ADD", items=[{"kind": "PORTFOLIO", "name": "x", "bidding_strategy": "TARGET_ROAS", "target_roas": 4}])

    def test_limits_only_where_google_allows_them(self):
        with self.assertRaisesRegex(ValueError, "CPC bid floor and ceiling"):
            _call(Fake({}), operation="ADD", items=[{"kind": "PORTFOLIO", "name": "x", "bidding_strategy": "TARGET_SPEND", "min_cpc_limit": 1}])

    def test_change_portfolio_target_lists_its_campaigns(self):
        ads = Fake(_state())
        out = _call(ads, operation="UPDATE", items=[{"kind": "PORTFOLIO", "strategy_id": "5", "target_roas": 350}])
        self.assertEqual(_op(ads, "bidding_strategy_operation")["update"]["target_roas"], {"target_roas": 3.5})
        line = out["change_items"][0]
        self.assertEqual((line["primary_key_readable"], line["original_value_readable"], line["value_readable"]), ("Brand ROAS", "300%", "350%"))
        self.assertIn("Brand, Shoes", line["warnings"][0])

    def test_remove_refused_while_campaigns_use_it(self):
        with self.assertRaisesRegex(ValueError, "Brand, Shoes"):
            _call(Fake(_state()), operation="REMOVE", items=[{"kind": "PORTFOLIO", "strategy_id": "5"}])

    def test_move_campaign_onto_portfolio(self):
        state = _state()
        state[CAMP][1].update(bidding_strategy="", bidding_strategy_type="MAXIMIZE_CONVERSIONS")
        ads = Fake(state)
        out = _call(ads, operation="ATTACH", items=[{"kind": "PORTFOLIO", "campaign_id": "11", "strategy_id": "5"}])
        self.assertEqual(_op(ads, "campaign_operation")["update"]["bidding_strategy"], PORT)
        line = out["change_items"][0]
        self.assertEqual((line["field_readable"], line["original_value_readable"], line["value_readable"]),
                         ("Portfolio bid strategy", "its own Maximize conversions", "Brand ROAS"))
        self.assertIn("Already on it: Shoes", line["warnings"][1])

    def test_attach_refuses_a_portfolio_the_campaign_type_cant_use(self):
        state = _state()
        state[CAMP][1].update(bidding_strategy="", bidding_strategy_type="MAXIMIZE_CONVERSIONS", advertising_channel_type="VIDEO")
        with self.assertRaisesRegex(ValueError, '"Brand ROAS" is a Target ROAS portfolio, which a video campaign can\'t use; '
                                                "choose a portfolio of Maximize conversions, Target CPA"):
            _call(Fake(state), operation="ATTACH", items=[{"kind": "PORTFOLIO", "campaign_id": "11", "strategy_id": "5"}])
        state[CAMP][1]["advertising_channel_type"] = "SHOPPING"  # Shopping takes Target ROAS
        _call(Fake(state), operation="ATTACH", items=[{"kind": "PORTFOLIO", "campaign_id": "11", "strategy_id": "5"}])

    def test_detach_needs_a_strategy_of_its_own(self):
        with self.assertRaisesRegex(ValueError, "needs a strategy of its own"):
            _call(Fake(_state()), operation="DETACH", items=[{"kind": "PORTFOLIO", "campaign_id": "11"}])

    def test_detach_moves_campaign_to_its_own_strategy(self):
        ads = Fake(_state())
        out = _call(ads, operation="DETACH", items=[{"kind": "PORTFOLIO", "campaign_id": "11", "bidding_strategy": "MAXIMIZE_CONVERSIONS", "target_cpa": 30}])
        self.assertEqual(_op(ads, "campaign_operation")["update"]["maximize_conversions"], {"target_cpa_micros": 30_000_000})
        self.assertTrue(any(line["field_readable"] == "Portfolio bid strategy" and line["original_value_readable"] == "Brand ROAS"
                            and line["value_readable"] == "not set" for line in out["change_items"]))
        self.assertIn("1 other campaign stay on it", out["change_items"][0]["warnings"][0])


class EventTests(unittest.TestCase):
    def test_seasonality_for_black_friday(self):
        ads = Fake(_state())
        out = _call(ads, operation="ADD", items=[{"kind": "SEASONALITY", "name": "Black Friday", "start": "2026-11-27", "end": "2026-11-30",
                                                  "conversion_rate_change": 30, "devices": ["MOBILE"], "campaign_ids": ["11"]}])
        create = _op(ads, "bidding_seasonality_adjustment_operation")["create"]
        self.assertEqual((create["scope"], create["conversion_rate_modifier"], create["devices"], create["campaigns"]),
                         ("CAMPAIGN", 1.3, ["MOBILE"], [CAMP]))
        self.assertEqual((create["start_date_time"], create["end_date_time"]), ("2026-11-27 00:00:00", "2026-12-01 00:00:00"))
        lines = {line["field_readable"]: line["value_readable"] for line in out["change_items"]}
        self.assertEqual((lines["conversion rate change"], lines["campaigns"], lines["devices"]), ("+30%", "Brand", "Mobile"))

    def test_seasonality_over_14_days_refused(self):
        with self.assertRaisesRegex(ValueError, "14 days"):
            _call(Fake({}), operation="ADD", items=[{"kind": "SEASONALITY", "name": "x", "start": "2026-11-01", "end": "2026-11-20",
                                                     "conversion_rate_change": 10, "channels": ["SEARCH"]}])

    def test_performance_max_channel_points_at_campaign_ids(self):
        # v26: "The supported advertising channel types are DISPLAY, SEARCH and SHOPPING" (seasonality and exclusions)
        with self.assertRaisesRegex(ValueError, "For Performance Max or other campaigns, give their campaign_ids"):
            _call(Fake({}), operation="ADD", items=[{"kind": "SEASONALITY", "name": "x", "start": "2026-11-01", "end": "2026-11-02",
                                                     "conversion_rate_change": 10, "channels": ["PERFORMANCE_MAX"]}])

    def test_data_exclusion(self):
        ads = Fake({})
        _call(ads, operation="ADD", items=[{"kind": "DATA_EXCLUSION", "name": "Tracking outage", "start": "2026-12-01 08:00",
                                            "end": "2026-12-03 08:00", "channels": ["SEARCH", "SHOPPING"]}])
        create = _op(ads, "bidding_data_exclusion_operation")["create"]
        self.assertEqual((create["scope"], create["advertising_channel_types"]), ("CHANNEL", ["SEARCH", "SHOPPING"]))
        self.assertNotIn("conversion_rate_modifier", create)

    def test_scope_is_required_and_exclusive(self):
        with self.assertRaisesRegex(ValueError, "not both and not neither"):
            _call(Fake({}), operation="ADD", items=[{"kind": "DATA_EXCLUSION", "name": "x", "start": "2026-12-01", "end": "2026-12-02"}])

    def test_remove_a_seasonality_adjustment(self):
        rn = f"customers/{CID}/biddingSeasonalityAdjustments/7"
        ads = Fake({rn: ("bidding_seasonality_adjustment", {"name": "Black Friday", "status": "ENABLED"})})
        out = _call(ads, operation="REMOVE", items=[{"kind": "SEASONALITY", "event_id": "7"}])
        self.assertEqual(_op(ads, "bidding_seasonality_adjustment_operation"), {"remove": rn})
        self.assertTrue(out["change_items"][0]["permanent"])

    def test_update_changes_the_modifier_only(self):
        rn = f"customers/{CID}/biddingSeasonalityAdjustments/7"
        ads = Fake({rn: ("bidding_seasonality_adjustment", {"name": "BF", "scope": "CAMPAIGN", "start_date_time": "2026-11-27 00:00:00",
                                                           "end_date_time": "2026-12-01 00:00:00", "conversion_rate_modifier": 1.3})})
        out = _call(ads, operation="UPDATE", items=[{"kind": "SEASONALITY", "event_id": "7", "conversion_rate_change": 50}])
        self.assertEqual(_op(ads, "bidding_seasonality_adjustment_operation")["update_mask"], {"paths": ["conversion_rate_modifier"]})
        line = out["change_items"][0]
        self.assertEqual((line["original_value_readable"], line["value_readable"]), ("+30%", "+50%"))


if __name__ == "__main__":
    unittest.main()
