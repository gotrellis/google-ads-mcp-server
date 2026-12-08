"""manage_campaigns and manage_budgets on the shared engine.

Run with: ``uv run python -m unittest tests.test_area_campaigns``
"""

from __future__ import annotations

import json
import re
import unittest

from google_ads_mcp.tools import manage_budgets, manage_campaigns
from tests.test_engine import CID, FakeAds, _client, _row

CAMP = f"customers/{CID}/campaigns/11"
CAMP2 = f"customers/{CID}/campaigns/12"
BUDGET = f"customers/{CID}/campaignBudgets/22"


class SharedFake(FakeAds):
    """Also answers 'campaigns on this budget' queries."""

    def search(self, customer_id, query):
        m = re.search(r"campaign\.campaign_budget = '([^']+)'", query)
        if m:
            return [
                _row("campaign", rn, values)
                for rn, (res, values) in self.state.items()
                if res == "campaign" and values.get("campaign_budget") == m.group(1)
            ]
        return super().search(customer_id, query)


def _state(**extra):
    return {
        CAMP: ("campaign", {"name": "Custom Runners", "status": "ENABLED", "campaign_budget": BUDGET,
                            "bidding_strategy_type": "MAXIMIZE_CONVERSIONS", "maximize_conversions.target_cpa_micros": 40_000_000,
                            "bidding_strategy": ""}),
        BUDGET: ("campaign_budget", {"name": "Runners budget", "amount_micros": 15_000_000}),
        **extra,
    }


def _call(tool, ads, **args):
    out = tool.call(_client(ads), {"customer_id": CID, "_account_currency": "USD", **args})
    return json.loads(out[0].text)


class ManageCampaignsTests(unittest.TestCase):
    def test_pause_shows_current_and_new_status_by_name(self):
        out = _call(manage_campaigns, SharedFake(_state()), items=[{"campaign_id": "11", "status": "PAUSED"}])
        line = out["change_items"][0]
        self.assertEqual((line["primary_key_readable"], line["field_readable"], line["original_value_readable"], line["value_readable"]),
                         ("Custom Runners", "status", "ENABLED", "PAUSED"))

    def test_target_cpa_uses_the_campaigns_own_strategy_field_in_currency(self):
        ads = SharedFake(_state())
        out = _call(manage_campaigns, ads, items=[{"campaign_id": "11", "target_cpa": 45}])
        op = ads.requests[0]["mutate_operations"][0]["campaign_operation"]
        self.assertEqual(op["update_mask"], {"paths": ["maximize_conversions.target_cpa_micros"]})
        self.assertEqual(out["change_items"][0]["original_value_readable"], "40.00 USD")

    def test_a_strategy_switch_that_would_drop_the_target_is_refused(self):
        with self.assertRaisesRegex(ValueError, "target CPA"):
            _call(manage_campaigns, SharedFake(_state()), items=[{"campaign_id": "11", "bidding_strategy": "TARGET_SPEND"}])

    def test_dates_and_networks_and_budget_link(self):
        ads = SharedFake(_state())
        _call(manage_campaigns, ads, items=[{"campaign_id": "11", "end_date": "2027-01-31", "search_partners": False,
                                              "campaign_budget_id": "33"}])
        paths = ads.requests[0]["mutate_operations"][0]["campaign_operation"]["update_mask"]["paths"]
        self.assertEqual(sorted(paths), ["campaign_budget", "end_date_time", "network_settings.target_search_network"])

    def test_eu_political_ads_declaration(self):
        ads = SharedFake(_state())
        out = _call(manage_campaigns, ads, items=[{"campaign_id": "11", "eu_political_ads": False}])
        op = ads.requests[0]["mutate_operations"][0]["campaign_operation"]
        self.assertEqual(op["update"]["contains_eu_political_advertising"], "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING")
        self.assertEqual(out["change_items"][0]["field_readable"], "EU political ads declaration")

    def test_unknown_status_refused(self):
        with self.assertRaisesRegex(ValueError, "status"):
            _call(manage_campaigns, SharedFake(_state()), items=[{"campaign_id": "11", "status": "REMOVED"}])

    def test_nothing_to_change_refused(self):
        with self.assertRaisesRegex(ValueError, "nothing to change"):
            _call(manage_campaigns, SharedFake(_state()), items=[{"campaign_id": "11"}])


class ManageBudgetsTests(unittest.TestCase):
    def test_a_campaign_resolves_to_its_budget_and_amount_is_in_currency(self):
        ads = SharedFake(_state())
        out = _call(manage_budgets, ads, items=[{"campaign_id": "11", "amount": 18}])
        op = ads.requests[0]["mutate_operations"][0]["campaign_budget_operation"]
        self.assertEqual(op["update"], {"resource_name": BUDGET, "amount_micros": 18_000_000})
        self.assertEqual(out["change_items"][0]["value_readable"], "18.00 USD")
        self.assertEqual(out["change_items"][0]["warnings"], [])

    def test_a_total_budget_changes_its_total_and_says_so(self):
        ads = SharedFake(_state(**{BUDGET: ("campaign_budget", {"name": "Runners budget", "amount_micros": 0,
                                                                "total_amount_micros": 500_000,
                                                                "period": "CUSTOM_PERIOD"})}))
        out = _call(manage_budgets, ads, items=[{"campaign_id": "11", "amount": 2}])
        op = ads.requests[0]["mutate_operations"][0]["campaign_budget_operation"]
        self.assertEqual(op["update"], {"resource_name": BUDGET, "total_amount_micros": 2_000_000})
        line = out["change_items"][0]
        self.assertEqual(line["field_readable"], "total budget (whole run)")
        self.assertEqual((line["original_value_readable"], line["value_readable"]), ("0.50 USD", "2.00 USD"))

    def test_a_daily_budget_says_daily(self):
        out = _call(manage_budgets, SharedFake(_state()), items=[{"campaign_id": "11", "amount": 18}])
        self.assertEqual(out["change_items"][0]["field_readable"], "daily budget")

    def test_a_shared_budget_names_every_campaign_on_it(self):
        ads = SharedFake(_state(**{CAMP2: ("campaign", {"name": "Brand", "status": "ENABLED", "campaign_budget": BUDGET}),
                                   BUDGET: ("campaign_budget", {"name": "Runners budget", "amount_micros": 15_000_000, "reference_count": 2})}))
        out = _call(manage_budgets, ads, items=[{"budget_id": "22", "amount": 18}])
        self.assertIn("Brand", out["change_items"][0]["warnings"][0])
        self.assertIn("Custom Runners", out["change_items"][0]["warnings"][0])

    def test_create_a_shared_budget(self):
        ads = SharedFake(_state())
        out = _call(manage_budgets, ads, operation="CREATE", items=[{"name": "Q1 shared", "amount": 50}])
        op = ads.requests[0]["mutate_operations"][0]["campaign_budget_operation"]
        self.assertEqual(op["create"], {"name": "Q1 shared", "amount_micros": 50_000_000, "explicitly_shared": True})
        self.assertEqual(out["change_items"][0]["operation"], "CREATE")

    def test_a_zero_or_negative_amount_is_refused(self):
        with self.assertRaisesRegex(ValueError, "amount"):
            _call(manage_budgets, SharedFake(_state()), items=[{"campaign_id": "11", "amount": 0}])


if __name__ == "__main__":
    unittest.main()
