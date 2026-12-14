"""A Shopping launch: campaign with its Merchant Center setting, ad groups with their product ad and product groups.

Run with: ``uv run python -m unittest tests.test_launch_shopping``
"""

from __future__ import annotations

import unittest

from google_ads_mcp.launch import shopping, steps
from google_ads_mcp.launch import tree as launch_tree
from tests.test_launch_images import _png
from tests.test_launch_tree import _skipping_the_rest

CID = "6584437513"
LOGO = {"image_base64": _png(128, 128, tint=9), "filename": "logo.png"}
BRANDS = {"dimension": "brand", "children": [{"value": "Acme", "bid": 1.5}, {"value": "Zeta", "excluded": True},
                                             {"value": None}]}


def _campaign(**overrides) -> dict:
    answers = {
        "goal": "SALES", "conversion_goals": "ACCOUNT_DEFAULTS", "merchant_id": "123456", "name": "Shoes - Shopping",
        "bidding_strategy": "MANUAL_CPC", "search_partners": False, "locations": ["2840"],
        "eu_political_ads": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING", "budget_type": "DAILY", "budget_source": "NEW",
        "budget_amount": 30.0, "more_settings_seen": True,
    }
    answers.update(overrides)
    return _skipping_the_rest("shopping_campaign", answers)


def _group(**overrides) -> dict:
    group = {"name": "All shoes", "default_bid": 0.8, "product_groups": None, "more_settings_seen": True}
    group.update(overrides)
    return _skipping_the_rest("shopping_ad_group", group)


def _tree(campaign=None, *groups) -> dict:
    return {"campaign": campaign or _campaign(), "ad_groups": list(groups) or [_group()]}


def _build(tree, check_cap=True):
    return shopping.build(CID, tree, check_cap)


def _by(items, resource):
    return [i for i in items if i.resource == resource]


def _product_groups(items):
    return [i for i in _by(items, "ad_group_criterion") if "listing_group.type" in i.fields]


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.items = _build(_tree())
        self.campaign = _by(self.items, "campaign")[0].fields

    def test_registered_as_the_types_builder(self):
        self.assertIn("SHOPPING", launch_tree.BUILDERS)
        self.assertEqual(launch_tree.build_tree("SHOPPING", CID, _tree()), self.items)

    def test_merchant_center_priority_and_local_products(self):
        self.assertEqual(self.campaign["advertising_channel_type"], "SHOPPING")
        self.assertEqual(self.campaign["status"], "PAUSED")
        self.assertEqual(self.campaign["shopping_setting.merchant_id"], 123456)
        self.assertEqual(self.campaign["shopping_setting.campaign_priority"], 0)
        self.assertIs(self.campaign["shopping_setting.enable_local"], True)
        self.assertNotIn("shopping_setting.feed_label", self.campaign)

    def test_networks_are_search_with_the_persons_partners_answer_and_never_display(self):
        self.assertIs(self.campaign["network_settings.target_google_search"], True)
        self.assertIs(self.campaign["network_settings.target_search_network"], False)
        self.assertIs(self.campaign["network_settings.target_content_network"], False)
        with_partners = _by(_build(_tree(_campaign(search_partners=True))), "campaign")[0].fields
        self.assertIs(with_partners["network_settings.target_search_network"], True)

    def test_search_partners_is_never_chosen_for_the_person(self):
        question = steps.question("shopping_campaign", "search_partners")
        self.assertIsNone(question.default)
        self.assertTrue(question.required)

    def test_feed_label_and_priority_are_sent(self):
        items = _build(_tree(_campaign(feed_label="US", campaign_priority=2, local_products=False)))
        fields = _by(items, "campaign")[0].fields
        self.assertEqual(fields["shopping_setting.feed_label"], "US")
        self.assertEqual(fields["shopping_setting.campaign_priority"], 2)
        self.assertIs(fields["shopping_setting.enable_local"], False)

    def test_no_merchant_center_account_is_a_missing_answer(self):
        with self.assertRaises(ValueError) as caught:
            _build(_tree(_campaign(merchant_id=None)))
        self.assertIn("still needs: merchant_id", str(caught.exception))

    def test_manual_cpc(self):
        self.assertEqual(self.campaign["manual_cpc"], {})

    def test_target_roas_is_the_campaigns_own_strategy(self):
        items = _build(_tree(_campaign(bidding_strategy="TARGET_ROAS", target_roas=350), _group(default_bid=None)))
        self.assertEqual(_by(items, "campaign")[0].fields["target_roas.target_roas"], 3.5)

    def test_target_roas_needs_its_target(self):
        with self.assertRaisesRegex(ValueError, "still needs: target_roas"):
            _build(_tree(_campaign(bidding_strategy="TARGET_ROAS"), _group(default_bid=None)))

    def test_maximize_conversion_value_with_a_target(self):
        items = _build(_tree(_campaign(bidding_strategy="MAXIMIZE_CONVERSION_VALUE", target_roas=350),
                             _group(default_bid=None)))
        self.assertEqual(_by(items, "campaign")[0].fields["maximize_conversion_value.target_roas"], 3.5)

    def test_maximize_conversion_value_target_is_optional(self):
        items = _build(_tree(_campaign(bidding_strategy="MAXIMIZE_CONVERSION_VALUE"), _group(default_bid=None)))
        self.assertEqual(_by(items, "campaign")[0].fields["maximize_conversion_value"], {})

    def test_one_target_roas_question_per_strategy(self):
        answers = {"goal": "SALES", "conversion_goals": "ACCOUNT_DEFAULTS", "merchant_id": "1", "feed_label": None,
                   "name": "Shoes"}
        for strategy, count in (("TARGET_ROAS", 1), ("MAXIMIZE_CONVERSION_VALUE", 1), ("MANUAL_CPC", 0),
                                ("TARGET_SPEND", 0)):
            with self.subTest(strategy):
                keys = [q.key for q in steps.next_questions("shopping_campaign", {**answers, "bidding_strategy": strategy})]
                self.assertEqual(keys.count("target_roas"), count)

    def test_q_never_gets_a_default_for_money_strategy_locations_or_networks(self):
        keys = {"bidding_strategy", "budget_amount", "locations", "search_partners", "target_roas", "max_cpc_limit"}
        asked = [q for q in steps.load("shopping_campaign") if q.key in keys]
        self.assertEqual({q.key for q in asked}, keys)
        for q in asked:
            self.assertIsNone(q.default, q.key)

    def test_priority_outside_low_to_high_refused(self):
        with self.assertRaisesRegex(ValueError, "Campaign priority"):
            _build(_tree(_campaign(campaign_priority=3)))

    def test_strategies_outside_shoppings_list_refused(self):
        with self.assertRaisesRegex(ValueError, "MAXIMIZE_CONVERSION_VALUE"):
            _build(_tree(_campaign(bidding_strategy="MAXIMIZE_CONVERSIONS")))

    def test_shared_budget_allowed(self):
        items = _build(_tree(_campaign(budget_source="EXISTING", budget_id="777")))
        self.assertEqual(_by(items, "campaign_budget"), [])
        self.assertEqual(_by(items, "campaign")[0].fields["campaign_budget"], f"customers/{CID}/campaignBudgets/777")

    def test_device_and_schedule_bid_adjustments_kept(self):
        slot = {"day": "MONDAY", "start_hour": 9, "end_hour": 17, "bid_modifier": 1.1}
        items = _build(_tree(_campaign(devices=[{"device": "MOBILE", "bid_modifier": 1.2}], ad_schedule=[slot])))
        modifiers = sorted(i.fields["bid_modifier"] for i in _by(items, "campaign_criterion") if "bid_modifier" in i.fields)
        self.assertEqual(modifiers, [1.1, 1.2])

    def test_lifecycle_refused_with_performance_maxs_words(self):
        for key, goal in (("customer_acquisition", "new-customer"), ("retention", "retention")):
            with self.subTest(key), self.assertRaises(ValueError) as caught:
                _build(_tree(_campaign(**{key: "TARGET_SPECIFIC"})))
            self.assertIn("Google only sets this on a campaign that already exists", str(caught.exception))
            self.assertIn(f"its {goal} goal", str(caught.exception))

    def test_channel_prioritization_is_a_question(self):
        self.assertEqual(steps.question("shopping_campaign", "channel_prioritization").kind, "object")

    def test_new_campaign_needs_an_ad_group(self):
        with self.assertRaisesRegex(ValueError, "ad group"):
            _build({"campaign": _campaign(), "ad_groups": []})


class BusinessLogoTests(unittest.TestCase):
    def test_new_logo_is_an_asset_linked_to_the_campaign(self):
        items = _build(_tree(_campaign(business_logo=LOGO)))
        asset = _by(items, "asset")[0]
        link = _by(items, "campaign_asset")[0]
        self.assertEqual(link.fields["field_type"], "BUSINESS_LOGO")
        self.assertEqual(link.fields["asset"], asset.key)
        self.assertEqual(link.fields["campaign"], _by(items, "campaign")[0].key)
        self.assertLess(items.index(asset), items.index(link))

    def test_logo_in_the_account_is_only_linked(self):
        items = _build(_tree(_campaign(business_logo={"asset_id": "99"})))
        self.assertEqual(_by(items, "asset"), [])
        self.assertEqual(_by(items, "campaign_asset")[0].fields["asset"], f"customers/{CID}/assets/99")

    def test_no_logo_sends_none(self):
        self.assertEqual(_by(_build(_tree()), "campaign_asset"), [])


class AdGroupTests(unittest.TestCase):
    def test_paused_product_ads_group_with_one_paused_product_ad(self):
        items = _build(_tree())
        group = _by(items, "ad_group")[0]
        self.assertEqual(group.fields["type_"], "SHOPPING_PRODUCT_ADS")
        self.assertEqual(group.fields["status"], "PAUSED")
        self.assertEqual(group.fields["cpc_bid_micros"], 800_000)
        ads = _by(items, "ad_group_ad")
        self.assertEqual(len(ads), 1)
        self.assertEqual(ads[0].fields["status"], "PAUSED")
        self.assertEqual(ads[0].fields["ad.shopping_product_ad"], {})
        self.assertEqual(ads[0].fields["ad_group"], group.key)

    def test_no_product_groups_is_one_all_products_unit_at_the_default_bid(self):
        units = _product_groups(_build(_tree()))
        self.assertEqual(len(units), 1)
        self.assertEqual(units[0].fields["listing_group.type"], "UNIT")
        self.assertEqual(units[0].fields["cpc_bid_micros"], 800_000)

    def test_product_groups_with_manual_cpc_bids(self):
        units = _product_groups(_build(_tree(None, _group(product_groups=BRANDS))))
        self.assertEqual([u.fields["listing_group.type"] for u in units], ["SUBDIVISION", "UNIT", "UNIT", "UNIT"])
        acme, zeta, rest = units[1:]
        self.assertEqual(acme.fields["cpc_bid_micros"], 1_500_000)
        self.assertIs(zeta.fields["negative"], True)
        self.assertNotIn("cpc_bid_micros", zeta.fields)
        self.assertEqual(rest.fields["cpc_bid_micros"], 800_000)
        self.assertTrue(all(u.ref == "ad_groups[0].product_groups" for u in units))

    def test_manual_cpc_needs_a_default_bid(self):
        with self.assertRaisesRegex(ValueError, "default bid"):
            _build(_tree(None, _group(default_bid=None)))

    def test_no_bids_sent_under_other_bidding(self):
        items = _build(_tree(_campaign(bidding_strategy="TARGET_SPEND"), _group(default_bid=None)))
        self.assertNotIn("cpc_bid_micros", _by(items, "ad_group")[0].fields)
        self.assertNotIn("cpc_bid_micros", _product_groups(items)[0].fields)

    def test_bids_refused_under_other_bidding(self):
        with self.assertRaisesRegex(ValueError, "Manual CPC"):
            _build(_tree(_campaign(bidding_strategy="TARGET_SPEND")))
        with self.assertRaisesRegex(ValueError, "Manual CPC"):
            _build(_tree(_campaign(bidding_strategy="TARGET_SPEND"), _group(default_bid=None, product_groups=BRANDS)))

    def test_google_order(self):
        kinds = [i.resource for i in _build(_tree())]
        self.assertEqual(kinds[:2], ["campaign_budget", "campaign"])
        at = kinds.index("ad_group")
        self.assertEqual(kinds[at:], ["ad_group", "ad_group_ad", "ad_group_criterion"])

    def test_at_most_two_ad_groups(self):
        with self.assertRaises(ValueError) as caught:
            _build(_tree(None, _group(name="A"), _group(name="B"), _group(name="C")))
        self.assertIn("at most 2 ad groups in one request (3 given)", str(caught.exception))
        self.assertIn("2 at a time (campaign_id with ad_groups)", str(caught.exception))
        with self.assertRaisesRegex(ValueError, "3 given"):
            _build({"campaign_id": "555", "ad_groups": [_group(name="A"), _group(name="B"), _group(name="C")]})

    def test_product_group_bids_mean_manual_cpc_under_an_existing_campaign(self):
        tree = {"dimension": "brand", "children": [{"value": "Acme", "bid": 1.5}, {"value": None, "excluded": True}]}
        items = _build({"campaign_id": "555", "ad_groups": [_group(default_bid=None, product_groups=tree)]})
        self.assertNotIn("cpc_bid_micros", _by(items, "ad_group")[0].fields)
        self.assertEqual(_product_groups(items)[1].fields["cpc_bid_micros"], 1_500_000)

    def test_no_bids_under_an_existing_campaign_sends_none(self):
        items = _build({"campaign_id": "555", "ad_groups": [_group(default_bid=None)]})
        self.assertNotIn("cpc_bid_micros", _product_groups(items)[0].fields)

    def test_add_ad_group_to_an_existing_campaign(self):
        items = _build({"campaign_id": "555", "ad_groups": [_group()]})
        self.assertEqual([i.resource for i in items], ["ad_group", "ad_group_ad", "ad_group_criterion"])
        self.assertEqual(items[0].fields["campaign"], f"customers/{CID}/campaigns/555")
        self.assertEqual(items[0].fields["cpc_bid_micros"], 800_000)

    def test_existing_campaign_needs_ad_groups(self):
        with self.assertRaisesRegex(ValueError, "ad groups"):
            _build({"campaign_id": "555", "ad_groups": []})


class PartRefusalTests(unittest.TestCase):
    def test_each_ad_group_and_product_tree_is_refused_by_its_place(self):
        no_rest = {"dimension": "brand", "children": [{"value": "Acme", "bid": 1.5}]}
        tree = _tree(None, _group(product_groups=no_rest), _group(name="Two", default_bid=None))
        with self.assertRaises(launch_tree.LaunchRefusal) as caught:
            _build(tree)
        refs = dict(caught.exception.refusals)
        self.assertEqual(list(refs), ["ad_groups[0].product_groups", "ad_groups[1]"])
        self.assertIn("needs a default bid", refs["ad_groups[1]"])


if __name__ == "__main__":
    unittest.main()
