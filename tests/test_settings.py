"""One definition per setting (``settings.py``): the launch and the change tools build a setting's fields the same way,
in the same units. Target ROAS is a percent everywhere (350 = 350%).

Run with: ``uv run python -m unittest tests.test_settings``

``tests/fixtures/launch_items_before.json`` is what the launch built before its builders moved here; regenerate it
only for an intended change of launch output: ``uv run python -c "import tests.test_settings as t; t.write_fixture()"``.
"""

from __future__ import annotations

import dataclasses
import json
import unittest
from pathlib import Path
from typing import Any

from google_ads_mcp import settings
from google_ads_mcp.launch import tree as launch_tree
from google_ads_mcp.tools._engine import _digest_bytes
from tests import test_launch_demand_gen as dg
from tests import test_launch_performance_max as pmax
from tests import test_launch_shopping as shopping
from tests import test_launch_tree as search

CID = search.CID
FIXTURE = Path(__file__).parent / "fixtures" / "launch_items_before.json"
URL_OPTIONS = {"tracking_template": "{lpurl}?src=qore", "final_url_suffix": "utm_source=google",
               "custom_parameters": [{"key": "season", "value": "winter"}]}
PRIORITIZATION = {"channel_prioritization": {"tier2": ["SEARCH_PARTNER", "GOOGLE_DISPLAY"], "caps": {"GOOGLE_DISPLAY": 12.5}}}


def _search_rich() -> dict[str, Any]:
    tree = search._tree(
        bidding_strategy="MAXIMIZE_CONVERSION_VALUE", target_cpa=None, target_roas=350, start_date="2027-01-05",
        end_date="2027-03-01", excluded_locations=["2124"], text_customization="OPTED_IN", final_url_expansion="OPTED_IN",
        radius_targets=[{"radius": 10, "latitude": 40.7, "longitude": -74.0},
                        {"radius": 5, "units": "MILES", "address": {"city_name": "Austin", "country_code": "US"}}],
        audiences=[{"user_list": "55", "bid_modifier": 1.1}, {"user_interest": "80432"}], audience_mode="OBSERVATION",
        brand_inclusions=["901"], brand_exclusions=["902"], negative_keywords=[{"text": "free", "match_type": "BROAD"}],
        ip_exclusions=["203.0.113.7"], url_exclusions=["example.com/careers"],
        ad_schedule=[{"day": "MONDAY", "start_hour": 8, "end_hour": 18, "bid_modifier": 1.2}],
        devices=[{"device": "MOBILE", "bid_modifier": 0.9}], term_exclusions=["cheap"],
        messaging_restrictions=["Never mention discounts"], excluded_account_assets=["SITELINK"],
        sitelinks=[{"link_text": "Sale", "final_urls": ["https://example.com/sale"], "description1": "Up to 50% off",
                    "description2": "This week only"}],
        callouts=["Free returns"], snippets=[{"header": "Brands", "values": ["Acme", "Zeta", "Nova"]}],
        delivery_method="ACCELERATED", **URL_OPTIONS, **PRIORITIZATION)
    tree["ad_groups"][0].update(
        default_bid=0.75, target_roas_override=420, target_cpa_override=9, ad_rotation="ROTATE_FOREVER",
        search_term_matching=False, audience_mode="TARGETING", excluded_account_assets=["CALLOUT"],
        audiences=[{"user_list": "56"}], demographics=[{"type": "AGE_RANGE", "value": "AGE_RANGE_65_UP"}],
        url_inclusions=["example.com/shoes"], locations_of_interest=["1023191"],
        negative_keywords=[{"text": "kids", "match_type": "PHRASE"}],
        keywords=[{"text": "running shoes", "match_type": "PHRASE", "cpc_bid": 1.1, "final_urls": ["https://example.com/r"]}],
        ads=[search._ad(headlines=[{"text": "Running shoes", "pin": "HEADLINE_1"}, "Free delivery", "Shop the sale"],
                        path1="shoes", path2="running")],
        **URL_OPTIONS)
    return tree


_AUTO_BID_GROUP = shopping._group(default_bid=None)


def trees() -> dict[str, tuple[str, dict[str, Any]]]:
    """Name -> (campaign type, tree): every type's fixture tree, and trees that reach each moved builder."""
    return {
        "search": ("SEARCH", search._tree()),
        "search_rich": ("SEARCH", _search_rich()),
        "search_total_budget": ("SEARCH", search._tree(budget_type="TOTAL", total_start_date="2027-01-05",
                                                       total_end_date="2027-02-05", budget_amount=900)),
        "search_target_spend": ("SEARCH", search._tree(bidding_strategy="TARGET_SPEND", target_cpa=None, max_cpc_limit=2)),
        "search_target_spend_plain": ("SEARCH", search._tree(bidding_strategy="TARGET_SPEND", target_cpa=None)),
        "search_conversion_value_plain": ("SEARCH", search._tree(bidding_strategy="MAXIMIZE_CONVERSION_VALUE", target_cpa=None)),
        "search_maximize_conversions_plain": ("SEARCH", search._tree(target_cpa=None)),
        "search_manual_cpc": ("SEARCH", search._tree(bidding_strategy="MANUAL_CPC", target_cpa=None)),
        "search_impression_share": ("SEARCH", search._tree(
            bidding_strategy="TARGET_IMPRESSION_SHARE", target_cpa=None, impression_share_location="TOP_OF_PAGE",
            impression_share_percent=65, impression_share_max_cpc=3)),
        "search_existing_campaign": ("SEARCH", {"campaign_id": "111", "ad_groups": search._tree()["ad_groups"]}),
        "performance_max": ("PERFORMANCE_MAX", pmax._tree()),
        "performance_max_rich": ("PERFORMANCE_MAX", pmax._tree(pmax._campaign(
            bidding_strategy="MAXIMIZE_CONVERSION_VALUE", target_roas=400, languages=["1000"],
            devices=[{"device": "TABLET"}], ad_schedule=[{"day": "FRIDAY", "start_hour": 9, "end_hour": 17}],
            **URL_OPTIONS, **PRIORITIZATION))),
        "shopping": ("SHOPPING", shopping._tree()),
        "shopping_target_roas": ("SHOPPING", shopping._tree(shopping._campaign(bidding_strategy="TARGET_ROAS", target_roas=500,
                                                                             **URL_OPTIONS), _AUTO_BID_GROUP)),
        "shopping_conversion_value": ("SHOPPING", shopping._tree(shopping._campaign(
            bidding_strategy="MAXIMIZE_CONVERSION_VALUE", target_roas=275), _AUTO_BID_GROUP)),
        "shopping_target_spend": ("SHOPPING", shopping._tree(shopping._campaign(bidding_strategy="TARGET_SPEND", max_cpc_limit=1.5),
                                                             _AUTO_BID_GROUP)),
        "demand_gen": ("DEMAND_GEN", dg._tree()),
        "demand_gen_target_cpa": ("DEMAND_GEN", dg._tree(dg._campaign(bidding_strategy="TARGET_CPA", target_cpa=7.5))),
        "demand_gen_target_cpc": ("DEMAND_GEN", dg._tree(dg._campaign(bidding_strategy="TARGET_CPC", target_cpc=0.4))),
        "demand_gen_audiences": ("DEMAND_GEN", dg._tree(None, dg._group(audiences=[
            {"user_list": "77"}, {"user_interest": "80432"}, {"custom_audience": "88"},
            {"user_list": "78", "bid_modifier": 1.2}]))),  # a Demand Gen audience takes no bid adjustment: dropped
        "demand_gen_target_roas": ("DEMAND_GEN", dg._tree(dg._campaign(
            bidding_strategy="TARGET_ROAS", target_roas=300, locations=["2840"],
            radius_targets=[{"radius": 3, "latitude": 51.5, "longitude": -0.1}], **URL_OPTIONS, **PRIORITIZATION),
            dg._group(demographics=[{"type": "GENDER", "value": "FEMALE"}]))),
    }


def snapshot() -> dict[str, Any]:
    """Every tree's launch items as JSON (image bytes as their digest, as the checksum takes them)."""
    out = {}
    for name, (campaign_type, tree) in trees().items():
        items = launch_tree.build_tree(campaign_type, CID, tree)
        out[name] = json.loads(json.dumps([dataclasses.asdict(i) for i in items], default=_digest_bytes))
    return out


def write_fixture() -> None:
    FIXTURE.parent.mkdir(exist_ok=True)
    FIXTURE.write_text(json.dumps(snapshot(), indent=1, sort_keys=True) + "\n", encoding="utf-8")


class TestTargetRoas(unittest.TestCase):
    def test_percent_to_ratio(self):
        self.assertEqual(settings.target_roas(350), 3.5)

    def test_ratio_refused(self):
        with self.assertRaises(ValueError) as caught:
            settings.target_roas(4.0)
        self.assertEqual(str(caught.exception), "Target ROAS is a percent: 400 means 400%.")

    def test_not_a_number_infinite_or_too_big_refused_in_words(self):
        for value, words in (("abc", "must be a number"), (None, "must be a number"), (float("nan"), "must be a number"),
                             (float("inf"), "must be a number"), (100_001, "at most 100000%")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, words):
                settings.target_roas(value)
        self.assertEqual(settings.target_roas(100_000), 1000.0)

    def test_launch_refuses_a_ratio(self):
        with self.assertRaisesRegex(ValueError, "Target ROAS is a percent"):
            launch_tree.build_tree("SEARCH", CID, search._tree(bidding_strategy="MAXIMIZE_CONVERSION_VALUE", target_cpa=None,
                                                                target_roas=4))


class TestBidding(unittest.TestCase):
    def test_a_channel_limits_the_strategies(self):
        with self.assertRaisesRegex(ValueError, "^Manual CPC bidding isn't offered for this campaign type"):
            settings.fields(["bidding_strategy"], {"bidding_strategy": "MANUAL_CPC", "advertising_channel_type": "PERFORMANCE_MAX"}, CID)
        self.assertEqual(settings.fields(["bidding_strategy"], {"bidding_strategy": "MANUAL_CPM", "advertising_channel_type": "DISPLAY"},
                                         CID), ({"manual_cpm": {}}, ["manual_cpm"]))

    def test_an_optional_target_of_zero_removes_it(self):
        self.assertEqual(settings.bidding({"bidding_strategy": "TARGET_SPEND", "max_cpc_limit": 0}),
                         ({"target_spend.cpc_bid_ceiling_micros": None}, []))


class TestFields(unittest.TestCase):
    def test_merges_the_keys_answered(self):
        answers = {"bidding_strategy": "MAXIMIZE_CONVERSION_VALUE", "target_roas": 400, "custom_parameters": [
            {"key": "a", "value": "b"}], "tracking_template": None}
        built = settings.fields(["bidding_strategy", "target_roas", "tracking_template", "custom_parameters", "final_url_suffix"],
                                answers, CID)
        self.assertEqual(built, ({"maximize_conversion_value.target_roas": 4.0,
                                  "url_custom_parameters": [{"key": "a", "value": "b"}]}, ["url_custom_parameters"]))

    def test_every_setting_names_its_paths(self):
        for key, setting in settings.SETTINGS.items():
            self.assertEqual(setting.key, key)
            self.assertTrue(setting.paths, key)


class TestSwitch(unittest.TestCase):
    """A yes/no input is true/false or "true"/"false": a sheet's "false" must never turn a setting on (I2)."""

    def test_string_false_is_off(self):
        built, _ = settings.fields(["ai_max", "product_feed", "search_partners", "view_through_optimization"],
                                   {"ai_max": "false", "product_feed": "FALSE", "search_partners": " False ",
                                    "view_through_optimization": "true"}, CID)
        self.assertEqual(built, {"ai_max_setting.enable_ai_max": False, "shopping_setting.disable_product_feed": True,
                                 "network_settings.target_search_network": False,
                                 "view_through_conversion_optimization_enabled": True})

    def test_anything_else_is_refused(self):
        for value in ("no", "0", 0, 1, "yes", "", [True]):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "ai_max must be true or false"):
                settings.fields(["ai_max"], {"ai_max": value}, CID)

    def test_bidding_and_brand_switches(self):
        self.assertEqual(settings.bidding({"bidding_strategy": "MANUAL_CPC", "enhanced_cpc": "false"}),
                         ({"manual_cpc.enhanced_cpc_enabled": False}, []))
        built, _ = settings.fields(["shopping_ads_on_excluded_brands"],
                                   {"shopping_ads_on_excluded_brands": "false", "advertising_channel_type": "SHOPPING"}, CID)
        self.assertEqual(built, {"shopping_setting.ignore_brand_exclusion_in_shopping_ads": False})


class TestSameAsLaunch(unittest.TestCase):
    def test_every_tree_field_comes_from_settings(self):
        before = json.loads(FIXTURE.read_text(encoding="utf-8"))
        now = snapshot()
        self.assertEqual(sorted(now), sorted(before))
        for name in before:
            with self.subTest(tree=name):
                self.assertEqual(now[name], before[name])


if __name__ == "__main__":
    unittest.main()
