"""A Performance Max launch: campaign, brand assets, one asset group with its assets, signals and product filters.

Run with: ``uv run python -m unittest tests.test_launch_performance_max``
"""

from __future__ import annotations

import unittest

from google_ads_mcp.launch import performance_max, steps
from google_ads_mcp.launch import tree as launch_tree
from tests.test_launch_images import _png
from tests.test_launch_tree import _skipping_the_rest

CID = "6584437513"
SQUARE = {"image_base64": _png(300, 300), "filename": "square.png"}
LANDSCAPE = {"image_base64": _png(600, 314), "filename": "wide.png"}
LOGO = {"image_base64": _png(128, 128, tint=9), "filename": "logo.png"}


def _campaign(**overrides) -> dict:
    answers = {
        "goal": "SALES", "conversion_goals": "ACCOUNT_DEFAULTS", "name": "Shoes - PMax",
        "bidding_strategy": "MAXIMIZE_CONVERSIONS", "locations": ["2840"],
        "eu_political_ads": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING", "business_name": "Acme Shoes",
        "logos": [LOGO], "budget_type": "DAILY", "budget_amount": 40.0, "more_settings_seen": True,
    }
    answers.update(overrides)
    return _skipping_the_rest("pmax_campaign", answers)


def _group(**overrides) -> dict:
    group = {
        "name": "All shoes", "final_urls": ["https://example.com/shoes"],
        "headlines": ["Running shoes", "Free delivery", "Shop the sale"],
        "long_headlines": ["Running shoes for every distance, delivered free"],
        "descriptions": ["All sizes in stock.", "Returns within 30 days on every pair of running shoes we sell here."],
        "landscape_images": [LANDSCAPE], "square_images": [SQUARE], "more_settings_seen": True,
    }
    group.update(overrides)
    return _skipping_the_rest("pmax_asset_group", group)


def _tree(campaign=None, group=None) -> dict:
    return {"campaign": campaign or _campaign(), "asset_groups": [group or _group()]}


def _build(tree, check_cap=True):
    return performance_max.build(CID, tree, check_cap)


def _by(items, resource):
    return [i for i in items if i.resource == resource]


def _links(items, resource="asset_group_asset"):
    return [i.fields["field_type"] for i in _by(items, resource)]


class StandardLaunchTests(unittest.TestCase):
    def setUp(self):
        self.items = _build(_tree())

    def test_registered_as_the_types_builder(self):
        self.assertIn("PERFORMANCE_MAX", launch_tree.BUILDERS)
        self.assertEqual(launch_tree.build_tree("PERFORMANCE_MAX", CID, _tree()), self.items)

    def test_campaign_is_paused_pmax_with_brand_guidelines(self):
        campaign = _by(self.items, "campaign")[0].fields
        self.assertEqual(campaign["status"], "PAUSED")
        self.assertEqual(campaign["advertising_channel_type"], "PERFORMANCE_MAX")
        self.assertIs(campaign["brand_guidelines_enabled"], True)
        self.assertEqual(campaign["maximize_conversions"], {})
        self.assertNotIn("network_settings.target_search_network", campaign)
        self.assertNotIn("targeting_setting.target_restrictions", campaign)

    def test_budget_is_new_and_unshared(self):
        budget = _by(self.items, "campaign_budget")[0].fields
        self.assertIs(budget["explicitly_shared"], False)
        self.assertEqual(budget["amount_micros"], 40_000_000)

    def test_business_name_and_logo_go_on_the_campaign(self):
        self.assertEqual(sorted(_links(self.items, "campaign_asset")), ["BUSINESS_NAME", "LOGO"])
        names = [i.fields.get("text_asset.text") for i in _by(self.items, "asset")]
        self.assertIn("Acme Shoes", names)

    def test_one_paused_asset_group_with_its_assets(self):
        groups = _by(self.items, "asset_group")
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].fields["status"], "PAUSED")
        self.assertEqual(groups[0].fields["final_urls"], ["https://example.com/shoes"])
        self.assertEqual(groups[0].fields["campaign"], _by(self.items, "campaign")[0].key)
        self.assertEqual(sorted(_links(self.items)), sorted(
            ["HEADLINE"] * 3 + ["LONG_HEADLINE", "DESCRIPTION", "DESCRIPTION", "MARKETING_IMAGE", "SQUARE_MARKETING_IMAGE"]))

    def test_google_order(self):
        # budget, assets, campaign, its brand assets, ..., asset group, its asset links (one consecutive block)
        kinds = [i.resource for i in self.items]
        self.assertEqual(kinds[0], "campaign_budget")
        campaign_at = kinds.index("campaign")
        self.assertEqual(set(kinds[1:campaign_at]), {"asset"})
        self.assertEqual(kinds[campaign_at + 1:campaign_at + 3], ["campaign_asset", "campaign_asset"])
        self.assertNotIn("asset", kinds[campaign_at:])
        group_at = kinds.index("asset_group")
        links = [k for k in kinds[group_at + 1:] if k == "asset_group_asset"]
        self.assertEqual(kinds[group_at + 1:group_at + 1 + len(links)], links)

    def test_asset_automation_defaults_are_sent(self):
        campaign = _by(self.items, "campaign")[0]
        sent = {s["asset_automation_type"]: s["asset_automation_status"] for s in campaign.fields["asset_automation_settings"]}
        self.assertEqual(sent, {
            "TEXT_ASSET_AUTOMATION": "OPTED_IN", "FINAL_URL_EXPANSION_TEXT_ASSET_AUTOMATION": "OPTED_IN",
            "GENERATE_ENHANCED_YOUTUBE_VIDEOS": "OPTED_IN", "GENERATE_IMAGE_ENHANCEMENT": "OPTED_IN",
            "AUTOMATED_VIDEO_CRAWL": "OPTED_OUT"})
        self.assertIn("asset_automation_settings", campaign.write_only)

    def test_temp_ids_are_deterministic(self):
        again = _build(_tree())
        self.assertEqual([(i.resource, i.key, i.fields) for i in again], [(i.resource, i.key, i.fields) for i in self.items])

    def test_brand_links_keep_their_own_place(self):
        refs = sorted(i.ref for i in _by(self.items, "campaign_asset"))
        self.assertEqual(refs, ["campaign.business_name", "campaign.logos[0]"])

    def test_every_item_names_its_place(self):
        self.assertTrue(all(i.ref for i in self.items))
        self.assertEqual(_by(self.items, "asset_group")[0].ref, "asset_groups[0]")


class MinimumsTests(unittest.TestCase):
    def test_short_of_a_headline(self):
        with self.assertRaisesRegex(ValueError, "headlines: 2 of at least 3"):
            _build(_tree(group=_group(headlines=["Running shoes", "Free delivery"])))

    def test_no_description_of_60_or_fewer(self):
        long = "Returns within 30 days on every pair of running shoes we sell here."
        with self.assertRaisesRegex(ValueError, "60 characters or fewer"):
            _build(_tree(group=_group(descriptions=[long, long + "!"])))

    def test_headline_over_30_names_it(self):
        with self.assertRaisesRegex(ValueError, "headline 3 is 31 characters; the most is 30"):
            _build(_tree(group=_group(headlines=["A", "B", "x" * 31])))

    def test_no_square_image(self):
        with self.assertRaisesRegex(ValueError, "square images: 0 of at least 1"):
            _build(_tree(group=_group(square_images=[])))

    def test_landscape_slot_takes_only_landscape(self):
        with self.assertRaisesRegex(ValueError, "landscape image"):
            _build(_tree(group=_group(landscape_images=[SQUARE])))

    def test_same_text_is_one_asset(self):
        items = _build(_tree(group=_group(headlines=["Running shoes", "Free delivery", "All sizes in stock."])))
        texts = [i.fields["text_asset.text"] for i in _by(items, "asset") if "text_asset.text" in i.fields]
        self.assertEqual(texts.count("All sizes in stock."), 1)

    def test_same_text_twice_in_one_field_is_refused(self):
        with self.assertRaisesRegex(ValueError, "twice"):
            _build(_tree(group=_group(headlines=["Running shoes", "Running shoes", "Free delivery"])))

    def test_business_name_needed_with_brand_guidelines(self):
        with self.assertRaisesRegex(ValueError, "business name"):
            _build(_tree(campaign=_campaign(business_name=None)))

    def test_business_name_is_checked_by_the_shared_builder(self):
        with self.assertRaisesRegex(ValueError, r": A business name is 26 characters; the most is 25\."):
            _build(_tree(campaign=_campaign(business_name="x" * 26)))

    def test_brand_assets_not_in_the_group_with_brand_guidelines(self):
        with self.assertRaisesRegex(ValueError, "brand guidelines"):
            _build(_tree(group=_group(business_name="Acme Shoes")))

    def test_brand_guidelines_off_puts_name_and_logo_in_the_group(self):
        items = _build(_tree(campaign=_campaign(brand_guidelines=False),
                             group=_group(business_name="Acme Shoes", logos=[LOGO])))
        self.assertIs(_by(items, "campaign")[0].fields["brand_guidelines_enabled"], False)
        self.assertEqual(_by(items, "campaign_asset"), [])
        self.assertIn("BUSINESS_NAME", _links(items))
        self.assertIn("LOGO", _links(items))

    def test_brand_guidelines_off_needs_them_in_the_group(self):
        with self.assertRaisesRegex(ValueError, "business name"):
            _build(_tree(campaign=_campaign(brand_guidelines=False)))

    def test_too_many_logos(self):
        with self.assertRaisesRegex(ValueError, "5"):
            _build(_tree(campaign=_campaign(logos=[{"asset_id": str(n)} for n in range(1, 7)])))


class BrandGuidelineTests(unittest.TestCase):
    def test_colours_both_or_neither(self):
        with self.assertRaisesRegex(ValueError, "both"):
            _build(_tree(campaign=_campaign(main_color="#112233")))

    def test_colour_format(self):
        with self.assertRaisesRegex(ValueError, "#rrggbb"):
            _build(_tree(campaign=_campaign(main_color="red", accent_color="#112233")))

    def test_colours_and_font_are_sent(self):
        items = _build(_tree(campaign=_campaign(main_color="#112233", accent_color="#AABBCC", font="Roboto")))
        campaign = _by(items, "campaign")[0].fields
        self.assertEqual(campaign["brand_guidelines.main_color"], "#112233")
        self.assertEqual(campaign["brand_guidelines.predefined_font_family"], "Roboto")


class SettingsTests(unittest.TestCase):
    def test_only_the_two_strategies(self):
        with self.assertRaises(ValueError) as caught:
            _build(_tree(campaign=_campaign(bidding_strategy="TARGET_SPEND")))
        self.assertIn("MAXIMIZE_CONVERSIONS", str(caught.exception))
        self.assertIn("MAXIMIZE_CONVERSION_VALUE", str(caught.exception))

    def test_text_customization_off_needs_url_expansion_off(self):
        with self.assertRaisesRegex(ValueError, "final URL expansion"):
            _build(_tree(campaign=_campaign(text_customization="OPTED_OUT")))
        _build(_tree(campaign=_campaign(text_customization="OPTED_OUT", final_url_expansion="OPTED_OUT")))

    def test_new_customers_only_needs_the_accounts_goal(self):
        for key, goal in (("customer_acquisition", "new-customer"), ("retention", "retention")):
            with self.subTest(key), self.assertRaises(ValueError) as caught:
                _build(_tree(campaign=_campaign(**{key: "TARGET_SPECIFIC"})))
            self.assertIn("Google only sets this on a campaign that already exists", str(caught.exception))
            self.assertIn("bid equally for new and existing customers", str(caught.exception))
            self.assertIn(f"its {goal} goal", str(caught.exception))

    def test_goal_ids_are_not_launch_questions(self):
        keys = {q.key for q in steps.load("pmax_campaign")}
        self.assertNotIn("new_customer_goal_id", keys)
        self.assertNotIn("retention_goal_id", keys)
        self.assertEqual(steps.question("pmax_campaign", "customer_acquisition").default, "TARGET_ALL")
        self.assertEqual(steps.question("pmax_campaign", "retention").default, "TARGET_ALL")

    def test_device_without_modifier_is_opted_out(self):
        items = _build(_tree(campaign=_campaign(devices=[{"device": "TABLET"}])))
        device = next(i for i in items if "device.type_" in i.fields)
        self.assertEqual((device.fields["device.type_"], device.fields["bid_modifier"]), ("TABLET", 0.0))

    def test_device_bid_adjustment_refused(self):
        with self.assertRaisesRegex(ValueError, "no device bid adjustments"):
            _build(_tree(campaign=_campaign(devices=[{"device": "TABLET", "bid_modifier": 1.2}])))
        _build(_tree(campaign=_campaign(devices=[{"device": "TABLET", "bid_modifier": 0}])))

    def test_schedule_bid_adjustment_refused(self):
        slot = {"day": "MONDAY", "start_hour": 9, "end_hour": 17}
        _build(_tree(campaign=_campaign(ad_schedule=[slot])))
        with self.assertRaisesRegex(ValueError, "no ad schedule bid adjustments"):
            _build(_tree(campaign=_campaign(ad_schedule=[{**slot, "bid_modifier": 1.1}])))

    def test_languages_become_criteria(self):
        items = _build(_tree(campaign=_campaign(languages=["1000"])))
        self.assertIn("languageConstants/1000", [i.fields.get("language.language_constant") for i in items])

    def test_search_only_answers_send_nothing(self):
        campaign = _campaign(snippets=[{"header": "Brands", "values": ["A", "B", "C"]}],
                             audiences=[{"user_list": "5"}], audience_mode="TARGETING", ip_exclusions=["1.2.3.4"])
        items = _build(_tree(campaign=campaign))
        self.assertFalse([i for i in items if "structured_snippet_asset.header" in i.fields or "user_list.user_list" in i.fields
                          or "ip_block.ip_address" in i.fields])

    def test_pmax_launch_sitelinks(self):
        campaign = _campaign(sitelinks=[{"link_text": "Sale", "final_urls": ["https://example.com/sale"],
                                         "start_date": "2026-11-27"}], callouts=["Free delivery"])
        items = _build(_tree(campaign=campaign))
        self.assertEqual(sorted(_links(items, "campaign_asset")), ["BUSINESS_NAME", "CALLOUT", "LOGO", "SITELINK"])
        sitelink = next(i for i in _by(items, "asset") if "sitelink_asset.link_text" in i.fields)
        self.assertEqual(sitelink.fields["sitelink_asset.start_date"], "2026-11-27")
        kinds = [i.resource for i in items]
        self.assertNotIn("asset", kinds[kinds.index("campaign"):])  # every new asset before the campaign

    def test_channel_prioritization_is_a_question(self):
        self.assertEqual(steps.question("pmax_campaign", "channel_prioritization").kind, "object")


class SignalTests(unittest.TestCase):
    def test_search_themes(self):
        items = _build(_tree(group=_group(search_themes=["trail running shoes"])))
        self.assertEqual([i.fields["search_theme.text"] for i in _by(items, "asset_group_signal")], ["trail running shoes"])

    def test_search_theme_over_ten_words(self):
        with self.assertRaisesRegex(ValueError, "10 words"):
            _build(_tree(group=_group(search_themes=["one two three four five six seven eight nine ten eleven"])))

    def test_existing_segment_becomes_an_asset_group_audience(self):
        items = _build(_tree(group=_group(audience_signals=[{"user_list": "42"}])))
        audience = _by(items, "audience")[0]
        self.assertEqual(audience.fields["scope"], "ASSET_GROUP")
        self.assertEqual(audience.fields["dimensions"][0]["audience_segments"]["segments"][0]["user_list"]["user_list"],
                         f"customers/{CID}/userLists/42")
        signal = _by(items, "asset_group_signal")[0]
        self.assertEqual(signal.fields["audience.audience"], audience.key)
        self.assertLess(items.index(audience), items.index(signal))

    def test_a_signal_names_one_segment(self):
        with self.assertRaisesRegex(ValueError, "user_list"):
            _build(_tree(group=_group(audience_signals=[{"user_list": "1", "user_interest": "2"}])))


class RetailTests(unittest.TestCase):
    def test_feed_only_needs_no_assets_or_final_url(self):
        campaign = _campaign(retail=True, merchant_id="123456", feed_label="US", business_name=None, logos=None)
        items = _build({"campaign": campaign, "asset_groups": [{"name": "Feed", "more_settings_seen": True}]})
        fields = _by(items, "campaign")[0].fields
        self.assertEqual(fields["shopping_setting.merchant_id"], 123456)
        self.assertEqual(fields["shopping_setting.feed_label"], "US")
        group = _by(items, "asset_group")[0]
        self.assertNotIn("final_urls", group.fields)
        self.assertEqual(_by(items, "asset_group_asset"), [])
        filters = _by(items, "asset_group_listing_group_filter")
        self.assertEqual([f.fields["type"] for f in filters], ["UNIT_INCLUDED"])

    def test_retail_with_one_custom_asset_needs_the_full_set(self):
        campaign = _campaign(retail=True, merchant_id="123456")
        with self.assertRaisesRegex(ValueError, "headlines: 1 of at least 3"):
            _build({"campaign": campaign, "asset_groups": [{"name": "Feed", "headlines": ["Shoes"]}]})

    def test_product_filters_need_a_feed(self):
        with self.assertRaisesRegex(ValueError, "Merchant Center"):
            _build(_tree(group=_group(listing_filters={"dimension": "brand", "children": [{"value": None}]})))


    def test_page_filters_on_a_non_retail_group(self):
        items = _build(_tree(group=_group(listing_filters={"pages": [{"url_contains": "/sale"}, {"url_contains": "/new"}]})))
        filters = _by(items, "asset_group_listing_group_filter")
        self.assertEqual([f.fields["case_value.webpage.conditions"] for f in filters],
                         [[{"url_contains": "/sale"}], [{"url_contains": "/new"}]])
        self.assertEqual({(f.fields["type"], f.fields["listing_source"]) for f in filters}, {("UNIT_INCLUDED", "WEBPAGE")})
        self.assertFalse(any("parent_listing_group_filter" in f.fields for f in filters))  # Google: page filters are roots
        retail = _campaign(retail=True, merchant_id="123456")
        with self.assertRaisesRegex(ValueError, "without a product feed"):
            _build({"campaign": retail, "asset_groups": [_group(listing_filters={"pages": [{"labels": ["sale"]}]})]})


class ExistingCampaignTests(unittest.TestCase):
    def test_adds_only_the_asset_group(self):
        items = _build({"campaign_id": "555", "asset_groups": [_group()]})
        self.assertFalse(_by(items, "campaign") or _by(items, "campaign_budget"))
        group = _by(items, "asset_group")[0]
        self.assertEqual(group.fields["campaign"], f"customers/{CID}/campaigns/555")
        self.assertEqual(group.fields["status"], "PAUSED")

    def test_new_campaign_takes_exactly_one_asset_group(self):
        with self.assertRaisesRegex(ValueError, "one asset group"):
            _build({"campaign": _campaign(), "asset_groups": [_group(), _group(name="Two")]})


class PartRefusalTests(unittest.TestCase):
    def test_each_asset_group_and_its_filters_are_refused_by_their_place(self):
        bad_filters = {"dimension": "brand", "children": [{"value": "Acme"}]}
        tree = {"campaign_id": "555", "asset_groups": [_group(listing_filters=bad_filters), _group(headlines=["One"])]}
        with self.assertRaises(launch_tree.LaunchRefusal) as caught:
            _build(tree)
        refs = dict(caught.exception.refusals)
        self.assertEqual(list(refs), ["asset_groups[0].listing_filters", "asset_groups[1]"])
        self.assertIn("headlines: 1 of at least 3", refs["asset_groups[1]"])

    def test_a_campaign_refusal_is_the_campaigns(self):
        with self.assertRaises(launch_tree.LaunchRefusal) as caught:
            _build(_tree(_campaign(main_color="#fff")))
        self.assertEqual([ref for ref, _ in caught.exception.refusals], ["campaign"])


if __name__ == "__main__":
    unittest.main()
