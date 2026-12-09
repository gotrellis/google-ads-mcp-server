"""manage_ad_groups, manage_ads and manage_keywords on the shared engine.

Run with: ``uv run python -m unittest tests.test_area_adgroups_ads_keywords``
"""

from __future__ import annotations

import json
import re
import unittest

from google_ads_mcp.tools import manage_ad_groups, manage_ads, manage_keywords
from tests.test_engine import CID, FakeAds, _client, _row

AG = f"customers/{CID}/adGroups/7"
AGAD = f"customers/{CID}/adGroupAds/7~99"
AD = f"customers/{CID}/ads/99"
KW = f"customers/{CID}/adGroupCriteria/7~555"


class KeywordFake(FakeAds):
    """Also answers 'keywords in this ad group' queries."""

    def search(self, customer_id, query):
        m = re.search(r"ad_group_criterion\.ad_group = '([^']+)'", query)
        if m:
            return [
                _row("ad_group_criterion", rn, values)
                for rn, (res, values) in self.state.items()
                if res == "ad_group_criterion" and values.get("ad_group") == m.group(1)
            ]
        return super().search(customer_id, query)


def _state():
    return {
        AG: ("ad_group", {"name": "Runners", "status": "ENABLED", "cpc_bid_micros": 1_200_000}),
        AGAD: ("ad_group_ad", {"status": "ENABLED", "ad.name": ""}),
        AD: ("ad", {"name": "", "responsive_search_ad.headlines": [{"text": "Old 1"}, {"text": "Old 2"}, {"text": "Old 3"}],
                    "final_urls": ["https://a.com"]}),
        KW: ("ad_group_criterion", {"ad_group": AG, "status": "ENABLED", "cpc_bid_micros": 900_000,
                                    "keyword.text": "wool rugs", "keyword.match_type": "PHRASE"}),
    }


def _call(tool, ads, **args):
    out = tool.call(_client(ads), {"customer_id": CID, "_account_currency": "USD", **args})
    return json.loads(out[0].text)


def _op(ads, kind):
    return ads.requests[0]["mutate_operations"][0][kind]


class AdGroupTests(unittest.TestCase):
    def test_status_name_and_default_bid(self):
        ads = KeywordFake(_state())
        out = _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "status": "PAUSED", "cpc_bid": 1.5}])
        self.assertEqual(sorted(_op(ads, "ad_group_operation")["update_mask"]["paths"]), ["cpc_bid_micros", "status"])
        self.assertIn(("default max CPC", "1.20 USD", "1.50 USD"),
                      [(l["field_readable"], l["original_value_readable"], l["value_readable"]) for l in out["change_items"]])


class AdTests(unittest.TestCase):
    def test_new_headlines_update_the_ad_in_place(self):
        ads = KeywordFake(_state())
        out = _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "99", "headlines": ["New 1", "New 2", "New 3"]}])
        op = _op(ads, "ad_operation")
        self.assertEqual(op["update_mask"], {"paths": ["responsive_search_ad.headlines"]})
        self.assertEqual(op["update"]["responsive_search_ad"]["headlines"], [{"text": "New 1"}, {"text": "New 2"}, {"text": "New 3"}])
        self.assertIn("Replaces all", out["change_items"][0]["warnings"][0])

    def test_status_goes_to_the_ad_group_ad(self):
        ads = KeywordFake(_state())
        _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "99", "status": "PAUSED"}])
        self.assertEqual(_op(ads, "ad_group_ad_operation")["update"], {"resource_name": AGAD, "status": "PAUSED"})

    def test_headline_limits(self):
        with self.assertRaisesRegex(ValueError, "30 characters"):
            _call(manage_ads, KeywordFake(_state()), items=[{"ad_group_id": "7", "ad_id": "99", "headlines": ["x" * 31, "b", "c"]}])
        with self.assertRaisesRegex(ValueError, "3 to 15"):
            _call(manage_ads, KeywordFake(_state()), items=[{"ad_group_id": "7", "ad_id": "99", "headlines": ["a"]}])

    def test_create_a_responsive_search_ad_paused_by_default(self):
        ads = KeywordFake(_state())
        out = _call(manage_ads, ads, operation="CREATE", items=[{"ad_group_id": "7", "headlines": ["A", "B", "C"],
                                                                  "descriptions": ["D one", "D two"], "final_urls": ["https://a.com"]}])
        create = _op(ads, "ad_group_ad_operation")["create"]
        self.assertEqual(create["status"], "PAUSED")
        self.assertEqual(create["ad"]["responsive_search_ad"]["descriptions"], [{"text": "D one"}, {"text": "D two"}])
        self.assertIn("paused", " ".join(out["change_items"][0]["warnings"]))


class KeywordTests(unittest.TestCase):
    def test_add_skips_a_keyword_already_there(self):
        ads = KeywordFake(_state())
        out = _call(manage_keywords, ads, operation="CREATE", items=[
            {"ad_group_id": "7", "text": "Wool Rugs", "match_type": "PHRASE"},
            {"ad_group_id": "7", "text": "washable rugs", "match_type": "EXACT", "cpc_bid": 1.1},
        ])
        creates = [op["ad_group_criterion_operation"]["create"] for op in ads.requests[0]["mutate_operations"]]
        self.assertEqual([c["keyword"] for c in creates], [{"text": "washable rugs", "match_type": "EXACT"}])
        self.assertEqual(creates[0]["cpc_bid_micros"], 1_100_000)
        self.assertEqual(out["skipped"], [{"ad_group_id": "7", "text": "Wool Rugs", "match_type": "PHRASE", "reason": "already in the ad group",
                                           "criterion_id": "555", "item_key": KW,
                                           "state": {"status": "ENABLED", "primary_status": None, "primary_status_reasons": None}}])

    def test_text_or_match_type_cannot_change_in_place(self):
        with self.assertRaisesRegex(ValueError, "add the new keyword"):
            _call(manage_keywords, KeywordFake(_state()), items=[{"ad_group_id": "7", "criterion_id": "555", "match_type": "EXACT"}])

    def test_bid_and_status_update_by_keyword_text_name(self):
        ads = KeywordFake(_state())
        out = _call(manage_keywords, ads, items=[{"ad_group_id": "7", "criterion_id": "555", "cpc_bid": 1.0}])
        self.assertEqual(out["change_items"][0]["primary_key_readable"], "wool rugs")
        self.assertEqual(out["change_items"][0]["original_value_readable"], "0.90 USD")

    def test_remove_warns_it_cannot_be_undone(self):
        ads = KeywordFake(_state())
        out = _call(manage_keywords, ads, operation="REMOVE", items=[{"ad_group_id": "7", "criterion_id": "555"}])
        self.assertEqual(_op(ads, "ad_group_criterion_operation"), {"remove": KW})
        self.assertIn("can't be undone", out["change_items"][0]["warnings"][0])


if __name__ == "__main__":
    unittest.main()
