"""A Demand Gen launch: campaign, ad groups with their channels and targeting, and image, video, carousel and product ads.

Run with: ``uv run python -m unittest tests.test_launch_demand_gen``
"""

from __future__ import annotations

import unittest

from google_ads_mcp.launch import demand_gen, steps
from google_ads_mcp.launch import tree as launch_tree
from tests.test_launch_images import _png
from tests.test_launch_tree import _skipping_the_rest

CID = "6584437513"
SQUARE = {"image_base64": _png(300, 300), "filename": "square.png"}
LANDSCAPE = {"image_base64": _png(600, 314), "filename": "wide.png"}
LOGO = {"image_base64": _png(128, 128, tint=9), "filename": "logo.png"}
URL = ["https://example.com/shoes"]


def _campaign(**overrides) -> dict:
    answers = {
        "goal": "SALES", "conversion_goals": "ACCOUNT_DEFAULTS", "name": "Shoes - Demand Gen",
        "bidding_strategy": "MAXIMIZE_CONVERSIONS", "eu_political_ads": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
        "budget_type": "DAILY", "budget_amount": 40.0, "more_settings_seen": True,
    }
    answers.update(overrides)
    return _skipping_the_rest("demand_gen_campaign", answers)


def _ad(**overrides) -> dict:
    ad = {"kind": "IMAGE", "final_urls": URL, "headlines": ["Running shoes"], "descriptions": ["All sizes in stock."],
          "business_name": "Acme Shoes", "logos": [LOGO], "landscape_images": [LANDSCAPE], "more_settings_seen": True}
    ad.update(overrides)
    return _skipping_the_rest("demand_gen_ad", ad)


def _video(**overrides) -> dict:
    return _ad(**{"kind": "VIDEO", "videos": ["https://youtu.be/dQw4w9WgXcQ"],
                  "long_headlines": ["Running shoes for every run"], "landscape_images": None, **overrides})


def _cards(n: int) -> list:
    return [{"square_image": {"asset_id": str(900 + i)}, "headline": f"Card {i}"} for i in range(n)]


def _carousel(**overrides) -> dict:
    return _ad(**{"kind": "CAROUSEL", "headline": "Running shoes", "description": "All sizes in stock.",
                  "cards": _cards(2), "headlines": None, "descriptions": None, "landscape_images": None, **overrides})


def _group(*ads, **overrides) -> dict:
    group = {"name": "Runners", "channels": "ALL_CHANNELS", "more_settings_seen": True}
    group.update(overrides)
    return {**_skipping_the_rest("demand_gen_ad_group", group), "ads": list(ads) or [_ad()]}


def _tree(campaign=None, *groups) -> dict:
    return {"campaign": campaign or _campaign(), "ad_groups": list(groups) or [_group()]}


def _build(tree, check_cap=True):
    return demand_gen.build(CID, tree, check_cap)


def _by(items, resource):
    return [i for i in items if i.resource == resource]


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.items = _build(_tree())
        self.campaign = _by(self.items, "campaign")[0].fields

    def test_registered_as_the_types_builder(self):
        self.assertIn("DEMAND_GEN", launch_tree.BUILDERS)
        self.assertEqual(launch_tree.build_tree("DEMAND_GEN", CID, _tree()), self.items)

    def test_paused_demand_gen_with_ad_group_level_targeting(self):
        self.assertEqual(self.campaign["advertising_channel_type"], "DEMAND_GEN")
        self.assertEqual(self.campaign["status"], "PAUSED")
        self.assertIs(self.campaign["demand_gen_campaign_settings.upgraded_targeting"], True)
        self.assertNotIn("network_settings.target_content_network", self.campaign)
        self.assertNotIn("advertising_channel_sub_type", self.campaign)

    def test_budget_is_new_and_unshared(self):
        budget = _by(self.items, "campaign_budget")[0].fields
        self.assertIs(budget["explicitly_shared"], False)
        self.assertFalse(any(q.key == "budget_source" for q in steps.load("demand_gen_campaign")))

    def test_target_cpa_is_its_own_strategy(self):
        items = _build(_tree(_campaign(bidding_strategy="TARGET_CPA", target_cpa=12.5)))
        fields = _by(items, "campaign")[0].fields
        self.assertEqual(fields["target_cpa.target_cpa_micros"], 12_500_000)
        self.assertNotIn("maximize_conversions.target_cpa_micros", fields)

    def test_target_roas_and_target_cpc_are_their_own_strategies(self):
        roas = _by(_build(_tree(_campaign(bidding_strategy="TARGET_ROAS", target_roas=350))), "campaign")[0].fields
        self.assertEqual(roas["target_roas.target_roas"], 3.5)
        cpc = _by(_build(_tree(_campaign(bidding_strategy="TARGET_CPC", target_cpc=0.4))), "campaign")[0].fields
        self.assertEqual(cpc["target_cpc.target_cpc_micros"], 400_000)

    def test_maximize_strategies_take_no_target(self):
        answers = _campaign(bidding_strategy="MAXIMIZE_CONVERSIONS", target_cpa=12.5)
        fields = _by(_build(_tree(answers)), "campaign")[0].fields
        self.assertEqual(fields["maximize_conversions"], {})

    def test_target_cpa_needs_its_target(self):
        with self.assertRaisesRegex(ValueError, "still needs: target_cpa"):
            _build(_tree(_campaign(bidding_strategy="TARGET_CPA")))

    def test_manual_cpc_refused(self):
        with self.assertRaisesRegex(ValueError, "^Manual CPC bidding isn't offered"):
            _build(_tree(_campaign(bidding_strategy="MANUAL_CPC")))

    def test_new_customers_only_refused(self):
        with self.assertRaisesRegex(ValueError, "already exists"):
            _build(_tree(_campaign(customer_acquisition="TARGET_SPECIFIC")))

    def test_device_opt_out_only(self):
        items = _build(_tree(_campaign(devices=[{"device": "TABLET"}])))
        device = [i for i in _by(items, "campaign_criterion") if "device.type_" in i.fields][0]
        self.assertEqual(device.fields["bid_modifier"], 0.0)
        with self.assertRaisesRegex(ValueError, "no device bid adjustments"):
            _build(_tree(_campaign(devices=[{"device": "TABLET", "bid_modifier": 1.2}])))

    def test_campaign_level_locations_languages_and_radius(self):
        answers = _campaign(upgraded_targeting=False, locations=["2840"], languages=["1000"],
                            radius_targets=[{"radius": 10, "latitude": 40.7, "longitude": -74.0}])
        items = _build(_tree(answers))
        self.assertIs(_by(items, "campaign")[0].fields["demand_gen_campaign_settings.upgraded_targeting"], False)
        criteria = [i.fields for i in _by(items, "campaign_criterion")]
        self.assertIn("geoTargetConstants/2840", [c.get("location.geo_target_constant") for c in criteria])
        self.assertTrue(any("proximity.radius" in c for c in criteria))
        self.assertTrue(any("language.language_constant" in c for c in criteria))

    def test_campaign_locations_asked_only_at_campaign_level(self):
        keys = {q.key for q in steps.applicable("demand_gen_campaign", _campaign())}
        self.assertNotIn("locations", keys)
        keys = {q.key for q in steps.applicable("demand_gen_campaign", _campaign(upgraded_targeting=False))}
        self.assertTrue({"locations", "languages", "radius_targets"} <= keys)

    def test_product_feed_sets_merchant_center(self):
        items = _build(_tree(_campaign(product_feed=True, merchant_id="123456", feed_label="US")))
        fields = _by(items, "campaign")[0].fields
        self.assertEqual(fields["shopping_setting.merchant_id"], 123456)
        self.assertEqual(fields["shopping_setting.feed_label"], "US")

    def test_channel_prioritization_is_a_question(self):
        self.assertTrue(steps.question("demand_gen_campaign", "channel_prioritization"))


class AdGroupTests(unittest.TestCase):
    def test_one_ad_group_with_an_image_ad(self):
        items = _build(_tree())
        group = _by(items, "ad_group")[0]
        self.assertEqual(group.fields["status"], "PAUSED")
        self.assertEqual(group.fields["demand_gen_ad_group_settings.channel_controls.channel_strategy"], "ALL_CHANNELS")
        self.assertIs(group.fields["optimized_targeting_enabled"], True)
        self.assertNotIn("type_", group.fields)
        ad = _by(items, "ad_group_ad")[0]
        self.assertEqual(ad.fields["status"], "PAUSED")
        self.assertEqual(ad.fields["ad_group"], group.key)
        self.assertEqual(ad.fields["ad.demand_gen_multi_asset_ad.headlines"], [{"text": "Running shoes"}])
        self.assertEqual(ad.fields["ad.demand_gen_multi_asset_ad.business_name"], "Acme Shoes")
        self.assertEqual(ad.fields["ad.final_urls"], URL)
        self.assertEqual(ad.ref, "ad_groups[0].ads[0]")

    def test_selected_channels_send_all_seven(self):
        items = _build(_tree(None, _group(channels="SELECTED", selected_channels=["YOUTUBE_SHORTS", "DISCOVER"])))
        fields = _by(items, "ad_group")[0].fields
        picked = {k.rsplit(".", 1)[-1]: v for k, v in fields.items() if ".selected_channels." in k}
        self.assertEqual(len(picked), 7)
        self.assertEqual({k for k, v in picked.items() if v}, {"youtube_shorts", "discover"})

    def test_selected_channels_as_one_string_is_refused_in_words(self):
        with self.assertRaisesRegex(ValueError, "selected_channels is a list"):
            _build(_tree(None, _group(channels="SELECTED", selected_channels="YOUTUBE_SHORTS")))

    def test_a_demographic_without_its_type_is_refused_in_words(self):
        with self.assertRaisesRegex(ValueError, "each demographic to exclude is"):
            _build(_tree(None, _group(demographics=[{"value": "AGE_RANGE_18_24"}])))

    def test_channels_are_never_chosen_for_the_person(self):
        question = steps.question("demand_gen_ad_group", "channels")
        self.assertIsNone(question.default)
        self.assertTrue(question.required)

    def test_ad_group_locations_languages_audiences_and_demographics(self):
        group = _group(locations=["2840"], languages=["1000"], audiences=[{"user_list": "77"}, {"custom_audience": "88"}],
                       demographics=[{"type": "AGE_RANGE", "value": "AGE_RANGE_18_24"}])
        criteria = [i.fields for i in _by(_build(_tree(None, group)), "ad_group_criterion")]
        self.assertIn("geoTargetConstants/2840", [c.get("location.geo_target_constant") for c in criteria])
        self.assertIn(f"customers/{CID}/userLists/77", [c.get("user_list.user_list") for c in criteria])
        self.assertIn(f"customers/{CID}/customAudiences/88", [c.get("custom_audience.custom_audience") for c in criteria])
        self.assertTrue(any(c.get("age_range.type_") == "AGE_RANGE_18_24" and c.get("negative") for c in criteria))

    def test_audiences_built_by_the_shared_builder(self):
        group = _group(audiences=[{"user_interest": "80432"}, {"user_list": "78", "bid_modifier": 1.2}])
        criteria = _by(_build(_tree(None, group)), "ad_group_criterion")
        self.assertEqual([(c.name, c.fields.get("user_interest.user_interest_category") or c.fields.get("user_list.user_list"))
                          for c in criteria], [
            ("audience user interest 80432 in ad group 'Runners'", f"customers/{CID}/userInterests/80432"),
            ("audience user list 78 in ad group 'Runners'", f"customers/{CID}/userLists/78")])
        self.assertNotIn("bid_modifier", criteria[1].fields)  # Demand Gen takes no audience bid adjustment
        with self.assertRaisesRegex(ValueError, "^user_list must be digits"):
            _build(_tree(None, _group(audiences=[{"user_list": "abc"}])))

    def test_radius_at_ad_group_level_refused(self):
        group = _group(locations=[{"radius": 10, "latitude": 40.7, "longitude": -74.0}])
        with self.assertRaisesRegex(ValueError, "radius targeting is campaign level only"):
            _build(_tree(None, group))

    def test_ad_group_locations_refused_when_the_campaign_sets_them(self):
        campaign = _campaign(upgraded_targeting=False, locations=["2840"])
        with self.assertRaisesRegex(ValueError, "campaign sets locations"):
            _build(_tree(campaign, _group(locations=["2826"])))

    def test_an_ad_group_needs_an_ad(self):
        group = _group()
        group["ads"] = []
        with self.assertRaisesRegex(ValueError, "at least one ad"):
            _build(_tree(None, group))


class AdTests(unittest.TestCase):
    def test_image_ad_needs_a_landscape_or_square_image(self):
        with self.assertRaisesRegex(ValueError, "landscape or square"):
            _build(_tree(None, _group(_ad(landscape_images=None, portrait_images=[{"asset_id": "5"}]))))

    def test_image_ad_headlines_over_30_are_not_refused(self):
        items = _build(_tree(None, _group(_ad(headlines=["Running shoes for every distance, free"]))))
        self.assertEqual(len(_by(items, "ad_group_ad")), 1)

    def test_image_ad_needs_a_headline(self):
        with self.assertRaisesRegex(ValueError, "still needs: headlines"):
            _build(_tree(None, _group(_ad(headlines=None))))

    def test_final_url_with_asset_in_it_is_still_compared(self):
        ad = _by(_build(_tree(None, _group(_ad(final_urls=["https://x.com/assets/p"])))), "ad_group_ad")[0]
        self.assertNotIn("ad.final_urls", ad.write_only)
        self.assertIn("ad.demand_gen_multi_asset_ad.marketing_images", ad.write_only)

    def test_image_ad_headline_over_40_refused(self):
        with self.assertRaisesRegex(ValueError, "the most is 40"):
            _build(_tree(None, _group(_ad(headlines=["Shoes", "x" * 41]))))

    def test_new_image_is_created_before_the_ad(self):
        items = _build(_tree())
        made = [i for i in _by(items, "asset") if "image_asset.data" in i.fields]
        self.assertEqual(len(made), 2)  # the landscape image and the logo
        self.assertLess(items.index(made[-1]), items.index(_by(items, "ad_group_ad")[0]))
        ad = _by(items, "ad_group_ad")[0].fields
        wide = next(i for i in made if i.fields["name"] == "wide.png")
        self.assertEqual(ad["ad.demand_gen_multi_asset_ad.marketing_images"], [{"asset": wide.key}])

    def test_video_ad(self):
        items = _build(_tree(None, _group(_video())))
        video = [i for i in _by(items, "asset") if "youtube_video_asset.youtube_video_id" in i.fields][0]
        self.assertEqual(video.fields["youtube_video_asset.youtube_video_id"], "dQw4w9WgXcQ")
        ad = _by(items, "ad_group_ad")[0].fields
        self.assertEqual(ad["ad.demand_gen_video_responsive_ad.videos"], [{"asset": video.key}])
        self.assertEqual(ad["ad.demand_gen_video_responsive_ad.business_name"], {"text": "Acme Shoes"})

    def test_video_ad_with_no_text_builds(self):
        video = _video(headlines=None, long_headlines=None, descriptions=None)
        ad = _by(_build(_tree(None, _group(video))), "ad_group_ad")[0].fields
        self.assertNotIn("ad.demand_gen_video_responsive_ad.headlines", ad)
        self.assertEqual(ad["ad.demand_gen_video_responsive_ad.business_name"], {"text": "Acme Shoes"})

    def test_video_ad_text_over_five_refused(self):
        with self.assertRaisesRegex(ValueError, "0 to 5 long headlines"):
            _build(_tree(None, _group(_video(long_headlines=[f"Long {i}" for i in range(6)]))))

    def test_video_ad_without_logo_refused(self):
        with self.assertRaisesRegex(ValueError, "still needs: logos"):
            _build(_tree(None, _group(_video(logos=None))))

    def test_video_ad_takes_at_most_five_videos(self):
        with self.assertRaisesRegex(ValueError, "1 to 5 videos"):
            _build(_tree(None, _group(_video(videos=[f"https://youtu.be/dQw4w9WgXc{i}" for i in range(6)]))))

    def test_carousel_ad_makes_its_cards(self):
        items = _build(_tree(None, _group(_carousel())))
        cards = [i for i in _by(items, "asset") if "demand_gen_carousel_card_asset.headline" in i.fields]
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0].fields["demand_gen_carousel_card_asset.square_marketing_image_asset"],
                         f"customers/{CID}/assets/900")
        self.assertEqual(cards[0].fields["final_urls"], URL)
        ad = _by(items, "ad_group_ad")[0].fields
        self.assertEqual(ad["ad.demand_gen_carousel_ad.carousel_cards"], [{"asset": c.key} for c in cards])

    def test_carousel_with_one_card_refused(self):
        with self.assertRaisesRegex(ValueError, "2 to 10 cards"):
            _build(_tree(None, _group(_carousel(cards=_cards(1)))))

    def test_carousel_with_a_feed_refused(self):
        campaign = _campaign(product_feed=True, merchant_id="123456")
        with self.assertRaisesRegex(ValueError, "product feed"):
            _build(_tree(campaign, _group(_carousel())))

    def test_carousel_card_image_must_already_be_in_the_account(self):
        cards = [{"square_image": SQUARE, "headline": "One"}, *_cards(1)]
        with self.assertRaisesRegex(ValueError, "already be in the account.*manage_assets"):
            _build(_tree(None, _group(_carousel(cards=cards))))

    def test_carousel_card_takes_landscape_and_square_together(self):
        cards = [{"landscape_image": {"asset_id": str(800 + i)}, "square_image": {"asset_id": str(900 + i)},
                  "headline": f"Card {i}"} for i in range(2)]
        items = _build(_tree(None, _group(_carousel(cards=cards))))
        card = [i for i in _by(items, "asset") if "demand_gen_carousel_card_asset.headline" in i.fields][0].fields
        self.assertEqual(card["demand_gen_carousel_card_asset.marketing_image_asset"], f"customers/{CID}/assets/800")
        self.assertEqual(card["demand_gen_carousel_card_asset.square_marketing_image_asset"],
                         f"customers/{CID}/assets/900")

    def test_carousel_card_with_only_a_portrait_image_refused(self):
        cards = [{"portrait_image": {"asset_id": "700"}, "headline": "One"}, *_cards(1)]
        with self.assertRaisesRegex(ValueError, "needs a landscape_image or a square_image"):
            _build(_tree(None, _group(_carousel(cards=cards))))

    def test_carousel_cards_must_share_their_shapes(self):
        cards = [{"landscape_image": {"asset_id": "800"}, "headline": "One"}, *_cards(1)]
        with self.assertRaisesRegex(ValueError, "the same shape"):
            _build(_tree(None, _group(_carousel(cards=cards))))

    def test_carousel_cards_sharing_one_shape_pass(self):
        """Google's rule is one aspect ratio across the cards: a card may carry another shape beside the shared one."""
        cards = [{"landscape_image": {"asset_id": "800"}, "square_image": {"asset_id": "801"}, "headline": "One"},
                 *_cards(1)]
        _build(_tree(None, _group(_carousel(cards=cards))))

    def test_product_ad_with_the_feed_gets_all_products(self):
        campaign = _campaign(product_feed=True, merchant_id="123456")
        product = _ad(kind="PRODUCT", headline="Running shoes", description="All sizes in stock.", final_urls=None,
                      headlines=None, descriptions=None, landscape_images=None)
        items = _build(_tree(campaign, _group(product)))
        ad = _by(items, "ad_group_ad")[0].fields
        self.assertEqual(ad["ad.demand_gen_product_ad.headline"], {"text": "Running shoes"})
        groups = [i for i in _by(items, "ad_group_criterion") if "listing_group.type" in i.fields]
        self.assertEqual([g.fields["listing_group.type"] for g in groups], ["UNIT"])

    def test_product_ad_without_a_feed_refused(self):
        product = _ad(kind="PRODUCT", headline="Running shoes", description="All sizes in stock.")
        with self.assertRaisesRegex(ValueError, "product feed"):
            _build(_tree(None, _group(product)))


class ExistingCampaignTests(unittest.TestCase):
    def test_adds_the_ad_group_with_its_ads(self):
        items = _build({"campaign_id": "555", "ad_groups": [_group()]})
        self.assertFalse(_by(items, "campaign") or _by(items, "campaign_budget"))
        group = _by(items, "ad_group")[0]
        self.assertEqual(group.fields["campaign"], f"customers/{CID}/campaigns/555")
        self.assertEqual(len(_by(items, "ad_group_ad")), 1)


class PartRefusalTests(unittest.TestCase):
    def test_each_ad_group_ad_and_product_tree_is_refused_by_its_place(self):
        campaign = _campaign(product_feed=True, merchant_id="123456")
        bad_groups = {"dimension": "brand", "children": [{"value": "Acme"}]}
        tree = _tree(campaign, _group(_ad(), _carousel(), product_groups=bad_groups), _group(channels="SOME"))
        with self.assertRaises(launch_tree.LaunchRefusal) as caught:
            _build(tree)
        refs = dict(caught.exception.refusals)
        self.assertEqual(list(refs), ["ad_groups[0].product_groups", "ad_groups[0].ads[1]", "ad_groups[1]"])
        self.assertIn("carousel ads aren't available", refs["ad_groups[0].ads[1]"])

    def test_an_ad_group_that_is_not_an_object_is_refused_in_words(self):
        for bad in ("Runners", 0, "", []):  # falsy ones too: not read as an empty group missing its name
            with self.subTest(bad=bad), self.assertRaises(launch_tree.LaunchRefusal) as caught:
                _build({"campaign_id": "555", "ad_groups": [_group(), bad]})
            self.assertEqual(caught.exception.refusals,
                             [("ad_groups[1]", "Ad group 2 must be an object holding its answers.")])

    def test_an_ad_that_is_not_an_object_is_refused_in_words(self):
        with self.assertRaises(launch_tree.LaunchRefusal) as caught:
            _build({"campaign_id": "555", "ad_groups": [_group(_ad(), "Shoes")]})
        self.assertEqual(caught.exception.refusals,
                         [("ad_groups[0].ads[1]", "Ad 2 in ad group 'Runners' must be an object holding its answers.")])


if __name__ == "__main__":
    unittest.main()
