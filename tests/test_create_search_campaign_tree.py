"""Tests for create_search_campaign_tree.

Run with: ``uv run python -m unittest discover -s tests``
"""

from __future__ import annotations

import copy
import unittest
from unittest import mock

from google_ads_mcp.tools import create_search_campaign_tree as tree_tool
from google.ads.googleads.client import GoogleAdsClient
from google.auth.credentials import AnonymousCredentials

from google_ads_mcp.tools.create_search_campaign_tree import (
    build_operations,
    validate_tree,
)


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


def _client():
    # A real client: operation building is offline, and real proto types catch wrong field names.
    return GoogleAdsClient(
        credentials=AnonymousCredentials(), developer_token="test", use_proto_plus=True
    )


def _kinds(operations):
    return [type(op).pb(op).WhichOneof("operation") for op in operations]


class BuildOperationsTests(unittest.TestCase):
    def test_order_and_paths_for_a_new_campaign(self):
        operations, paths = build_operations(_client(), "1234567890", _tree())
        self.assertEqual(
            _kinds(operations),
            [
                "campaign_budget_operation",
                "campaign_operation",
                "campaign_criterion_operation",
                "campaign_criterion_operation",
                "campaign_criterion_operation",
                "ad_group_operation",
                "ad_group_ad_operation",
                "ad_group_criterion_operation",
            ],
        )
        self.assertEqual(
            paths,
            [
                "campaign.budget",
                "campaign",
                "campaign.locations[0]",
                "campaign.languages[0]",
                "campaign.negative_keywords[0]",
                "ad_groups[0]",
                "ad_groups[0].ads[0]",
                "ad_groups[0].keywords[0]",
            ],
        )

    def test_temporary_names_link_children_to_parents(self):
        operations, _ = build_operations(_client(), "1234567890", _tree())
        budget = operations[0].campaign_budget_operation.create
        campaign = operations[1].campaign_operation.create
        location = operations[2].campaign_criterion_operation.create
        ad_group = operations[5].ad_group_operation.create
        ad = operations[6].ad_group_ad_operation.create
        keyword = operations[7].ad_group_criterion_operation.create
        self.assertEqual(
            budget.resource_name, "customers/1234567890/campaignBudgets/-1"
        )
        self.assertEqual(campaign.resource_name, "customers/1234567890/campaigns/-2")
        self.assertEqual(campaign.campaign_budget, budget.resource_name)
        self.assertEqual(location.campaign, campaign.resource_name)
        self.assertEqual(ad_group.resource_name, "customers/1234567890/adGroups/-3")
        self.assertEqual(ad_group.campaign, campaign.resource_name)
        self.assertEqual(ad.ad_group, ad_group.resource_name)
        self.assertEqual(keyword.ad_group, ad_group.resource_name)

    def test_campaign_defaults_paused_search_unshared_budget(self):
        operations, _ = build_operations(_client(), "1234567890", _tree())
        budget = operations[0].campaign_budget_operation.create
        campaign = operations[1].campaign_operation.create
        self.assertFalse(budget.explicitly_shared)
        self.assertEqual(budget.amount_micros, 50_000_000)
        self.assertEqual(campaign.status.name, "PAUSED")
        self.assertEqual(campaign.advertising_channel_type.name, "SEARCH")
        self.assertTrue(campaign.network_settings.target_google_search)
        self.assertFalse(campaign.network_settings.target_search_network)
        self.assertFalse(campaign.network_settings.target_content_network)
        self.assertEqual(
            campaign.contains_eu_political_advertising.name,
            "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
        )
        self.assertTrue(type(campaign).pb(campaign).HasField("maximize_conversions"))

    def test_enabled_only_when_asked_and_partners_network(self):
        tree = _tree()
        tree["campaign"].update(status="ENABLED", network="SEARCH_AND_PARTNERS")
        campaign = build_operations(_client(), "1234567890", tree)[0][
            1
        ].campaign_operation.create
        self.assertEqual(campaign.status.name, "ENABLED")
        self.assertTrue(campaign.network_settings.target_search_network)

    def test_children_enabled_and_content(self):
        operations, _ = build_operations(_client(), "1234567890", _tree())
        ad_group = operations[5].ad_group_operation.create
        ad = operations[6].ad_group_ad_operation.create
        keyword = operations[7].ad_group_criterion_operation.create
        negative = operations[4].campaign_criterion_operation.create
        self.assertEqual(ad_group.status.name, "ENABLED")
        self.assertEqual(ad_group.type_.name, "SEARCH_STANDARD")
        self.assertEqual(ad_group.cpc_bid_micros, 1_500_000)
        self.assertEqual(ad.status.name, "ENABLED")
        self.assertEqual(
            [h.text for h in ad.ad.responsive_search_ad.headlines][0],
            "Fast running shoes",
        )
        self.assertEqual(list(ad.ad.final_urls), ["https://example.com/shoes"])
        self.assertEqual(keyword.keyword.text, "running shoes")
        self.assertEqual(keyword.keyword.match_type.name, "EXACT")
        self.assertEqual(keyword.status.name, "ENABLED")
        self.assertTrue(negative.negative)
        self.assertEqual(negative.keyword.match_type.name, "PHRASE")

    def test_dates_use_date_time_fields(self):
        tree = _tree()
        tree["campaign"].update(start_date="2027-01-05", end_date="2027-02-01")
        campaign = build_operations(_client(), "1234567890", tree)[0][
            1
        ].campaign_operation.create
        self.assertTrue(campaign.start_date_time.startswith("2027-01-05"))
        self.assertTrue(campaign.end_date_time.startswith("2027-02-01"))

    def test_existing_campaign_root(self):
        tree = {
            "customer_id": "1234567890",
            "existing_campaign_id": "55",
            "ad_groups": _tree()["ad_groups"],
        }
        operations, paths = build_operations(_client(), "1234567890", tree)
        self.assertEqual(_kinds(operations)[0], "ad_group_operation")
        self.assertEqual(
            operations[0].ad_group_operation.create.campaign,
            "customers/1234567890/campaigns/55",
        )
        self.assertEqual(
            paths, ["ad_groups[0]", "ad_groups[0].ads[0]", "ad_groups[0].keywords[0]"]
        )

    def test_existing_ad_group_root(self):
        tree = {
            "customer_id": "1234567890",
            "existing_ad_group_id": "8",
            "ads": [_ad()],
            "keywords": [{"text": "trail shoes", "match_type": "PHRASE"}],
            "negative_keywords": [{"text": "cheap", "match_type": "EXACT"}],
        }
        operations, paths = build_operations(_client(), "1234567890", tree)
        self.assertEqual(
            _kinds(operations),
            [
                "ad_group_ad_operation",
                "ad_group_criterion_operation",
                "ad_group_criterion_operation",
            ],
        )
        self.assertEqual(
            operations[0].ad_group_ad_operation.create.ad_group,
            "customers/1234567890/adGroups/8",
        )
        self.assertTrue(operations[2].ad_group_criterion_operation.create.negative)
        self.assertEqual(paths, ["ads[0]", "keywords[0]", "negative_keywords[0]"])

    def test_temporary_ids_are_unique(self):
        tree = _tree()
        second = copy.deepcopy(tree["ad_groups"][0])
        second["name"] = "Trail shoes"
        tree["ad_groups"].append(second)
        operations, _ = build_operations(_client(), "1234567890", tree)
        names = [
            getattr(op, kind).create.resource_name
            for op, kind in zip(operations, _kinds(operations), strict=True)
            if getattr(op, kind).create.resource_name
        ]
        self.assertEqual(len(names), len(set(names)))


if __name__ == "__main__":
    unittest.main()
