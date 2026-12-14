"""The Search launch tree: answers -> the operations of one all-or-nothing request, in Google's order.

Run with: ``uv run python -m unittest tests.test_launch_tree``
"""

from __future__ import annotations

import copy
import unittest

from google_ads_mcp.launch import steps
from google_ads_mcp.launch import tree as launch_tree

CID = "6584437513"


def _campaign(**overrides) -> dict:
    answers = {
        "goal": "SALES", "conversion_goals": "ACCOUNT_DEFAULTS", "name": "Shoes - Search",
        "bidding_strategy": "MAXIMIZE_CONVERSIONS", "target_cpa": 12.5, "search_partners": True, "display_network": False,
        "locations": ["2840"], "eu_political_ads": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING", "ai_max": True,
        "budget_type": "DAILY", "budget_source": "NEW", "budget_amount": 25.0, "more_settings_seen": True,
    }
    answers.update(overrides)
    return _skipping_the_rest("search_campaign", answers)


def _skipping_the_rest(kind: str, answers: dict) -> dict:
    """The answers with every other offered question skipped (null), as a finished walkthrough sends them."""
    skipped = {q.key: None for q in steps.applicable(kind, answers) if not q.required and not q.more_settings}
    return {**skipped, **answers}


def _ad(**overrides) -> dict:
    ad = {"headlines": ["Running shoes", "Free delivery", "Shop the sale"], "descriptions": ["All sizes in stock.",
          "Returns within 30 days."], "final_urls": ["https://example.com/shoes"]}
    ad.update(overrides)
    return ad


def _tree(**campaign_overrides) -> dict:
    return {
        "campaign": _campaign(**campaign_overrides),
        "ad_groups": [_skipping_the_rest("search_ad_group", {
            "name": "Shoes",
            "keywords": [{"text": "running shoes", "match_type": "PHRASE"}],
            "ads": [_ad()],
            "more_settings_seen": True,
        })],
    }


def _by(items, resource):
    return [i for i in items if i.resource == resource]


class TreeTests(unittest.TestCase):
    def test_temp_ids_are_deterministic(self):
        first = launch_tree.build_search_tree(CID, _tree())
        second = launch_tree.build_search_tree(CID, copy.deepcopy(_tree()))
        self.assertEqual([(i.resource, i.key, i.fields) for i in first], [(i.resource, i.key, i.fields) for i in second])
        self.assertEqual(first[0].resource, "campaign_budget")
        self.assertEqual(first[0].key, f"customers/{CID}/campaignBudgets/-1")
        self.assertEqual(first[1].key, f"customers/{CID}/campaigns/-2")

    def test_campaign_ad_groups_and_ads_are_paused_keywords_enabled(self):
        # As TikTok launches are: nothing serves until a person turns the campaign, its ad groups and ads on.
        items = launch_tree.build_search_tree(CID, _tree())
        self.assertEqual(_by(items, "campaign")[0].fields["status"], "PAUSED")
        self.assertEqual(_by(items, "ad_group")[0].fields["status"], "PAUSED")
        self.assertEqual(_by(items, "ad_group_ad")[0].fields["status"], "PAUSED")
        self.assertEqual(_by(items, "ad_group_criterion")[0].fields["status"], "ENABLED")

    def test_enabled_campaign_status_is_refused(self):
        with self.assertRaisesRegex(ValueError, "paused"):
            launch_tree.build_search_tree(CID, _tree(status="ENABLED"))

    def test_budget_is_never_shared(self):
        budget = launch_tree.build_search_tree(CID, _tree())[0]
        self.assertIs(budget.fields["explicitly_shared"], False)
        self.assertEqual(budget.fields["amount_micros"], 25_000_000)
        self.assertEqual(budget.fields["period"], "DAILY")

    def test_total_budget_needs_dates_and_uses_a_custom_period(self):
        items = launch_tree.build_search_tree(CID, _tree(budget_type="TOTAL", total_start_date="2027-01-05",
                                                         total_end_date="2027-02-05", budget_amount=900))
        budget, campaign = items[0], _by(items, "campaign")[0]
        self.assertEqual(budget.fields["period"], "CUSTOM_PERIOD")
        self.assertEqual(budget.fields["total_amount_micros"], 900_000_000)
        self.assertNotIn("amount_micros", budget.fields)
        self.assertEqual(campaign.fields["start_date_time"], "2027-01-05 00:00:00")
        self.assertEqual(campaign.fields["end_date_time"], "2027-02-05 23:59:59")

    def test_target_cpa_goes_inside_maximize_conversions(self):
        campaign = _by(launch_tree.build_search_tree(CID, _tree()), "campaign")[0]
        self.assertEqual(campaign.fields["maximize_conversions.target_cpa_micros"], 12_500_000)
        self.assertNotIn("target_cpa.target_cpa_micros", campaign.fields)

    def test_eu_declaration_always_sent(self):
        campaign = _by(launch_tree.build_search_tree(CID, _tree()), "campaign")[0]
        self.assertEqual(campaign.fields["contains_eu_political_advertising"], "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING")

    def test_interface_defaults_are_sent_explicitly(self):
        campaign = _by(launch_tree.build_search_tree(CID, _tree()), "campaign")[0]
        self.assertIs(campaign.fields["network_settings.target_google_search"], True)
        self.assertIs(campaign.fields["network_settings.target_search_network"], True)
        self.assertIs(campaign.fields["ai_max_setting.enable_ai_max"], True)
        self.assertEqual(campaign.fields["geo_target_type_setting.positive_geo_target_type"], "PRESENCE_OR_INTEREST")
        automation = {a["asset_automation_type"]: a["asset_automation_status"] for a in campaign.fields["asset_automation_settings"]}
        self.assertEqual(automation, {"TEXT_ASSET_AUTOMATION": "OPTED_IN", "FINAL_URL_EXPANSION_TEXT_ASSET_AUTOMATION": "OPTED_IN"})

    def test_confirmed_conversion_goals_are_written_and_no_others(self):
        goals = [{"category": "PURCHASE", "origin": "WEBSITE", "biddable": True},
                 {"category": "PAGE_VIEW", "origin": "WEBSITE", "biddable": False}]
        items = launch_tree.build_search_tree(CID, _tree(conversion_goals=goals))
        written = _by(items, "campaign_conversion_goal")
        self.assertEqual([i.key for i in written], [f"customers/{CID}/campaignConversionGoals/-2~PURCHASE~WEBSITE",
                                                   f"customers/{CID}/campaignConversionGoals/-2~PAGE_VIEW~WEBSITE"])
        self.assertEqual([i.fields for i in written], [{"biddable": True}, {"biddable": False}])
        self.assertTrue(all(i.operation == "UPDATE" and i.on_new for i in written))
        self.assertEqual(_by(launch_tree.build_search_tree(CID, _tree()), "campaign_conversion_goal"), [])

    def test_sub_tree_under_an_existing_campaign_starts_paused(self):
        sub = {"campaign_id": "111", "ad_groups": _tree()["ad_groups"]}
        items = launch_tree.build_search_tree(CID, sub)
        self.assertEqual([i.resource for i in items if i.resource in ("campaign", "campaign_budget")], [])
        group = _by(items, "ad_group")[0]
        self.assertEqual(group.fields["status"], "PAUSED")
        self.assertEqual(_by(items, "ad_group_ad")[0].fields["status"], "PAUSED")
        self.assertEqual(group.fields["campaign"], f"customers/{CID}/campaigns/111")

    def test_headline_over_30_is_refused_by_name(self):
        bad = _tree()
        bad["ad_groups"][0]["ads"] = [_ad(headlines=["x" * 34, "Free delivery", "Shop the sale"])]
        with self.assertRaisesRegex(ValueError, "ad group 'Shoes', ad 1: headline 1 is 34 characters; the most is 30"):
            launch_tree.build_search_tree(CID, bad)

    def test_keyword_over_10_words_is_refused(self):
        bad = _tree()
        bad["ad_groups"][0]["keywords"] = [{"text": " ".join(["word"] * 11), "match_type": "BROAD"}]
        with self.assertRaisesRegex(ValueError, "10 words"):
            launch_tree.build_search_tree(CID, bad)

    def test_missing_required_answer_is_refused_with_the_question(self):
        incomplete = _tree()
        del incomplete["campaign"]["budget_amount"]
        with self.assertRaisesRegex(ValueError, "budget_amount"):
            launch_tree.build_search_tree(CID, incomplete)

    def test_operation_count_over_cap_is_refused(self):
        big = _tree()
        big["ad_groups"][0]["keywords"] = [{"text": f"shoe {i}", "match_type": "EXACT"} for i in range(launch_tree.MAX_OPERATIONS)]
        with self.assertRaisesRegex(ValueError, "10,000"):
            launch_tree.build_search_tree(CID, big)

    def test_children_follow_their_parents(self):
        items = launch_tree.build_search_tree(CID, _tree(sitelinks=[{"link_text": "Sale", "final_urls": ["https://example.com/sale"]}]))
        order = [i.resource for i in items]
        self.assertLess(order.index("campaign_budget"), order.index("campaign"))
        self.assertLess(order.index("campaign"), order.index("ad_group"))
        self.assertLess(order.index("asset"), order.index("campaign_asset"))
        self.assertLess(order.index("ad_group"), order.index("ad_group_criterion"))


class SearchImageTests(unittest.TestCase):
    def test_images_go_on_the_campaign_through_the_shared_image_builder(self):
        from tests.test_launch_images import _png

        square = {"image_base64": _png(300, 300), "filename": "square.png"}
        items = launch_tree.build_search_tree(CID, _tree(images=[square, square, {"asset_id": "71"}, {"asset_id": "71"}]))
        links = [i for i in _by(items, "campaign_asset") if i.fields["field_type"] == "AD_IMAGE"]
        self.assertEqual(len(links), 2)  # the same image twice is one asset with one link: Google refuses a duplicate
        self.assertEqual(len({i.key for i in links}), 2)
        self.assertEqual(len([i for i in _by(items, "asset") if "image_asset.data" in i.fields]), 1)
        self.assertEqual(links[1].fields["asset"], f"customers/{CID}/assets/71")

    def test_a_wrong_shape_or_21_images_is_refused(self):
        from tests.test_launch_images import _png

        with self.assertRaisesRegex(ValueError, "image 1"):
            launch_tree.build_search_tree(CID, _tree(images=[{"image_base64": _png(128, 400), "filename": "tall.png"}]))
        with self.assertRaisesRegex(ValueError, "at most 20"):
            launch_tree.build_search_tree(CID, _tree(images=[{"asset_id": str(i)} for i in range(21)]))


class AudienceTests(unittest.TestCase):
    def test_search_launch_with_combined_audience(self):
        items = launch_tree.build_search_tree(CID, _tree(audiences=[{"combined_audience": "9"}, {"user_interest": "80432"}]))
        criteria = [i for i in _by(items, "campaign_criterion") if "combined_audience.combined_audience" in i.fields
                    or "user_interest.user_interest_category" in i.fields]
        self.assertEqual([c.fields.get("combined_audience.combined_audience") for c in criteria],
                         [f"customers/{CID}/combinedAudiences/9", None])
        self.assertIn("audience 9", criteria[0].name)

    def test_an_audience_names_one_segment(self):
        with self.assertRaisesRegex(ValueError, "one segment"):
            launch_tree.build_search_tree(CID, _tree(audiences=[{"user_list": "1", "combined_audience": "9"}]))


class DeviceTests(unittest.TestCase):
    def test_search_device_keeps_its_bid_adjustment(self):
        items = launch_tree.build_search_tree(CID, _tree(devices=[{"device": "TABLET", "bid_modifier": 1.2}]))
        self.assertEqual(next(i for i in items if "device.type_" in i.fields).fields["bid_modifier"], 1.2)

    def test_search_device_without_adjustment_is_refused_in_words(self):
        with self.assertRaisesRegex(ValueError, "TABLET needs a bid adjustment"):
            launch_tree.build_search_tree(CID, _tree(devices=[{"device": "TABLET"}]))


class ChannelPrioritizationTests(unittest.TestCase):
    def _budget(self, **overrides):
        return launch_tree.build_search_tree(CID, _tree(**overrides))[0]

    def test_channel_prioritization_on_budget(self):
        budget = self._budget(channel_prioritization={"tier2": ["SEARCH_PARTNER"], "caps": {"SEARCH_PARTNER": 50}})
        (setting,) = budget.fields["budget_network_settings.settings"]
        self.assertEqual(setting["advertising_channel_type"], "SEARCH")
        tiers = {p["priority_tier"]: p["network_channels"] for p in setting["channel_priorities"]}
        self.assertEqual(tiers, {"TIER1": ["OWNED_AND_OPERATED", "GOOGLE_DISPLAY"], "TIER2": ["SEARCH_PARTNER"]})
        self.assertEqual(setting["budget_caps"], [{"network_channel": "SEARCH_PARTNER", "cap_percent_millis": 50000}])

    def test_no_channel_prioritization_sends_nothing(self):
        self.assertNotIn("budget_network_settings.settings", self._budget().fields)

    def test_write_only_only_when_sent(self):
        given = self._budget(channel_prioritization={"tier2": ["SEARCH_PARTNER"]})
        self.assertIn("budget_network_settings.settings", given.write_only)
        self.assertNotIn("budget_network_settings.settings", self._budget().write_only)

    def test_empty_tier2_sends_nothing(self):
        budget = self._budget(channel_prioritization={"tier2": []})
        self.assertNotIn("budget_network_settings.settings", budget.fields)
        self.assertNotIn("budget_network_settings.settings", budget.write_only)

    def test_cap_on_a_tier_one_channel_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            self._budget(channel_prioritization={"tier2": ["SEARCH_PARTNER"], "caps": {"GOOGLE_DISPLAY": 20}})
        self.assertIn("can be capped", str(caught.exception))

    def test_cap_must_be_a_percent(self):
        with self.assertRaises(ValueError):
            self._budget(channel_prioritization={"tier2": ["SEARCH_PARTNER"], "caps": {"SEARCH_PARTNER": 150}})

    def test_existing_budget_refuses_it(self):
        answers = _campaign(budget_source="EXISTING", budget_id="123",
                            channel_prioritization={"tier2": ["SEARCH_PARTNER"]})
        with self.assertRaises(ValueError) as caught:
            launch_tree.campaign_items(CID, launch_tree._Ids(), answers, kind="search_campaign", channel_type="SEARCH",
                                       bidding=launch_tree.SEARCH_BIDDING, shared_budget_ok=True)
        self.assertIn("existing budget", str(caught.exception))


if __name__ == "__main__":
    unittest.main()


class RefTests(unittest.TestCase):
    def test_every_item_names_its_place_in_the_tree(self):
        tree = _tree(sitelinks=[{"link_text": "Sale", "final_urls": ["https://example.com/sale"]}])
        tree["ad_groups"][0]["negative_keywords"] = [{"text": "free", "match_type": "BROAD"}]
        refs = [(i.resource, i.ref) for i in launch_tree.build_search_tree(CID, tree)]
        self.assertIn(("campaign", "campaign"), refs)
        self.assertIn(("campaign_budget", "campaign"), refs)
        self.assertIn(("ad_group", "ad_groups[0]"), refs)
        self.assertIn(("ad_group_criterion", "ad_groups[0].keywords[0]"), refs)
        self.assertIn(("ad_group_criterion", "ad_groups[0]"), refs)  # a negative keyword belongs to its ad group
        self.assertIn(("ad_group_ad", "ad_groups[0].ads[0]"), refs)


class ResultRefTests(unittest.TestCase):
    def test_results_carry_the_ref(self):
        from google_ads_mcp.tools import _engine
        from google_ads_mcp.tools._engine import ItemChange
        from tests.test_engine import CreatingAds, _client

        item = ItemChange(resource="ad_group", key=f"customers/{CID}/adGroups/-1", operation="CREATE",
                          fields={"name": "Shoes"}, temp_id=True, ref="ad_groups[0]")
        ads = CreatingAds()
        preview = _engine.run(_client(ads), CID, [item], validate_only=True, checksum=None, currency="USD")
        out = _engine.run(_client(ads), CID, [item], validate_only=False, checksum=preview["checksum"], currency="USD")
        self.assertEqual(out["results"][0]["ref"], "ad_groups[0]")
        refused = _engine.refusals_of(_google_refusal_at(0), [item])
        self.assertEqual(refused[0]["ref"], "ad_groups[0]")


def _google_refusal_at(index):
    from tests.test_engine import _google_refusal

    return _google_refusal(("Bad.", index, None, None))


class CapCountTests(unittest.TestCase):
    def test_over_cap_tree_can_be_counted_without_refusal(self):
        big = _tree()
        big["ad_groups"][0]["keywords"] = [{"text": f"shoe {i}", "match_type": "EXACT"} for i in range(launch_tree.MAX_OPERATIONS)]
        items = launch_tree.build_search_tree(CID, big, check_cap=False)
        self.assertGreater(launch_tree.operation_count(items), launch_tree.MAX_OPERATIONS)


class TestBuildTree(unittest.TestCase):
    def test_search_unchanged(self):
        self.assertEqual(launch_tree.build_tree("SEARCH", CID, _tree()), launch_tree.build_search_tree(CID, _tree()))

    def test_wrong_child_key_refused(self):
        with self.assertRaises(ValueError) as caught:
            launch_tree.build_tree("PERFORMANCE_MAX", CID, {"campaign": {}, "ad_groups": [{}]})
        self.assertIn("ad_groups", str(caught.exception))
        self.assertIn("asset_groups", str(caught.exception))

    def test_bidding_outside_the_types_list_refused(self):
        with self.assertRaises(ValueError) as caught:
            launch_tree.campaign_items(CID, launch_tree._Ids(), _campaign(), kind="search_campaign", channel_type="SEARCH",
                                       bidding=frozenset({"MANUAL_CPC"}), shared_budget_ok=True)
        self.assertIn("MANUAL_CPC", str(caught.exception))

    def test_existing_budget_refused_when_type_needs_its_own(self):
        answers = _campaign(budget_source="EXISTING", budget_id="123")
        with self.assertRaises(ValueError) as caught:
            launch_tree.campaign_items(CID, launch_tree._Ids(), answers, kind="search_campaign", channel_type="SEARCH",
                                       bidding=launch_tree.SEARCH_BIDDING, shared_budget_ok=False)
        self.assertIn("own budget", str(caught.exception))
