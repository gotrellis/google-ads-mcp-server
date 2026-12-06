"""Tests for create_search_campaign_tree.

Run with: ``uv run python -m unittest discover -s tests``
"""

from __future__ import annotations

import copy
import unittest
from unittest import mock

from google_ads_mcp.tools import create_search_campaign_tree as tree_tool
from google_ads_mcp.tools.create_search_campaign_tree import validate_tree


def _ad(**overrides):
    ad = {
        "headlines": ["Fast running shoes", "Free returns", "Shop the range"],
        "descriptions": [
            "Light, quick and comfortable.",
            "Order today, delivered tomorrow.",
        ],
        "final_url": "https://example.com/shoes",
    }
    ad.update(overrides)
    return ad


def _tree(**overrides):
    tree = {
        "customer_id": "1234567890",
        "campaign": {
            "name": "Shoes - Search",
            "daily_budget_micros": 50_000_000,
            "bidding_strategy": "MAXIMIZE_CONVERSIONS",
            "network": "SEARCH",
            "locations": ["2840"],
            "languages": ["1000"],
            "contains_eu_political_advertising": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
            "negative_keywords": [{"text": "free", "match_type": "PHRASE"}],
        },
        "ad_groups": [
            {
                "name": "Running shoes",
                "cpc_bid_micros": 1_500_000,
                "ads": [_ad()],
                "keywords": [{"text": "running shoes", "match_type": "EXACT"}],
            }
        ],
    }
    tree.update(overrides)
    return tree


def _paths(arguments):
    return [entry["path"] for entry in validate_tree(arguments)]


class ValidateTreeTests(unittest.TestCase):
    def test_valid_new_campaign_tree(self):
        self.assertEqual(validate_tree(_tree()), [])

    def test_tool_is_named_and_defaults_to_validate_only(self):
        self.assertEqual(tree_tool.TOOL.name, "create_search_campaign_tree")
        self.assertIs(
            tree_tool.TOOL.input_schema["properties"]["validate_only"]["default"], True
        )

    def test_no_root(self):
        tree = _tree()
        del tree["campaign"]
        self.assertIn("root", _paths(tree))

    def test_two_roots(self):
        self.assertIn("root", _paths(_tree(existing_campaign_id="55")))

    def test_new_campaign_requires_eu_declaration(self):
        tree = _tree()
        del tree["campaign"]["contains_eu_political_advertising"]
        self.assertIn("campaign.contains_eu_political_advertising", _paths(tree))

    def test_headline_too_long(self):
        tree = _tree()
        tree["ad_groups"][0]["ads"][0]["headlines"][2] = "x" * 31
        self.assertIn("ad_groups[0].ads[0].headlines[2]", _paths(tree))

    def test_too_few_headlines(self):
        tree = _tree()
        tree["ad_groups"][0]["ads"][0]["headlines"] = ["One", "Two"]
        self.assertIn("ad_groups[0].ads[0].headlines", _paths(tree))

    def test_too_many_headlines(self):
        tree = _tree()
        tree["ad_groups"][0]["ads"][0]["headlines"] = [
            f"Headline {i}" for i in range(16)
        ]
        self.assertIn("ad_groups[0].ads[0].headlines", _paths(tree))

    def test_too_few_descriptions(self):
        tree = _tree()
        tree["ad_groups"][0]["ads"][0]["descriptions"] = ["Only one."]
        self.assertIn("ad_groups[0].ads[0].descriptions", _paths(tree))

    def test_description_too_long(self):
        tree = _tree()
        tree["ad_groups"][0]["ads"][0]["descriptions"][1] = "x" * 91
        self.assertIn("ad_groups[0].ads[0].descriptions[1]", _paths(tree))

    def test_path_too_long(self):
        tree = _tree()
        tree["ad_groups"][0]["ads"][0]["path1"] = "x" * 16
        self.assertIn("ad_groups[0].ads[0].path1", _paths(tree))

    def test_missing_final_url(self):
        tree = _tree()
        del tree["ad_groups"][0]["ads"][0]["final_url"]
        self.assertIn("ad_groups[0].ads[0].final_url", _paths(tree))

    def test_keyword_too_long(self):
        tree = _tree()
        tree["ad_groups"][0]["keywords"][0]["text"] = "x" * 81
        self.assertIn("ad_groups[0].keywords[0].text", _paths(tree))

    def test_keyword_too_many_words(self):
        tree = _tree()
        tree["ad_groups"][0]["keywords"][0]["text"] = " ".join(["word"] * 11)
        self.assertIn("ad_groups[0].keywords[0].text", _paths(tree))

    def test_bad_match_type(self):
        tree = _tree()
        tree["ad_groups"][0]["keywords"][0]["match_type"] = "FUZZY"
        self.assertIn("ad_groups[0].keywords[0].match_type", _paths(tree))

    def test_cpc_over_ceiling(self):
        tree = _tree()
        tree["ad_groups"][0]["cpc_bid_micros"] = 2_000
        with mock.patch.dict("os.environ", {"GOOGLE_ADS_MAX_CPC_BID_MICROS": "1000"}):
            self.assertIn("ad_groups[0].cpc_bid_micros", _paths(tree))

    def test_budget_over_ceiling(self):
        with mock.patch.dict("os.environ", {"GOOGLE_ADS_MAX_BUDGET_MICROS": "1000"}):
            self.assertIn("campaign.daily_budget_micros", _paths(_tree()))

    def test_duplicate_ad_group_names(self):
        tree = _tree()
        tree["ad_groups"].append(copy.deepcopy(tree["ad_groups"][0]))
        paths = _paths(tree)
        self.assertIn("ad_groups[0].name", paths)
        self.assertIn("ad_groups[1].name", paths)

    def test_campaign_negatives_need_a_new_campaign(self):
        tree = _tree()
        tree.pop("campaign")
        tree["existing_campaign_id"] = "55"
        tree["negative_keywords"] = [{"text": "free", "match_type": "EXACT"}]
        self.assertIn("negative_keywords", _paths(tree))

    def test_existing_ad_group_root_takes_ads_and_keywords_not_ad_groups(self):
        tree = {
            "customer_id": "1234567890",
            "existing_ad_group_id": "8",
            "ads": [_ad()],
            "ad_groups": [],
        }
        self.assertIn("ad_groups", _paths(tree))
        valid = {
            "customer_id": "1234567890",
            "existing_ad_group_id": "8",
            "ads": [_ad()],
            "keywords": [{"text": "trail shoes", "match_type": "PHRASE"}],
        }
        self.assertEqual(validate_tree(valid), [])

    def test_existing_campaign_root_needs_ad_groups(self):
        tree = {"customer_id": "1234567890", "existing_campaign_id": "55"}
        self.assertIn("ad_groups", _paths(tree))

    def test_bad_network(self):
        tree = _tree()
        tree["campaign"]["network"] = "DISPLAY"
        self.assertIn("campaign.network", _paths(tree))

    def test_target_cpa_only_with_maximize_conversions(self):
        tree = _tree()
        tree["campaign"]["bidding_strategy"] = "MANUAL_CPC"
        tree["campaign"]["target_cpa_micros"] = 10_000_000
        self.assertIn("campaign.target_cpa_micros", _paths(tree))


if __name__ == "__main__":
    unittest.main()
