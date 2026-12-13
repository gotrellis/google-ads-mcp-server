"""manage_ad_groups, manage_ads and manage_keywords on the shared engine.

Run with: ``uv run python -m unittest tests.test_area_adgroups_ads_keywords``
"""

from __future__ import annotations

import json
import re
import unittest
from types import SimpleNamespace as NS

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
        AD: ("ad", {"name": "", "type_": "RESPONSIVE_SEARCH_AD", "responsive_search_ad.headlines": [{"text": "Old 1"}, {"text": "Old 2"}, {"text": "Old 3"}],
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
                      [(line["field_readable"], line["original_value_readable"], line["value_readable"]) for line in out["change_items"]])


    def test_audience_mode_keeps_the_other_dimensions(self):
        state = _state()
        state[AG][1]["targeting_setting.target_restrictions"] = [{"targeting_dimension": "TOPIC", "bid_only": True},
                                                                 {"targeting_dimension": "AUDIENCE", "bid_only": False}]
        ads = KeywordFake(state)
        _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "audience_mode": "OBSERVATION"}])
        self.assertEqual(_op(ads, "ad_group_operation")["update"]["targeting_setting"]["target_restrictions"],
                         [{"targeting_dimension": "TOPIC", "bid_only": True}, {"targeting_dimension": "AUDIENCE", "bid_only": True}])

    def test_ai_max_search_term_matching_is_the_inverse_of_googles_switch(self):
        for on, disabled in ((False, True), (True, False)):
            ads = KeywordFake(_state())
            _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "ai_max_search_term_matching": on}])
            op = _op(ads, "ad_group_operation")
            self.assertEqual((op["update"]["ai_max_ad_group_setting"]["disable_search_term_matching"],
                              op["update_mask"]["paths"]), (disabled, ["ai_max_ad_group_setting.disable_search_term_matching"]))

    def test_search_term_matching_reads_as_itself(self):
        state = _state()
        state[AG][1]["ai_max_ad_group_setting.disable_search_term_matching"] = False
        out = _call(manage_ad_groups, KeywordFake(state), items=[{"ad_group_id": "7", "ai_max_search_term_matching": "FALSE"}])
        lines = [(c["field_readable"], c["original_value_readable"], c["value_readable"]) for c in out["change_items"]]
        self.assertEqual(lines, [("AI Max search term matching", "on", "off")])

    def test_custom_parameters_empty_list_clears_them(self):
        state = _state()
        state[AG][1]["url_custom_parameters"] = [{"key": "season", "value": "winter"}]
        ads = KeywordFake(state)
        out = _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "custom_parameters": []}])
        op = _op(ads, "ad_group_operation")
        self.assertEqual((op["update"]["url_custom_parameters"], op["update_mask"]["paths"]), ([], ["url_custom_parameters"]))
        self.assertEqual([(line["original_value_readable"], line["value_readable"]) for line in out["change_items"]],
                         [("season=winter", "none")])

    def test_targets_go_in_micros(self):
        ads = KeywordFake(_state())
        out = _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "target_cpa": 12.5, "target_cpm": 3}])
        update = _op(ads, "ad_group_operation")["update"]
        self.assertEqual((update["target_cpa_micros"], update["target_cpm_micros"]), (12_500_000, 3_000_000))
        self.assertIn(("target CPA", "12.50 USD"), [(line["field_readable"], line["value_readable"]) for line in out["change_items"]])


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


IMG = f"customers/{CID}/ads/98"
VID = f"customers/{CID}/ads/97"
CAR = f"customers/{CID}/ads/96"
PROD = f"customers/{CID}/ads/95"


def _asset(n):
    return f"customers/{CID}/assets/{n}"


def _dg_state():
    return {
        **_state(),
        AD: ("ad", {**_state()[AD][1], "type_": "RESPONSIVE_SEARCH_AD"}),
        IMG: ("ad", {"type_": "DEMAND_GEN_MULTI_ASSET_AD", "final_urls": ["https://a.com"],
                     "demand_gen_multi_asset_ad.marketing_images": [{"asset": _asset(1)}],
                     "demand_gen_multi_asset_ad.square_marketing_images": [],
                     "demand_gen_multi_asset_ad.headlines": [{"text": "Old"}]}),
        VID: ("ad", {"type_": "DEMAND_GEN_VIDEO_RESPONSIVE_AD", "final_urls": ["https://a.com"],
                     "demand_gen_video_responsive_ad.descriptions": [{"text": "Old"}]}),
        CAR: ("ad", {"type_": "DEMAND_GEN_CAROUSEL_AD", "final_urls": ["https://a.com"]}),
        PROD: ("ad", {"type_": "DEMAND_GEN_PRODUCT_AD"}),
    }


def _ops(ads):
    return [next(iter(op.items())) for op in ads.requests[0]["mutate_operations"]]


class DemandGenAdTests(unittest.TestCase):
    def test_image_ad_headlines_update_in_place(self):
        ads = KeywordFake(_dg_state())
        out = _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "98", "headlines": ["New one", "New two"]}])
        op = _op(ads, "ad_operation")
        self.assertEqual(op["update_mask"], {"paths": ["demand_gen_multi_asset_ad.headlines"]})
        self.assertEqual(op["update"]["demand_gen_multi_asset_ad"]["headlines"], [{"text": "New one"}, {"text": "New two"}])
        line = out["change_items"][0]
        self.assertEqual((line["field_readable"], line["original_value_readable"], line["value_readable"]),
                         ("headlines", "Old", "New one | New two"))

    def test_demand_gen_update_lines_name_assets(self):
        state = {**_dg_state(), _asset(1): ("asset", {"name": "Hero shot"}), _asset(5): ("asset", {"name": "Sale banner"})}
        out = _call(manage_ads, KeywordFake(state), items=[{"ad_group_id": "7", "ad_id": "98", "landscape_images": [{"asset_id": "5"}]}])
        line = out["change_items"][0]
        self.assertEqual((line["original_value_readable"], line["value_readable"]), ("Hero shot", "Sale banner"))

    def test_demand_gen_create_lines_name_assets(self):
        state = {**_dg_state(), _asset(4): ("asset", {"name": "Acme logo"})}
        out = _call(manage_ads, KeywordFake(state), operation="CREATE", items=[{
            "ad_group_id": "7", "ad_type": "DEMAND_GEN_VIDEO", "business_name": "Acme", "logos": [{"asset_id": "4"}],
            "videos": ["abcdefghijk"], "final_urls": ["https://a.com"]}])
        shown = {line["field_readable"]: line["value_readable"] for line in out["change_items"]}
        self.assertEqual(shown["logos"], "Acme logo")
        self.assertEqual(shown["videos"], "new YouTube video (abcdefghijk)")

    def test_failed_name_read_keeps_resource_names(self):
        class NoAssetNames(KeywordFake):
            def search(self, customer_id, query):
                if "FROM asset" in query:
                    raise RuntimeError("quota")
                return super().search(customer_id, query)

        state = {**_dg_state(), _asset(1): ("asset", {"name": "Hero shot"})}
        out = _call(manage_ads, NoAssetNames(state), items=[{"ad_group_id": "7", "ad_id": "98", "landscape_images": [{"asset_id": "5"}]}])
        line = out["change_items"][0]
        self.assertEqual((line["original_value_readable"], line["value_readable"]), (_asset(1), _asset(5)))

    def test_image_ad_limits(self):
        with self.assertRaisesRegex(ValueError, "give 1 to 5 headlines"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "98", "headlines": list("abcdef")}])
        with self.assertRaisesRegex(ValueError, "40"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "98", "headlines": ["x" * 41]}])
        with self.assertRaisesRegex(ValueError, "landscape or square image"):  # the only landscape image, no square one
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "98", "landscape_images": []}])

    def test_a_field_the_kind_does_not_have_is_refused_in_words(self):
        with self.assertRaisesRegex(ValueError, "image ad.*long_headlines"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "98", "long_headlines": ["x"]}])
        with self.assertRaisesRegex(ValueError, "video ad.*cards"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "97", "cards": [{"asset_id": "1"}]}])
        with self.assertRaisesRegex(ValueError, "responsive search ad.*videos"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "99", "videos": ["abcdefghijk"]}])

    def test_images_are_assets_already_in_the_account(self):
        ads = KeywordFake(_dg_state())
        _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "98", "square_images": [{"asset_id": "5"}],
                                       "logos": [{"asset_id": "6"}]}])
        update = _op(ads, "ad_operation")["update"]["demand_gen_multi_asset_ad"]
        self.assertEqual(update["square_marketing_images"], [{"asset": _asset(5)}])
        self.assertEqual(update["logo_images"], [{"asset": _asset(6)}])
        with self.assertRaisesRegex(ValueError, "manage_assets"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "98",
                                                                 "square_images": [{"image_base64": "aGk=", "filename": "a.png"}]}])

    def test_video_ad_texts_can_be_cleared_and_videos_come_from_youtube(self):
        ads = KeywordFake(_dg_state())
        _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "97", "descriptions": [],
                                       "videos": ["https://youtu.be/abcdefghijk", {"asset_id": "8"}]}])
        (k1, video), (k2, ad) = _ops(ads)
        self.assertEqual((k1, k2), ("asset_operation", "ad_operation"))
        self.assertEqual(video["create"]["youtube_video_asset"], {"youtube_video_id": "abcdefghijk"})
        info = ad["update"]["demand_gen_video_responsive_ad"]
        self.assertEqual(info["descriptions"], [])
        self.assertEqual(info["videos"], [{"asset": video["create"]["resource_name"]}, {"asset": _asset(8)}])

    def test_video_ad_limits(self):
        with self.assertRaisesRegex(ValueError, "give 1 to 5 videos"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "97", "videos": []}])
        with self.assertRaisesRegex(ValueError, "give 1 to 5 logos"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "97", "logos": []}])

    def test_carousel_cards_keep_existing_ones_and_make_new_ones(self):
        ads = KeywordFake(_dg_state())
        _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "96", "headline": "Spring", "logos": [{"asset_id": "4"}],
                                       "cards": [{"asset_id": "30"},
                                                 {"headline": "Boots", "square_image": {"asset_id": "31"}}]}])
        (k1, card), (k2, ad) = _ops(ads)
        self.assertEqual((k1, k2), ("asset_operation", "ad_operation"))
        self.assertEqual(card["create"]["final_urls"], ["https://a.com"])  # the ad's own landing page
        info = ad["update"]["demand_gen_carousel_ad"]
        self.assertEqual(info["carousel_cards"], [{"asset": _asset(30)}, {"asset": card["create"]["resource_name"]}])
        self.assertEqual(info["headline"], {"text": "Spring"})
        self.assertEqual(info["logo_image"], {"asset": _asset(4)})

    def test_carousel_limits(self):
        with self.assertRaisesRegex(ValueError, "give 2 to 10 cards"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "96", "cards": [{"asset_id": "30"}]}])
        with self.assertRaisesRegex(ValueError, "give 1 to 1 logos"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "96",
                                                                 "logos": [{"asset_id": "4"}, {"asset_id": "5"}]}])

    def test_product_ad_business_name_is_a_text_asset(self):
        ads = KeywordFake(_dg_state())
        _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "95", "business_name": "Acme", "description": "Fast"}])
        info = _op(ads, "ad_operation")["update"]["demand_gen_product_ad"]
        self.assertEqual(info, {"business_name": {"text": "Acme"}, "description": {"text": "Fast"}})

    def test_new_cards_must_share_image_shapes(self):
        with self.assertRaisesRegex(ValueError, "the same shape"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "96", "cards": [
                {"headline": "A", "square_image": {"asset_id": "31"}},
                {"headline": "B", "landscape_image": {"asset_id": "32"}}]}])

    def test_image_ad_images_merged_with_the_current_ones_over_20_refused(self):
        state = _dg_state()
        state[IMG][1]["demand_gen_multi_asset_ad.marketing_images"] = [{"asset": _asset(i)} for i in range(15)]
        with self.assertRaisesRegex(ValueError, "21 images; the most is 20"):
            _call(manage_ads, KeywordFake(state), items=[{"ad_group_id": "7", "ad_id": "98",
                                                          "square_images": [{"asset_id": str(i)} for i in range(6)]}])

    def test_a_failed_read_of_the_ad_refuses_a_landing_page_change_in_words(self):
        ads = KeywordFake(_dg_state())

        def broken(customer_id, query):
            raise RuntimeError("Google is unavailable.")

        ads.search = broken
        with self.assertRaisesRegex(ValueError, "Couldn't read the ad as it is now, so nothing was sent: Google is unavailable"):
            _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "99", "final_urls": ["https://b.com"]}])
        self.assertEqual(ads.requests, [])

    def test_responsive_search_ads_unchanged(self):
        ads = KeywordFake(_dg_state())
        _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "99", "headlines": ["A", "B", "C"], "path1": "shoes"}])
        self.assertEqual(sorted(_op(ads, "ad_operation")["update_mask"]["paths"]),
                         ["responsive_search_ad.headlines", "responsive_search_ad.path1"])


RDA = f"customers/{CID}/ads/94"
VRA = f"customers/{CID}/ads/93"
ETA = f"customers/{CID}/ads/92"


def _f6_state():
    state = _dg_state()
    state[RDA] = ("ad", {"type_": "RESPONSIVE_DISPLAY_AD", "final_urls": ["https://a.com"],
                         "responsive_display_ad.marketing_images": [{"asset": _asset(1)}],
                         "responsive_display_ad.square_marketing_images": [{"asset": _asset(2)}],
                         "responsive_display_ad.headlines": [{"text": "Old"}]})
    state[VRA] = ("ad", {"type_": "VIDEO_RESPONSIVE_AD", "final_urls": ["https://a.com"]})
    state[ETA] = ("ad", {"type_": "EXPANDED_TEXT_AD", "final_urls": ["https://a.com"]})
    state[f"customers/{CID}/adGroupAds/7~92"] = ("ad_group_ad", {"status": "ENABLED"})
    return state


class ManageAdsF6Tests(unittest.TestCase):
    """Pins, ads added to existing ad groups, responsive display and video ad edits, removal, exemptions (task F6)."""

    def test_pin_and_unpin_headline(self):
        state = _dg_state()
        state[AD][1]["responsive_search_ad.headlines"] = [NS(text="Old 1", pinned_field=NS(name="HEADLINE_1")),
                                                          NS(text="Old 2", pinned_field=NS(name="HEADLINE_2")),
                                                          NS(text="Old 3", pinned_field=NS(name="UNSPECIFIED"))]
        ads = KeywordFake(state)
        _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "99", "headlines": [
            "Old 1", {"text": "Old 2", "pin": None}, {"text": "New 3", "pin": "HEADLINE_3"}]}])
        sent = _op(ads, "ad_operation")["update"]["responsive_search_ad"]["headlines"]
        self.assertEqual(sent, [{"text": "Old 1", "pinned_field": "HEADLINE_1"}, {"text": "Old 2"},
                                {"text": "New 3", "pinned_field": "HEADLINE_3"}])
        with self.assertRaisesRegex(ValueError, "HEADLINE_1, HEADLINE_2 or HEADLINE_3"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "99", "headlines": [
                "A", "B", {"text": "C", "pin": "DESCRIPTION_1"}]}])
        ads = KeywordFake(_dg_state())  # a new ad takes pins too
        _call(manage_ads, ads, operation="CREATE", items=[{"ad_group_id": "7", "headlines": [{"text": "A", "pin": "HEADLINE_1"}, "B", "C"],
                                                           "descriptions": ["D one", {"text": "D two", "pin": "DESCRIPTION_2"}],
                                                           "final_urls": ["https://a.com"]}])
        rsa = _op(ads, "ad_group_ad_operation")["create"]["ad"]["responsive_search_ad"]
        self.assertEqual(rsa["headlines"][0], {"text": "A", "pinned_field": "HEADLINE_1"})
        self.assertEqual(rsa["descriptions"][1], {"text": "D two", "pinned_field": "DESCRIPTION_2"})

    def test_add_demand_gen_image_ad_to_existing_group(self):
        ads = KeywordFake(_dg_state())
        out = _call(manage_ads, ads, operation="CREATE", items=[{
            "ad_group_id": "7", "ad_type": "DEMAND_GEN_IMAGE", "headlines": ["Warm rugs"], "descriptions": ["Hand made"],
            "business_name": "Acme", "logos": [{"asset_id": "4"}], "landscape_images": [{"asset_id": "5"}],
            "final_urls": ["https://a.com"], "tracking_template": "{lpurl}?src=dg"}])
        create = _op(ads, "ad_group_ad_operation")["create"]
        self.assertEqual((create["ad_group"], create["status"]), (AG, "PAUSED"))
        info = create["ad"]["demand_gen_multi_asset_ad"]
        self.assertEqual((info["headlines"], info["marketing_images"]), ([{"text": "Warm rugs"}], [{"asset": _asset(5)}]))
        self.assertEqual(create["ad"]["tracking_url_template"], "{lpurl}?src=dg")
        line = out["change_items"][0]
        self.assertEqual(line["primary_key_readable"], 'New ad in ad group "Runners"')
        self.assertIn("Created paused; enable it when ready.", line["warnings"])
        with self.assertRaisesRegex(ValueError, "ad_type is one of"):
            _call(manage_ads, KeywordFake(_dg_state()), operation="CREATE", items=[{"ad_group_id": "7", "ad_type": "APP"}])

    def test_add_responsive_display_ad_to_existing_group(self):
        ads = KeywordFake(_dg_state())
        _call(manage_ads, ads, operation="CREATE", items=[{
            "ad_group_id": "7", "ad_type": "RESPONSIVE_DISPLAY", "headlines": ["Warm rugs"], "long_headline": "Rugs made by hand",
            "descriptions": ["Free returns"], "business_name": "Acme", "landscape_images": [{"asset_id": "5"}],
            "square_images": [{"asset_id": "6"}], "logos": [{"asset_id": "4"}], "final_urls": ["https://a.com"]}])
        create = _op(ads, "ad_group_ad_operation")["create"]
        info = create["ad"]["responsive_display_ad"]
        self.assertEqual(create["status"], "PAUSED")
        self.assertEqual(info["long_headline"], {"text": "Rugs made by hand"})
        self.assertEqual(info["square_logo_images"], [{"asset": _asset(4)}])
        self.assertEqual(info["business_name"], "Acme")
        with self.assertRaisesRegex(ValueError, "landscape image and a square image"):
            _call(manage_ads, KeywordFake(_dg_state()), operation="CREATE", items=[{
                "ad_group_id": "7", "ad_type": "RESPONSIVE_DISPLAY", "headlines": ["A"], "long_headline": "B",
                "descriptions": ["C"], "business_name": "Acme", "landscape_images": [{"asset_id": "5"}],
                "final_urls": ["https://a.com"]}])

    def test_edit_responsive_display_ad(self):
        ads = KeywordFake(_f6_state())
        out = _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "94", "headlines": ["Warm rugs", "Free returns"],
                                             "long_headline": "Rugs made by hand", "main_color": "#112233",
                                             "accent_color": "#445566", "format": "NATIVE", "asset_enhancements": False,
                                             "final_url_suffix": "src=display"}])
        op = _op(ads, "ad_operation")
        info = op["update"]["responsive_display_ad"]
        self.assertEqual(info["headlines"], [{"text": "Warm rugs"}, {"text": "Free returns"}])
        self.assertEqual((info["main_color"], info["format_setting"]), ("#112233", "NATIVE"))
        self.assertEqual(info["control_spec"], {"enable_asset_enhancements": False})
        self.assertEqual(op["update"]["final_url_suffix"], "src=display")
        self.assertNotIn("responsive_search_ad", op["update"])
        self.assertEqual(out["change_items"][0]["entity_readable"], "Responsive display ad")
        with self.assertRaisesRegex(ValueError, "landscape image and a square image"):
            _call(manage_ads, KeywordFake(_f6_state()), items=[{"ad_group_id": "7", "ad_id": "94", "square_images": []}])
        with self.assertRaisesRegex(ValueError, "main_color and accent_color"):
            _call(manage_ads, KeywordFake(_f6_state()), items=[{"ad_group_id": "7", "ad_id": "94", "main_color": "#112233"}])
        with self.assertRaisesRegex(ValueError, "responsive display ad.*path1"):
            _call(manage_ads, KeywordFake(_f6_state()), items=[{"ad_group_id": "7", "ad_id": "94", "path1": "rugs"}])

    def test_edit_video_ad_on_a_video_campaign(self):
        ads = KeywordFake(_f6_state())
        _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "93", "long_headlines": ["Rugs made by hand"],
                                       "call_to_action": "Shop now", "breadcrumb1": "rugs"}])
        info = _op(ads, "ad_operation")["update"]["video_responsive_ad"]
        self.assertEqual(info, {"long_headlines": [{"text": "Rugs made by hand"}], "call_to_actions": [{"text": "Shop now"}],
                                "breadcrumb1": "rugs"})
        with self.assertRaisesRegex(ValueError, "10"):
            _call(manage_ads, KeywordFake(_f6_state()), items=[{"ad_group_id": "7", "ad_id": "93", "call_to_action": "x" * 11}])

    def test_demand_gen_video_call_to_action_is_an_asset(self):
        ads = KeywordFake(_f6_state())
        _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "97", "call_to_action": "SHOP_NOW", "breadcrumb2": "sale"}])
        (k1, cta), (k2, ad) = _ops(ads)
        self.assertEqual((k1, k2), ("asset_operation", "ad_operation"))
        self.assertEqual(cta["create"]["call_to_action_asset"], {"call_to_action": "SHOP_NOW"})
        info = ad["update"]["demand_gen_video_responsive_ad"]
        self.assertEqual(info["call_to_actions"], [{"asset": cta["create"]["resource_name"]}])
        self.assertEqual(info["breadcrumb2"], "sale")

    def test_unknown_ad_type_refused_in_words(self):
        with self.assertRaisesRegex(ValueError, "Google doesn't allow editing expanded text ads; pause it and create a new one."):
            _call(manage_ads, KeywordFake(_f6_state()), items=[{"ad_group_id": "7", "ad_id": "92", "headlines": ["A", "B", "C"]}])
        state = _f6_state()
        state[ETA][1]["type_"] = "UNSPECIFIED"
        with self.assertRaisesRegex(ValueError, "doesn't edit"):
            _call(manage_ads, KeywordFake(state), items=[{"ad_group_id": "7", "ad_id": "92", "final_urls": ["https://b.com"]}])
        ads = KeywordFake(_f6_state())  # pausing works on any kind
        _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "92", "status": "PAUSED"}])
        self.assertEqual(_op(ads, "ad_group_ad_operation")["update"]["status"], "PAUSED")

    def test_url_options_and_dates(self):
        ads = KeywordFake(_dg_state())
        _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "99", "mobile_final_urls": ["https://m.a.com"],
                                       "custom_parameters": [{"key": "c", "value": "1"}], "start_date": "2027-01-05",
                                       "end_date": "2027-02-01"}])
        (k1, agad), (k2, ad) = _ops(ads)
        self.assertEqual(agad["update"]["start_date_time"], "2027-01-05 00:00:00")
        self.assertEqual(agad["update"]["end_date_time"], "2027-02-01 23:59:59")
        self.assertEqual(ad["update"]["final_mobile_urls"], ["https://m.a.com"])
        self.assertEqual(ad["update"]["url_custom_parameters"], [{"key": "c", "value": "1"}])
        with self.assertRaisesRegex(ValueError, "YYYY-MM-DD"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "99", "end_date": "soon"}])

    def test_ad_asset_optimization_keeps_the_types_not_named(self):
        state = _dg_state()
        state[AGAD][1]["ad_group_ad_asset_automation_settings"] = [
            {"asset_automation_type": "GENERATE_SHORTER_YOUTUBE_VIDEOS", "asset_automation_status": "OPTED_IN"}]
        ads = KeywordFake(state)
        out = _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "99", "vertical_videos": "OPTED_OUT"}])
        op = _op(ads, "ad_group_ad_operation")
        self.assertEqual(op["update_mask"], {"paths": ["ad_group_ad_asset_automation_settings"]})
        self.assertEqual(op["update"]["ad_group_ad_asset_automation_settings"], [
            {"asset_automation_type": "GENERATE_SHORTER_YOUTUBE_VIDEOS", "asset_automation_status": "OPTED_IN"},
            {"asset_automation_type": "GENERATE_VERTICAL_YOUTUBE_VIDEOS", "asset_automation_status": "OPTED_OUT"}])
        line = out["change_items"][0]
        self.assertEqual(line["field_readable"], "Asset optimization")
        self.assertEqual((line["original_value_readable"], line["value_readable"]),
                         ("shorter videos on", "shorter videos on, vertical videos off"))
        with self.assertRaisesRegex(ValueError, "OPTED_IN or OPTED_OUT"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "99", "vertical_videos": "OFF"}])

    def test_create_builds_every_part_or_refuses_it_in_words(self):
        ads = KeywordFake(_dg_state())
        _call(manage_ads, ads, operation="CREATE", items=[{
            "ad_group_id": "7", "ad_type": "DEMAND_GEN_VIDEO", "business_name": "Acme", "logos": [{"asset_id": "4"}],
            "videos": ["abcdefghijk"], "final_urls": ["https://a.com"], "call_to_action": "SHOP_NOW", "breadcrumb1": "rugs"}])
        ops = _ops(ads)
        self.assertEqual([k for k, _ in ops], ["asset_operation", "asset_operation", "ad_group_ad_operation"])
        cta = next(op for k, op in ops if k == "asset_operation" and "call_to_action_asset" in op["create"])
        info = ops[-1][1]["create"]["ad"]["demand_gen_video_responsive_ad"]
        self.assertEqual(info["call_to_actions"], [{"asset": cta["create"]["resource_name"]}])
        self.assertEqual(info["breadcrumb1"], "rugs")
        with self.assertRaisesRegex(ValueError, "a new Demand Gen video ad doesn't take path1. It takes"):
            _call(manage_ads, KeywordFake(_dg_state()), operation="CREATE", items=[{
                "ad_group_id": "7", "ad_type": "DEMAND_GEN_VIDEO", "business_name": "Acme", "logos": [{"asset_id": "4"}],
                "videos": ["abcdefghijk"], "final_urls": ["https://a.com"], "path1": "rugs"}])
        rsa = {"ad_group_id": "7", "headlines": ["A", "B", "C"], "descriptions": ["D one", "D two"], "final_urls": ["https://a.com"]}
        with self.assertRaisesRegex(ValueError, "a new responsive search ad doesn't take long_headline"):
            _call(manage_ads, KeywordFake(_dg_state()), operation="CREATE", items=[{**rsa, "long_headline": "x"}])
        with self.assertRaisesRegex(ValueError, "path 2 needs path 1"):  # the launch's own rule
            _call(manage_ads, KeywordFake(_dg_state()), operation="CREATE", items=[{**rsa, "path2": "x"}])

    def test_app_links(self):
        ads = KeywordFake(_dg_state())
        out = _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "99", "final_app_urls": [
            {"os_type": "IOS", "url": "acme://rugs"}]}])
        self.assertEqual(_op(ads, "ad_operation")["update"]["final_app_urls"], [{"os_type": "IOS", "url": "acme://rugs"}])
        line = out["change_items"][0]
        self.assertEqual((line["field_readable"], line["value_readable"]), ("app links", "iOS: acme://rugs"))
        with self.assertRaisesRegex(ValueError, "IOS or ANDROID"):
            _call(manage_ads, KeywordFake(_dg_state()), items=[{"ad_group_id": "7", "ad_id": "99", "final_app_urls": [{"url": "x"}]}])

    def test_remove_ad(self):
        ads = KeywordFake(_dg_state())
        out = _call(manage_ads, ads, operation="REMOVE", items=[{"ad_group_id": "7", "ad_id": "99"}])
        self.assertEqual(_op(ads, "ad_group_ad_operation"), {"remove": AGAD})
        line = out["change_items"][0]
        self.assertEqual((line["operation"], line.get("permanent")), ("REMOVE", True))
        self.assertEqual(line["warnings"][0], "Removing this ad is permanent: Google can't restore it.")
        with self.assertRaisesRegex(ValueError, "takes no other change"):
            _call(manage_ads, KeywordFake(_dg_state()), operation="REMOVE", items=[{"ad_group_id": "7", "ad_id": "99", "status": "PAUSED"}])
        ads = KeywordFake(_dg_state())  # a key sent as null is not given
        _call(manage_ads, ads, operation="REMOVE", items=[{"ad_group_id": "7", "ad_id": "99", "status": None, "final_urls": None}])
        self.assertEqual(_op(ads, "ad_group_ad_operation"), {"remove": AGAD})

    def test_landing_pages_are_checked_by_the_launch_builder(self):
        for item in ({"final_urls": ["a.com"]}, {"mobile_final_urls": ["m.a.com"]}):
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, "needs a final URL starting with http"):
                _call(manage_ads, KeywordFake(_state()), items=[{"ad_group_id": "7", "ad_id": "99", **item}])

    def test_update_with_exemption(self):
        self.assertIn("exempt_policy_keys", manage_ads.TOOL.input_schema["properties"])
        ads = KeywordFake(_f6_state())
        keys = [{"policy_name": "TRADEMARKS_IN_AD_TEXT", "violating_text": "Acme"}]
        _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "94", "business_name": "Acme"}], exempt_policy_keys=keys)
        self.assertEqual(_op(ads, "ad_operation")["policy_validation_parameter"], {"exempt_policy_violation_keys": keys})


CHANNELS = "demand_gen_ad_group_settings.channel_controls"
SEVEN = ("youtube_in_stream", "youtube_in_feed", "youtube_shorts", "discover", "gmail", "display", "maps")


CAMP = f"customers/{CID}/campaigns/11"


def _channel_state(config, strategy=None, on=(), channel_type="DEMAND_GEN"):
    values = {"name": "Runners", "campaign": CAMP, f"{CHANNELS}.channel_config": config,
              **{f"{CHANNELS}.selected_channels.{c}": c in on for c in SEVEN}}
    if strategy:
        values[f"{CHANNELS}.channel_strategy"] = strategy
    return {AG: ("ad_group", values), CAMP: ("campaign", {"advertising_channel_type": channel_type})}


class ChannelTests(unittest.TestCase):
    def test_naming_one_channel_sends_all_seven_keeping_the_others(self):
        ads = KeywordFake(_channel_state("SELECTED_CHANNELS", on=("youtube_shorts", "gmail", "display")))
        out = _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "selected_channels": {"display": False}}])
        op = _op(ads, "ad_group_operation")
        self.assertEqual(sorted(op["update_mask"]["paths"]), sorted(f"{CHANNELS}.selected_channels.{c}" for c in SEVEN))
        sent = op["update"]["demand_gen_ad_group_settings"]["channel_controls"]["selected_channels"]
        self.assertEqual({c for c, v in sent.items() if v}, {"youtube_shorts", "gmail"})
        self.assertEqual(len(out["change_items"]), 7)

    def test_a_channel_change_reads_the_ad_group_once_before_the_preview(self):
        ads = KeywordFake(_channel_state("SELECTED_CHANNELS", on=("gmail", "display")))
        queries = []
        search = ads.search
        ads.search = lambda customer_id, query: queries.append(query) or search(customer_id, query)
        _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "selected_channels": {"display": False}}])
        # its campaign and channels in one read, the campaign's type, the preview's own read, the serving state
        self.assertEqual([q.split(" FROM ", 1)[1].split()[0] for q in queries], ["ad_group", "campaign", "ad_group", "ad_group"])
        self.assertIn("ad_group.campaign,", queries[0])
        self.assertIn("channel_controls.channel_config", queries[0])

    def test_from_all_channels_the_unnamed_ones_stay_on(self):
        ads = KeywordFake(_channel_state("CHANNEL_STRATEGY", "ALL_CHANNELS"))
        _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "selected_channels": {"display": False}}])
        sent = _op(ads, "ad_group_operation")["update"]["demand_gen_ad_group_settings"]["channel_controls"]["selected_channels"]
        self.assertEqual({c for c, v in sent.items() if not v}, {"display"})

    def test_from_owned_and_operated_the_unnamed_ones_are_on_except_display(self):
        ads = KeywordFake(_channel_state("CHANNEL_STRATEGY", "ALL_OWNED_AND_OPERATED_CHANNELS"))
        _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "selected_channels": {"gmail": False}}])
        sent = _op(ads, "ad_group_operation")["update"]["demand_gen_ad_group_settings"]["channel_controls"]["selected_channels"]
        self.assertEqual({c for c, v in sent.items() if not v}, {"display", "gmail"})

    def test_an_unset_strategy_is_googles_default_all_channels(self):
        ads = KeywordFake(_channel_state("UNSPECIFIED", "UNSPECIFIED"))
        _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "selected_channels": {"maps": False}}])
        sent = _op(ads, "ad_group_operation")["update"]["demand_gen_ad_group_settings"]["channel_controls"]["selected_channels"]
        self.assertEqual({c for c, v in sent.items() if not v}, {"maps"})

    def test_channels_only_on_demand_gen_ad_groups(self):
        for item in ({"channels": "ALL_CHANNELS"}, {"selected_channels": {"gmail": True}}):
            with self.assertRaisesRegex(ValueError, "search campaign; channels are only for Demand Gen ad groups"):
                _call(manage_ad_groups, KeywordFake(_channel_state("UNSPECIFIED", channel_type="SEARCH")),
                      items=[{"ad_group_id": "7", **item}])

    def test_a_strategy(self):
        ads = KeywordFake(_channel_state("SELECTED_CHANNELS", on=("gmail",)))
        _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "channels": "ALL_CHANNELS"}])
        op = _op(ads, "ad_group_operation")
        self.assertEqual(op["update_mask"], {"paths": [f"{CHANNELS}.channel_strategy"]})

    def test_refusals(self):
        with self.assertRaisesRegex(ValueError, "at least one channel"):
            _call(manage_ad_groups, KeywordFake(_channel_state("SELECTED_CHANNELS", on=("gmail",))),
                  items=[{"ad_group_id": "7", "selected_channels": {"gmail": False}}])
        with self.assertRaisesRegex(ValueError, "unknown channel"):
            _call(manage_ad_groups, KeywordFake(_channel_state("SELECTED_CHANNELS", on=("gmail",))),
                  items=[{"ad_group_id": "7", "selected_channels": {"tiktok": True}}])
        with self.assertRaisesRegex(ValueError, "ALL_CHANNELS"):
            _call(manage_ad_groups, KeywordFake(_channel_state("SELECTED_CHANNELS", on=("gmail",))),
                  items=[{"ad_group_id": "7", "channels": "SOME"}])


class AdGroupSettingTests(unittest.TestCase):
    def _lines(self, out):
        return {line["field_readable"]: line for line in out["change_items"]}

    def test_ad_group_target_roas_percent(self):
        ads = KeywordFake(_state())
        out = _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "target_roas": 400}])
        self.assertEqual(_op(ads, "ad_group_operation")["update"]["target_roas"], 4.0)
        self.assertEqual(self._lines(out)["target ROAS"]["value_readable"], "400%")
        with self.assertRaisesRegex(ValueError, "percent"):
            _call(manage_ad_groups, KeywordFake(_state()), items=[{"ad_group_id": "7", "target_roas": 4}])

    def test_cpm_bid_on_display_ad_group(self):
        state = _state()
        state[AG][1]["campaign"] = CAMP
        state[CAMP] = ("campaign", {"bidding_strategy_type": "MANUAL_CPM"})
        ads = KeywordFake(state)
        out = _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "cpm_bid": 4.5, "cpv_bid": 0.05}])
        update = _op(ads, "ad_group_operation")["update"]
        self.assertEqual((update["cpm_bid_micros"], update["cpv_bid_micros"]), (4_500_000, 50_000))
        self.assertEqual(out["change_items"][0].get("warnings") or [], [])
        state[CAMP] = ("campaign", {"bidding_strategy_type": "TARGET_CPA"})
        out = _call(manage_ad_groups, KeywordFake(state), items=[{"ad_group_id": "7", "cpm_bid": 4.5}])
        self.assertIn("ignores this bid", out["change_items"][0]["warnings"][0])

    def test_ad_rotation(self):
        ads = KeywordFake(_state())
        out = _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "ad_rotation": "ROTATE_FOREVER",
                                                   "tracking_template": "{lpurl}?a=1", "custom_parameters": [{"key": "k", "value": "v"}]}])
        update = _op(ads, "ad_group_operation")["update"]
        self.assertEqual(update["ad_rotation_mode"], "ROTATE_FOREVER")
        self.assertEqual(update["tracking_url_template"], "{lpurl}?a=1")
        self.assertEqual(self._lines(out)["ad rotation"]["value_readable"], "Do not optimize: rotate ads indefinitely")
        with self.assertRaisesRegex(ValueError, "OPTIMIZE"):
            _call(manage_ad_groups, KeywordFake(_state()), items=[{"ad_group_id": "7", "ad_rotation": "x"}])

    def test_optimized_targeting_on_demand_gen(self):
        ads = KeywordFake(_state())
        _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "optimized_targeting": True,
                                             "exclude_demographic_expansion": True, "excluded_parent_assets": ["SITELINK", "CALLOUT"]}])
        update = _op(ads, "ad_group_operation")["update"]
        self.assertEqual((update["optimized_targeting_enabled"], update["exclude_demographic_expansion"]), (True, True))
        self.assertEqual(update["excluded_parent_asset_field_types"], ["SITELINK", "CALLOUT"])
        with self.assertRaisesRegex(ValueError, "needs optimized targeting"):
            _call(manage_ad_groups, KeywordFake(_state()), items=[{"ad_group_id": "7", "optimized_targeting": False,
                                                                   "exclude_demographic_expansion": True}])

    def test_remove_ad_group_counts_ads_and_keywords(self):
        class Counting(KeywordFake):
            def search(self, customer_id, query):
                if "FROM ad_group_ad" in query:
                    return [_row("ad_group_ad", f"{AGAD}{i}", {}) for i in range(2)]
                if "FROM ad_group_criterion" in query:
                    return [_row("ad_group_criterion", f"{KW}{i}", {}) for i in range(3)]
                return super().search(customer_id, query)

        ads = Counting(_state())
        out = _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "status": "REMOVED"}])
        line = out["change_items"][0]
        self.assertEqual((line["operation"], line.get("permanent")), ("REMOVE", True))
        self.assertIn("permanent", line["warnings"][0])
        self.assertEqual(line["warnings"][1], "It also stops 2 ads and 3 keywords.")
        self.assertEqual(_op(ads, "ad_group_operation"), {"remove": AG})
        with self.assertRaisesRegex(ValueError, "takes no other change"):
            _call(manage_ad_groups, KeywordFake(_state()), items=[{"ad_group_id": "7", "status": "REMOVED", "name": "x"}])
        out = _call(manage_ad_groups, KeywordFake(_state()), items=[{"ad_group_id": "7", "status": "REMOVED", "name": None}])
        self.assertEqual(out["change_items"][0]["operation"], "REMOVE")  # a null key is not a change
        from unittest import mock

        from google_ads_mcp.tools import _area

        queries = []
        ads = Counting(_state())
        search = ads.search
        ads.search = lambda customer_id, query: queries.append(query) or search(customer_id, query)
        with mock.patch.object(_area, "STOPS_CAP", 2):  # a very large ad group: the count stops at the cap
            out = _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "status": "REMOVED"}])
        self.assertEqual(out["change_items"][0]["warnings"][1], "It also stops 2 ads and more than 2 keywords.")
        self.assertTrue(any("FROM ad_group_criterion" in q and q.endswith("LIMIT 3") for q in queries))

    def test_target_cpc_and_cpv(self):
        ads = KeywordFake(_state())
        out = _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "target_cpc": 1.25, "target_cpv": 0.04}])
        update = _op(ads, "ad_group_operation")["update"]
        self.assertEqual((update["target_cpc_micros"], update["target_cpv_micros"]), (1_250_000, 40_000))
        lines = self._lines(out)
        self.assertEqual((lines["target CPC"]["value_readable"], lines["target CPV"]["value_readable"]), ("1.25 USD", "0.04 USD"))

    def test_display_bid_dimension(self):
        ads = KeywordFake(_state())
        out = _call(manage_ad_groups, ads, items=[{"ad_group_id": "7", "display_bid_dimension": "AGE_RANGE"}])
        self.assertEqual(_op(ads, "ad_group_operation")["update"]["display_custom_bid_dimension"], "AGE_RANGE")
        self.assertEqual(self._lines(out)["Display bid applies to"]["value_readable"], "age range")
        with self.assertRaisesRegex(ValueError, "display_bid_dimension"):
            _call(manage_ad_groups, KeywordFake(_state()), items=[{"ad_group_id": "7", "display_bid_dimension": "x"}])


if __name__ == "__main__":
    unittest.main()
