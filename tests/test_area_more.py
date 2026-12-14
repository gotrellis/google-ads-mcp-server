"""manage_asset_groups, manage_product_groups, manage_assets, manage_experiments, manage_labels,
manage_label_associations.

Run with: ``uv run python -m unittest tests.test_area_more``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace as NS

from google_ads_mcp.tools import (
    manage_ads,
    manage_asset_groups,
    manage_assets,
    manage_experiments,
    manage_label_associations,
    manage_labels,
    manage_product_groups,
)
from tests.test_engine import CID, FakeAds, _client


def _call(tool, ads, client=None, **args):
    return json.loads(tool.call(client or _client(ads), {"customer_id": CID, "_account_currency": "USD", **args})[0].text)


def _ops(ads):
    return ads.requests[0]["mutate_operations"]


class AssetGroupTests(unittest.TestCase):
    def test_status_and_assets(self):
        ag = f"customers/{CID}/assetGroups/5"
        ads = FakeAds({ag: ("asset_group", {"name": "Rugs", "status": "ENABLED"})})
        _call(manage_asset_groups, ads, items=[{"asset_group_id": "5", "status": "PAUSED"}])
        self.assertEqual(_ops(ads)[0]["asset_group_operation"]["update"], {"resource_name": ag, "status": "PAUSED"})

    def test_placing_assets_points_to_manage_assets(self):
        for key in ("add_asset_id", "remove_asset_id"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "manage_assets \\(level ASSET_GROUP\\)"):
                _call(manage_asset_groups, FakeAds({}), items=[{"asset_group_id": "5", key: "77", "field_type": "HEADLINE"}])


class ProductGroupTests(unittest.TestCase):
    def test_bid_on_a_product_group(self):
        key = f"customers/{CID}/adGroupCriteria/7~88"
        ads = FakeAds({key: ("ad_group_criterion", {"display_name": "Wool rugs", "cpc_bid_micros": 500_000, "negative": False})})
        out = _call(manage_product_groups, ads, items=[{"ad_group_id": "7", "criterion_id": "88", "cpc_bid": 0.6}])
        self.assertEqual(out["change_items"][0]["original_value_readable"], "0.50 USD")

    def test_an_excluded_product_group_has_no_bid(self):
        key = f"customers/{CID}/adGroupCriteria/7~88"
        ads = FakeAds({key: ("ad_group_criterion", {"display_name": "Wool rugs", "cpc_bid_micros": 0, "negative": True})})
        with self.assertRaisesRegex(ValueError, "excluded"):
            _call(manage_product_groups, ads, items=[{"ad_group_id": "7", "criterion_id": "88", "cpc_bid": 0.6}])


class AssetTests(unittest.TestCase):
    def test_a_new_callout_on_a_campaign_is_one_atomic_create_and_link(self):
        ads = FakeAds({})
        out = _call(manage_assets, ads, items=[{"kind": "CALLOUT", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11",
                                                "callout_text": "Free shipping"}])
        self.assertEqual(_ops(ads)[0]["asset_operation"]["create"]["callout_asset"], {"callout_text": "Free shipping"})
        self.assertEqual(_ops(ads)[1]["campaign_asset_operation"]["create"]["field_type"], "CALLOUT")
        self.assertIn("Free shipping", [line["value_readable"] for line in out["change_items"]])

    def test_sitelink_needs_text_and_url(self):
        with self.assertRaisesRegex(ValueError, "link_text"):
            _call(manage_assets, FakeAds({}), items=[{"kind": "SITELINK", "action": "ADD", "level": "ACCOUNT", "final_url": "https://a.com"}])

    def test_remove_a_link(self):
        key = f"customers/{CID}/campaignAssets/11~77~CALLOUT"
        ads = FakeAds({key: ("campaign_asset", {"status": "ENABLED"})})
        _call(manage_assets, ads, items=[{"kind": "CALLOUT", "action": "REMOVE", "level": "CAMPAIGN", "campaign_id": "11", "asset_id": "77"}])
        self.assertEqual(_ops(ads)[0]["campaign_asset_operation"], {"remove": key})


class AssetEditTests(unittest.TestCase):
    """Edits in place, link pauses, and the promotion, price, call, lead form, business name and page feed kinds."""

    SITELINK = f"customers/{CID}/assets/77"

    def _state(self, **extra):
        return {self.SITELINK: ("asset", {"sitelink_asset.link_text": "Shop", "sitelink_asset.description1": "Old copy",
                                          "sitelink_asset.description2": "Two", "final_urls": ["https://a.com"],
                                          "name": "", "text_asset.text": "", "youtube_video_asset.youtube_video_title": ""}),
                f"customers/{CID}/campaigns/11": ("campaign", {"name": "Brand", "advertising_channel_type": "SEARCH",
                                                               "brand_guidelines_enabled": False}), **extra}

    def test_update_sitelink_keeps_asset_id(self):
        ads = FakeAds(self._state())
        args = {"items": [{"kind": "SITELINK", "action": "UPDATE", "level": "ACCOUNT", "asset_id": "77",
                           "description1": "Free returns"}]}
        out = _call(manage_assets, ads, **args)
        op = _ops(ads)[0]["asset_operation"]
        self.assertEqual(len(_ops(ads)), 1)  # no new asset, no unlink
        self.assertEqual(op["update"], {"resource_name": self.SITELINK, "sitelink_asset": {"description1": "Free returns"}})
        self.assertEqual(op["update_mask"], {"paths": ["sitelink_asset.description1"]})
        line = out["change_items"][0]
        self.assertEqual((line["primary_key_readable"], line["field_readable"], line["original_value_readable"],
                          line["value_readable"]), ('Sitelink "Shop"', "description 1", "Old copy", "Free returns"))
        done = _call(manage_assets, ads, **args, validate_only=False, checksum=out["checksum"])
        self.assertEqual(done["results"][0]["outcome"], "applied")
        self.assertEqual(done["results"][0]["item_key"], self.SITELINK)

    def test_an_image_or_business_name_is_replaced_not_edited(self):
        for kind, extra in (("IMAGE", {"image_base64": "abc"}), ("VIDEO", {"youtube_video_id": "dQw4w9WgXcQ"}),
                            ("BUSINESS_NAME", {"business_name": "Acme"})):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "replace it: add a new one and remove the old link"):
                _call(manage_assets, FakeAds(self._state()), items=[{"kind": kind, "action": "UPDATE", "level": "ACCOUNT",
                                                                      "asset_id": "77", **extra}])

    def test_an_image_is_renamed_and_declared_made_with_ai(self):
        ads = FakeAds(self._state())
        out = _call(manage_assets, ads, items=[{"kind": "IMAGE", "action": "UPDATE", "level": "ACCOUNT", "asset_id": "77",
                                                "name": "Hero", "ai_generated": True}])
        self.assertEqual(_ops(ads)[0]["asset_operation"]["update"]["synthetic_content_info"],
                         {"advertiser_attestation": {"status": "IS_SYNTHETIC", "source": "ADVERTISER_ATTESTED"}})
        self.assertIn(("made with AI", "Yes"), [(ln["field_readable"], ln["value_readable"]) for ln in out["change_items"]])
        self.assertNotIn("ADVERTISER_ATTESTED", str(out["change_items"]))

    def test_pause_link(self):
        link = f"customers/{CID}/campaignAssets/11~77~SITELINK"
        ads = FakeAds(self._state(**{link: ("campaign_asset", {"status": "ENABLED"})}))
        out = _call(manage_assets, ads, items=[{"kind": "SITELINK", "action": "PAUSE", "level": "CAMPAIGN",
                                                "campaign_id": "11", "asset_id": "77"}])
        op = _ops(ads)[0]["campaign_asset_operation"]
        self.assertEqual((op["update"], op["update_mask"]), ({"resource_name": link, "status": "PAUSED"}, {"paths": ["status"]}))
        line = out["change_items"][0]
        self.assertEqual((line["primary_key_readable"], line["original_value_readable"], line["value_readable"]),
                         ('Sitelink "Shop" on campaign "Brand"', "Enabled", "Paused"))
        account = f"customers/{CID}/customerAssets/77~CALLOUT"
        ads = FakeAds(self._state(**{account: ("customer_asset", {"status": "PAUSED"})}))
        _call(manage_assets, ads, items=[{"kind": "CALLOUT", "action": "ENABLE", "level": "ACCOUNT", "asset_id": "77"}])
        self.assertEqual(_ops(ads)[0]["customer_asset_operation"]["update"], {"resource_name": account, "status": "ENABLED"})

    def test_an_asset_in_an_asset_group_is_not_paused_here(self):
        with self.assertRaisesRegex(ValueError, "manage_asset_groups"):
            _call(manage_assets, FakeAds({}), items=[{"kind": "ASSET", "action": "PAUSE", "level": "ASSET_GROUP",
                                                      "asset_group_id": "5", "asset_id": "77", "field_type": "HEADLINE"}])

    def test_promotion_percent_off_with_dates(self):
        ads = FakeAds(self._state())
        out = _call(manage_assets, ads, items=[{
            "kind": "PROMOTION", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11", "promotion_target": "Running shoes",
            "percent_off": 20, "occasion": "BLACK_FRIDAY", "start_date": "2026-11-27", "end_date": "2026-11-30",
            "final_urls": ["https://a.com/sale"]}])
        create = _ops(ads)[0]["asset_operation"]["create"]
        self.assertEqual(create["promotion_asset"], {"promotion_target": "Running shoes", "percent_off": 200_000,
                                                     "occasion": "BLACK_FRIDAY", "start_date": "2026-11-27",
                                                     "end_date": "2026-11-30"})
        self.assertEqual(_ops(ads)[1]["campaign_asset_operation"]["create"]["field_type"], "PROMOTION")
        shown = {ln["field_readable"]: ln["value_readable"] for ln in out["change_items"]}
        self.assertEqual((shown["discount"], shown["occasion"], shown["start date"]), ("20%", "Black friday", "2026-11-27"))
        self.assertEqual(out["change_items"][0]["primary_key_readable"], 'Promotion "20% off Running shoes" on campaign "Brand"')
        with self.assertRaisesRegex(ValueError, "percent_off or money_amount_off, not both"):
            _call(manage_assets, FakeAds(self._state()), items=[{
                "kind": "PROMOTION", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11", "promotion_target": "Shoes",
                "percent_off": 20, "money_amount_off": 10, "final_urls": ["https://a.com"]}])

    def test_promotion_amount_off_is_in_the_account_currency(self):
        ads = FakeAds(self._state())
        out = _call(manage_assets, ads, items=[{"kind": "PROMOTION", "action": "ADD", "level": "ACCOUNT",
                                                "promotion_target": "Shoes", "money_amount_off": 15,
                                                "final_urls": ["https://a.com"]}])
        self.assertEqual(_ops(ads)[0]["asset_operation"]["create"]["promotion_asset"]["money_amount_off"],
                         {"currency_code": "USD", "amount_micros": 15_000_000})
        self.assertIn(("discount", "15.00 USD"), [(ln["field_readable"], ln["value_readable"]) for ln in out["change_items"]])

    def test_price_three_offers_minimum(self):
        offer = {"header": "Trail", "description": "Grippy soles", "price": 89.99, "final_url": "https://a.com/trail"}
        item = {"kind": "PRICE", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11", "price_type": "PRODUCT_CATEGORIES",
                "language_code": "en"}
        with self.assertRaisesRegex(ValueError, "3 to 8 offers"):
            _call(manage_assets, FakeAds(self._state()), items=[{**item, "offers": [offer, offer]}])
        ads = FakeAds(self._state())
        out = _call(manage_assets, ads, items=[{**item, "offers": [offer, {**offer, "header": "Road"}, {**offer, "header": "Kids"}]}])
        offers = _ops(ads)[0]["asset_operation"]["create"]["price_asset"]["price_offerings"]
        self.assertEqual(offers[0]["price"], {"currency_code": "USD", "amount_micros": 89_990_000})
        prices = next(ln["value_readable"] for ln in out["change_items"] if ln["field_readable"] == "prices")
        self.assertIn("Trail (Grippy soles): 89.99 USD", prices)

    def test_a_price_list_read_back_as_googles_json_counts_as_applied(self):
        from google_ads_mcp.tools import _engine

        asked = [{"header": "Trail", "price": {"currency_code": "USD", "amount_micros": 89_990_000}, "final_url": "https://a.com"}]
        read = [{"header": "Trail", "price": {"currency_code": "USD", "amount_micros": "89990000"}, "final_url": "https://a.com"}]
        self.assertTrue(_engine._same(asked, read))
        slot = [{"day_of_week": "MONDAY", "start_hour": 0, "start_minute": "ZERO", "end_hour": 9, "end_minute": "ZERO"}]
        self.assertTrue(_engine._same(slot, [{k: v for k, v in slot[0].items() if k != "start_hour"}]))
        self.assertFalse(_engine._same(asked, [{**read[0], "header": "Road"}]))

    def test_business_name_on_brand_guidelines_campaign(self):
        pmax = f"customers/{CID}/campaigns/12"
        state = self._state(**{pmax: ("campaign", {"name": "Spring", "advertising_channel_type": "PERFORMANCE_MAX",
                                                   "brand_guidelines_enabled": True})})
        ads = FakeAds(state)
        out = _call(manage_assets, ads, items=[{"kind": "BUSINESS_NAME", "action": "ADD", "level": "CAMPAIGN",
                                                "campaign_id": "12", "business_name": "Acme Shoes"}])
        self.assertEqual(_ops(ads)[0]["asset_operation"]["create"]["text_asset"], {"text": "Acme Shoes"})
        link = _ops(ads)[1]["campaign_asset_operation"]["create"]
        self.assertEqual((link["campaign"], link["field_type"]), (pmax, "BUSINESS_NAME"))
        self.assertEqual(out["change_items"][0]["primary_key_readable"], 'Business name "Acme Shoes" on campaign "Spring"')
        state[pmax][1]["brand_guidelines_enabled"] = False
        with self.assertRaisesRegex(ValueError, "manage_asset_groups"):
            _call(manage_assets, FakeAds(state), items=[{"kind": "BUSINESS_NAME", "action": "ADD", "level": "CAMPAIGN",
                                                         "campaign_id": "12", "business_name": "Acme Shoes"}])

    def test_a_lead_form_goes_on_a_campaign_only(self):
        with self.assertRaisesRegex(ValueError, "A lead form goes on a campaign"):
            _call(manage_assets, FakeAds({}), items=[{"kind": "LEAD_FORM", "action": "ADD", "level": "ACCOUNT"}])

    def test_a_call_asset_names_its_conversion_action_on_an_edit(self):
        action = f"customers/{CID}/conversionActions/5"
        ads = FakeAds(self._state(**{f"customers/{CID}/assets/78": ("asset", {"call_asset.phone_number": "555 0100",
                                                                               "call_asset.call_conversion_action": ""}),
                                     action: ("conversion_action", {"name": "Phone calls"})}))
        out = _call(manage_assets, ads, items=[{"kind": "CALL", "action": "UPDATE", "level": "ACCOUNT", "asset_id": "78",
                                                "conversion_action_id": "5"}])
        line = out["change_items"][0]
        self.assertEqual((line["primary_key_readable"], line["value_readable"]),
                         ('Call asset "555 0100"', 'conversion action "Phone calls"'))

    def test_the_same_image_twice_in_one_spot_is_linked_once(self):
        from tests.test_media import png

        data = _b64(png(1200, 1200))
        ads = FakeAds(_media_state(**{f"customers/{CID}/assets/71": ("asset", {
            "name": "hero", "image_asset.full_size.width_pixels": 1200, "image_asset.full_size.height_pixels": 1200})}))
        _call(manage_assets, ads, items=[
            *({"kind": "IMAGE", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11", "image_base64": data,
               "image_filename": "a.png"} for _ in range(2)),
            *({"kind": "IMAGE", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11", "asset_id": "71"} for _ in range(2))])
        self.assertEqual([next(iter(op)) for op in _ops(ads)],
                         ["asset_operation", "campaign_asset_operation", "campaign_asset_operation"])

    def test_the_same_existing_asset_twice_in_an_asset_group_is_linked_once(self):
        ads = FakeAds(self._state())
        _call(manage_assets, ads, items=[{"kind": "ASSET", "action": "ADD", "level": "ASSET_GROUP", "asset_group_id": "5",
                                          "asset_id": "71", "field_type": "HEADLINE"}] * 2)
        self.assertEqual([next(iter(op)) for op in _ops(ads)], ["asset_group_asset_operation"])

    def test_a_lead_form_not_found_says_so(self):
        with self.assertRaisesRegex(ValueError, "^Lead form 80 was not found in this account.$"):
            _call(manage_assets, self._lead_form(), items=[{"kind": "LEAD_FORM", "action": "UPDATE", "level": "CAMPAIGN",
                                                            "campaign_id": "11", "asset_id": "80", "fields": ["EMAIL"]}])

    def _lead_form(self):
        form = f"customers/{CID}/assets/79"
        return FakeAds(self._state(**{form: ("asset", {"lead_form_asset.headline": "Get a quote", "lead_form_asset.fields": [
            {"input_type": "FULL_NAME"}, {"input_type": "EMAIL"}]})}))

    def test_lead_form_questions_are_reordered_not_added(self):
        item = {"kind": "LEAD_FORM", "action": "UPDATE", "level": "CAMPAIGN", "campaign_id": "11", "asset_id": "79"}
        ads = self._lead_form()
        out = _call(manage_assets, ads, items=[{**item, "fields": ["EMAIL", "FULL_NAME"]}])
        self.assertEqual(_ops(ads)[0]["asset_operation"]["update"]["lead_form_asset"]["fields"],
                         [{"input_type": "EMAIL"}, {"input_type": "FULL_NAME"}])
        self.assertEqual(out["change_items"][0]["value_readable"], "email, full name")
        with self.assertRaisesRegex(ValueError, "Google only reorders a lead form's questions; to add or remove one, "
                                                "replace the form: add a new one and remove the old link."):
            _call(manage_assets, self._lead_form(), items=[{**item, "fields": ["EMAIL", "FULL_NAME", "PHONE_NUMBER"]}])

    def test_a_call_conversion_action_turns_on_its_reporting_state(self):
        from google_ads_mcp import settings

        fields, _ = settings.call({"country_code": "US", "phone_number": "555 0100", "conversion_action_id": "5"}, CID)
        self.assertEqual(fields["call_asset.call_conversion_reporting_state"], "USE_RESOURCE_LEVEL_CALL_CONVERSION_ACTION")
        with self.assertRaisesRegex(ValueError, "USE_RESOURCE_LEVEL_CALL_CONVERSION_ACTION"):
            settings.call({"conversion_action_id": "5", "call_conversions": "DISABLED"}, CID, partial=True)

    def test_a_new_page_feed_with_its_pages_on_a_campaign(self):
        ads = FakeAds(self._state())
        out = _call(manage_assets, ads, items=[{"kind": "PAGE_FEED", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11",
                                                "name": "Sale pages", "urls": ["https://a.com/sale", "https://a.com/new"]}])
        kinds = [next(iter(op)) for op in _ops(ads)]
        self.assertEqual(kinds, ["asset_set_operation", "asset_operation", "asset_operation", "asset_set_asset_operation",
                                 "asset_set_asset_operation", "campaign_asset_set_operation"])
        feed = _ops(ads)[0]["asset_set_operation"]["create"]
        self.assertEqual((feed["name"], feed["type_"]), ("Sale pages", "PAGE_FEED"))
        self.assertEqual(_ops(ads)[5]["campaign_asset_set_operation"]["create"],
                         {"campaign": f"customers/{CID}/campaigns/11", "asset_set": feed["resource_name"]})
        named = [ln["primary_key_readable"] for ln in out["change_items"]]
        self.assertIn('URL https://a.com/sale in page feed "Sale pages"', named)
        self.assertIn('Page feed "Sale pages" on campaign "Brand"', named)
        temp = [feed["resource_name"], *(op["asset_operation"]["create"]["resource_name"] for op in _ops(ads)[1:3])]
        self.assertEqual(len(set(temp)), 3)

    def test_a_page_comes_out_of_a_feed(self):
        key = f"customers/{CID}/assetSetAssets/9~78"
        ads = FakeAds({key: ("asset_set_asset", {"status": "ENABLED"})})
        _call(manage_assets, ads, items=[{"kind": "PAGE_FEED", "action": "REMOVE", "level": "ACCOUNT", "asset_set_id": "9",
                                          "asset_id": "78"}])
        self.assertEqual(_ops(ads)[0]["asset_set_asset_operation"], {"remove": key})


class ExperimentTests(unittest.TestCase):
    def test_promote_is_reported_as_running_at_google(self):
        key = f"customers/{CID}/experiments/3"
        ads = FakeAds({key: ("experiment", {"name": "Broad test", "status": "ENABLED"})})
        service = NS(promote_experiment=lambda **kw: NS(), end_experiment=lambda **kw: NS())
        client = NS(get_service=lambda name: service if name == "ExperimentService" else ads)
        proposal = _call(manage_experiments, ads, client, operation="PROMOTE", items=[{"experiment_id": "3"}])
        self.assertIn("promote", proposal["change_items"][0]["value_readable"].lower())
        done = _call(manage_experiments, ads, client, operation="PROMOTE", items=[{"experiment_id": "3"}],
                     validate_only=False, checksum=proposal["checksum"])
        self.assertEqual(done["results"][0]["outcome"], "unknown")
        self.assertIn("background", done["results"][0]["reason"])

    def test_a_refused_end_reads_as_googles_words(self):
        from google.ads.googleads.errors import GoogleAdsException

        from tests.test_engine import _google_refusal

        class Rpc:  # a real RpcError's repr runs to hundreds of characters before Google's message
            def __repr__(self):
                return "<_InactiveRpcError of RPC that terminated with: " + "debug " * 60 + ">"

        def refuse(**kw):
            raise GoogleAdsException(Rpc(), None, _google_refusal(("The experiment has already ended.", None, None, None)).failure, "r")

        key = f"customers/{CID}/experiments/3"
        ads = FakeAds({key: ("experiment", {"name": "Broad test", "status": "ENABLED"})})
        service = NS(end_experiment=refuse)
        client = NS(get_service=lambda name: service if name == "ExperimentService" else ads)
        proposal = _call(manage_experiments, ads, client, operation="END", items=[{"experiment_id": "3"}])
        done = _call(manage_experiments, ads, client, operation="END", items=[{"experiment_id": "3"}],
                     validate_only=False, checksum=proposal["checksum"])
        self.assertEqual(done["results"][0]["outcome"], "not_applied")
        self.assertIn("The experiment has already ended.", done["results"][0]["reason"])
        self.assertNotIn("GoogleAdsFailure", done["results"][0]["reason"])


class LabelTests(unittest.TestCase):
    def test_create_a_label_with_googles_inputs(self):
        ads = FakeAds({})
        _call(manage_labels, ads, operation="CREATE", name="Q1 test", background_color="#FF5733", description="Test")
        self.assertEqual(_ops(ads)[0]["label_operation"]["create"],
                         {"name": "Q1 test", "text_label": {"background_color": "#FF5733", "description": "Test"}})

    def test_associate_a_label_with_a_campaign_and_remove_it(self):
        ads = FakeAds({f"customers/{CID}/campaignLabels/11~9": ("campaign_label", {"label": "x"})})
        _call(manage_label_associations, ads, operation="CREATE", association_type="CAMPAIGN", resource_id="11", label_id="9")
        self.assertEqual(_ops(ads)[0]["campaign_label_operation"]["create"],
                         {"campaign": f"customers/{CID}/campaigns/11", "label": f"customers/{CID}/labels/9"})
        ads2 = FakeAds({f"customers/{CID}/campaignLabels/11~9": ("campaign_label", {"label": "x"})})
        _call(manage_label_associations, ads2, operation="REMOVE", association_type="CAMPAIGN", resource_id="11", label_id="9")
        self.assertEqual(_ops(ads2)[0]["campaign_label_operation"], {"remove": f"customers/{CID}/campaignLabels/11~9"})

    def test_a_label_link_is_named_by_the_label_and_the_campaign_not_their_ids(self):
        ads = FakeAds({
            f"customers/{CID}/labels/9": ("label", {"name": "qore-test"}),
            f"customers/{CID}/campaigns/11": ("campaign", {"name": "qore-search-campaign"}),
        })
        out = _call(manage_label_associations, ads, operation="CREATE", association_type="CAMPAIGN", resource_id="11", label_id="9")
        self.assertEqual(out["change_items"][0]["primary_key_readable"], 'Label "qore-test" on campaign "qore-search-campaign"')

    def test_a_label_link_falls_back_to_ids_when_the_names_cant_be_read(self):
        out = _call(manage_label_associations, FakeAds({}), operation="CREATE", association_type="AD_GROUP_CRITERION",
                    resource_id="7~88", label_id="9")
        self.assertEqual(out["change_items"][0]["primary_key_readable"], "Label 9 on keyword 7~88")


class NamedByNameTests(unittest.TestCase):
    """Cards name items as a person knows them, not by their ids."""

    def test_an_existing_callout_on_a_campaign(self):
        ads = FakeAds({f"customers/{CID}/assets/77": ("asset", {"callout_asset.callout_text": "Free shipping"}),
                       f"customers/{CID}/campaigns/11": ("campaign", {"name": "Brand"})})
        out = _call(manage_assets, ads, items=[{"kind": "CALLOUT", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11",
                                                "asset_id": "77"}])
        self.assertEqual(out["change_items"][0]["primary_key_readable"], 'Callout "Free shipping" on campaign "Brand"')

    def test_a_new_ad_names_its_ad_group(self):
        ads = FakeAds({f"customers/{CID}/adGroups/7": ("ad_group", {"name": "Wool rugs"})})
        out = _call(manage_ads, ads, operation="CREATE", items=[{"ad_group_id": "7", "headlines": ["A", "B", "C"],
                                                                 "descriptions": ["D one", "D two"], "final_urls": ["https://a.com"]}])
        self.assertEqual(out["change_items"][0]["primary_key_readable"], 'New ad in ad group "Wool rugs"')

    def test_a_link_removed_by_its_resource_name_is_named_for_each_kind(self):
        ads = FakeAds({f"customers/{CID}/labels/9": ("label", {"name": "qore-test"}),
                       f"customers/{CID}/adGroupCriteria/7~88": ("ad_group_criterion", {"keyword.text": "wool rug"}),
                       **{f"customers/{CID}/{link}": (resource, {"label": "x"}) for link, resource in (
                           ("campaignLabels/11~9", "campaign_label"), ("adGroupCriterionLabels/7~88~9", "ad_group_criterion_label"),
                           ("customerLabels/9", "customer_label"))}})
        for kind, link, named in (
            ("CAMPAIGN", "campaignLabels/11~9", 'Label "qore-test" on campaign 11'),
            ("AD_GROUP_CRITERION", "adGroupCriterionLabels/7~88~9", 'Label "qore-test" on keyword "wool rug"'),
            ("CUSTOMER", "customerLabels/9", 'Label "qore-test" on the account'),
        ):
            out = _call(manage_label_associations, ads, operation="REMOVE", association_type=kind,
                        association_resource_name=f"customers/{CID}/{link}")
            self.assertEqual(out["change_items"][0]["primary_key_readable"], named)

    def test_a_malformed_link_name_is_refused(self):
        for kind, link in (("CAMPAIGN", "campaignLabels/9"), ("AD_GROUP_CRITERION", "adGroupCriterionLabels/88~9")):
            with self.assertRaises(ValueError):
                _call(manage_label_associations, FakeAds({}), operation="REMOVE", association_type=kind,
                      association_resource_name=f"customers/{CID}/{link}")

    def test_enum_values_read_as_words_and_a_persons_text_is_left_alone(self):
        from google_ads_mcp.tools._engine import _readable
        self.assertEqual(_readable("bidding_strategy_type", "TARGET_CPA", "USD"), "Target CPA")
        self.assertEqual(_readable("keyword.match_type", "EXACT", "USD"), "Exact")
        self.assertEqual(_readable("name", "SALE", "USD"), "SALE")


class PinnedCopyTests(unittest.TestCase):
    """New copy replaces the whole list; a headline that stays keeps its pin, and a pin is never lost unseen."""

    def setUp(self):
        self.ad = f"customers/{CID}/ads/55"
        headlines = [NS(text="Free returns", pinned_field=NS(name="HEADLINE_1")), NS(text="Wool rugs", pinned_field=NS(name="UNSPECIFIED")),
                     NS(text="Made by hand", pinned_field=NS(name="UNSPECIFIED"))]
        self.ads = FakeAds({self.ad: ("ad", {"type_": "RESPONSIVE_SEARCH_AD", "responsive_search_ad.headlines": headlines})})

    def _update(self, headlines):
        return _call(manage_ads, self.ads, items=[{"ad_group_id": "7", "ad_id": "55", "headlines": headlines}])

    def test_a_headline_that_stays_keeps_its_pin(self):
        out = self._update(["Free returns", "Wool rugs", "Made by hand", "Ships in 2 days"])
        sent = _ops(self.ads)[0]["ad_operation"]["update"]["responsive_search_ad"]["headlines"]
        self.assertEqual(sent[0], {"text": "Free returns", "pinned_field": "HEADLINE_1"})
        self.assertEqual(sent[3], {"text": "Ships in 2 days"})
        line = out["change_items"][0]
        self.assertIn("Free returns (pinned to headline 1)", line["original_value_readable"])
        self.assertIn("Free returns (pinned to headline 1)", line["value_readable"])

    def test_dropping_a_pinned_headline_shows_on_the_card(self):
        out = self._update(["Wool rugs", "Made by hand", "Ships in 2 days"])
        line = out["change_items"][0]
        self.assertIn("pinned to headline 1", line["original_value_readable"])
        self.assertNotIn("pinned", line["value_readable"])


def _b64(data: bytes) -> str:
    import base64

    return base64.b64encode(data).decode()


SEARCH = f"customers/{CID}/campaigns/11"
GROUP = f"customers/{CID}/assetGroups/5"


def _media_state(**extra):
    return {SEARCH: ("campaign", {"name": "Summer Sale", "advertising_channel_type": "SEARCH"}),
            GROUP: ("asset_group", {"name": "Spring PMax"}), **extra}


class MediaAssetTests(unittest.TestCase):
    def test_a_new_image_on_a_search_campaign_is_one_atomic_create_and_link(self):
        from tests.test_media import png

        data = png(1200, 1200)
        preview = FakeAds(_media_state())
        out = _call(manage_assets, preview, items=[
            {"kind": "IMAGE", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11",
             "image_base64": _b64(data), "image_filename": "summer-hero.png"}])
        ops = _ops(preview)
        self.assertEqual(ops[0]["asset_operation"]["create"]["image_asset"], {"data": data})
        self.assertEqual(ops[1]["campaign_asset_operation"]["create"]["field_type"], "AD_IMAGE")
        self.assertEqual(out["change_items"][0]["primary_key_readable"], 'Image "summer-hero.png" (square) on campaign "Summer Sale"')

    def test_a_new_image_carries_its_made_with_ai_answer(self):
        from tests.test_media import png

        ads = FakeAds(_media_state())
        out = _call(manage_assets, ads, items=[
            {"kind": "IMAGE", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11",
             "image_base64": _b64(png(1200, 1200)), "image_filename": "hero.png", "ai_generated": True}])
        self.assertEqual(_ops(ads)[0]["asset_operation"]["create"]["synthetic_content_info"],
                         {"advertiser_attestation": {"status": "IS_SYNTHETIC", "source": "ADVERTISER_ATTESTED"}})
        self.assertIn(("made with AI", "Yes"), [(ln["field_readable"], ln["value_readable"]) for ln in out["change_items"]])

    def test_image_bytes_never_appear_in_change_items_or_the_answer(self):
        from tests.test_media import png

        data = png(1200, 1200)
        out = _call(manage_assets, FakeAds(_media_state()), items=[
            {"kind": "IMAGE", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11",
             "image_base64": _b64(data), "image_filename": "summer-hero.png"}])
        text = json.dumps(out)
        self.assertNotIn(_b64(data)[:24], text)
        self.assertNotIn("IHDR", text)

    def test_the_field_type_follows_the_image_shape_in_an_asset_group(self):
        from tests.test_media import png

        ads = FakeAds(_media_state())
        _call(manage_assets, ads, items=[
            {"kind": "IMAGE", "action": "ADD", "level": "ASSET_GROUP", "asset_group_id": "5", "image_base64": _b64(png(1200, 628)), "image_filename": "a.png"},
            {"kind": "IMAGE", "action": "ADD", "level": "ASSET_GROUP", "asset_group_id": "5", "image_base64": _b64(png(1200, 1200)), "image_filename": "b.png"}])
        links = [op["asset_group_asset_operation"]["create"]["field_type"] for op in _ops(ads) if "asset_group_asset_operation" in op]
        self.assertEqual(links, ["MARKETING_IMAGE", "SQUARE_MARKETING_IMAGE"])

    def test_asset_creates_come_before_asset_group_links_and_removes(self):
        from tests.test_media import png

        old = f"customers/{CID}/assets/70"
        ads = FakeAds(_media_state(**{
            old: ("asset", {"name": "old", "image_asset.full_size.width_pixels": 1200, "image_asset.full_size.height_pixels": 1200}),
            f"customers/{CID}/assetGroupAssets/5~70~SQUARE_MARKETING_IMAGE": ("asset_group_asset", {"status": "ENABLED"})}))
        _call(manage_assets, ads, items=[
            {"kind": "IMAGE", "action": "REMOVE", "level": "ASSET_GROUP", "asset_group_id": "5", "asset_id": "70"},
            {"kind": "IMAGE", "action": "ADD", "level": "ASSET_GROUP", "asset_group_id": "5", "image_base64": _b64(png(1200, 1200)), "image_filename": "new.png"}])
        kinds = [next(iter(op)) for op in _ops(ads)]
        self.assertEqual(kinds, ["asset_operation", "asset_group_asset_operation", "asset_group_asset_operation"])

    def test_a_video_from_a_youtube_link(self):
        ads = FakeAds(_media_state())
        _call(manage_assets, ads, items=[{"kind": "VIDEO", "action": "ADD", "level": "ASSET_GROUP", "asset_group_id": "5",
                                          "youtube_video_id": "https://youtu.be/dQw4w9WgXcQ"}])
        self.assertEqual(_ops(ads)[0]["asset_operation"]["create"]["youtube_video_asset"], {"youtube_video_id": "dQw4w9WgXcQ"})
        self.assertEqual(_ops(ads)[1]["asset_group_asset_operation"]["create"]["field_type"], "YOUTUBE_VIDEO")

    def test_a_video_on_a_search_campaign_is_refused(self):
        with self.assertRaisesRegex(ValueError, "Search campaigns can't use videos"):
            _call(manage_assets, FakeAds(_media_state()), items=[{"kind": "VIDEO", "action": "ADD", "level": "CAMPAIGN",
                                                                  "campaign_id": "11", "youtube_video_id": "dQw4w9WgXcQ"}])

    def test_an_existing_headline_links_to_an_asset_group(self):
        ads = FakeAds(_media_state(**{f"customers/{CID}/assets/77": ("asset", {"text_asset.text": "Soft wool rugs"})}))
        out = _call(manage_assets, ads, items=[{"kind": "ASSET", "action": "ADD", "level": "ASSET_GROUP", "asset_group_id": "5",
                                                "asset_id": "77", "field_type": "HEADLINE"}])
        self.assertEqual(_ops(ads)[0]["asset_group_asset_operation"]["create"],
                         {"asset_group": GROUP, "asset": f"customers/{CID}/assets/77", "field_type": "HEADLINE"})
        self.assertEqual(out["change_items"][0]["primary_key_readable"], 'Asset "Soft wool rugs" as headline in asset group "Spring PMax"')

    def test_image_base64_without_bytes_points_to_chat(self):
        for item in ({"image_upload_id": "abc"}, {"image_base64": "not base64!!"}):
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, "attached in chat"):
                _call(manage_assets, FakeAds(_media_state()), items=[
                    {"kind": "IMAGE", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11", **item}])

    def test_preview_lists_media_by_item_index(self):
        img = f"customers/{CID}/assets/71"
        ads = FakeAds(_media_state(**{img: ("asset", {"name": "hero", "image_asset.full_size.url": "https://tpc.googlesyndication.com/simgad/1",
                                                      "image_asset.full_size.width_pixels": 1200, "image_asset.full_size.height_pixels": 628})}))
        out = _call(manage_assets, ads, items=[
            {"kind": "SITELINK", "action": "ADD", "level": "ACCOUNT", "link_text": "Shop", "final_url": "https://a.com"},
            {"kind": "VIDEO", "action": "ADD", "level": "ASSET_GROUP", "asset_group_id": "5", "youtube_video_id": "dQw4w9WgXcQ"},
            {"kind": "IMAGE", "action": "ADD", "level": "ASSET_GROUP", "asset_group_id": "5", "asset_id": "71"}])
        self.assertEqual(out["media"], [
            {"item_index": 1, "kind": "VIDEO", "name": "YouTube dQw4w9WgXcQ", "image_url": None, "youtube_video_id": "dQw4w9WgXcQ"},
            {"item_index": 2, "kind": "IMAGE", "name": "hero", "image_url": "https://tpc.googlesyndication.com/simgad/1", "youtube_video_id": None}])

    def test_a_refused_video_reads_plainly(self):
        from google_ads_mcp.tools import _errors

        for code in ("YOUTUBE_VIDEO_REMOVED", "YOUTUBE_VIDEO_TOO_SHORT", "DUPLICATE_ASSET"):
            self.assertIn(code, _errors.FIXES)
        self.assertIn("private", _errors.FIXES["YOUTUBE_VIDEO_REMOVED"])
        self.assertIn("list_media", _errors.FIXES["DUPLICATE_ASSET"])


PMAX = f"customers/{CID}/campaigns/12"


class _MediaAds(FakeAds):
    """FakeAds that also answers the rule reads: an asset group's links, a campaign's images, its recent spend."""

    def __init__(self, state, group_links=(), campaign_images=0, spend=1_000_000):
        super().__init__(state)
        self.group_links, self.campaign_images, self.spend = list(group_links), campaign_images, spend

    def search(self, customer_id, query):
        if "asset_group_asset.asset_group =" in query:
            return [NS(asset_group_asset=NS(field_type=NS(name=ft), asset=f"customers/{CID}/assets/{a}"))
                    for ft, a in self.group_links]
        if "campaign_asset.campaign =" in query:
            return [NS(campaign_asset=NS(asset=f"customers/{CID}/assets/{i}")) for i in range(self.campaign_images)]
        if "metrics.cost_micros" in query:
            return [NS(metrics=NS(cost_micros=self.spend))]
        return super().search(customer_id, query)


FULL_GROUP = [("MARKETING_IMAGE", "71"), ("SQUARE_MARKETING_IMAGE", "70"), ("LOGO", "72")]


def _square(asset_id):
    return {f"customers/{CID}/assets/{asset_id}": ("asset", {"name": "old", "image_asset.full_size.width_pixels": 1200,
                                                           "image_asset.full_size.height_pixels": 1200})}


class MediaRuleTests(unittest.TestCase):
    def _new_square(self):
        from tests.test_media import png

        return {"kind": "IMAGE", "action": "ADD", "level": "ASSET_GROUP", "asset_group_id": "5",
                "image_base64": _b64(png(1200, 1200)), "image_filename": "new.png"}

    def test_removing_the_only_square_image_is_refused_with_the_way_around(self):
        ads = _MediaAds(_media_state(**_square("70")), group_links=FULL_GROUP)
        with self.assertRaisesRegex(ValueError, "no square image.*same call"):
            _call(manage_assets, ads, items=[{"kind": "IMAGE", "action": "REMOVE", "level": "ASSET_GROUP",
                                              "asset_group_id": "5", "asset_id": "70"}])

    def test_an_old_image_under_todays_minimum_can_be_removed(self):
        small = {f"customers/{CID}/assets/73": ("asset", {"name": "old", "image_asset.full_size.width_pixels": 250,
                                                          "image_asset.full_size.height_pixels": 250}),
                 f"customers/{CID}/assetGroupAssets/5~73~SQUARE_MARKETING_IMAGE": ("asset_group_asset", {"status": "ENABLED"})}
        ads = _MediaAds(_media_state(**small), group_links=[*FULL_GROUP, ("SQUARE_MARKETING_IMAGE", "73")])
        _call(manage_assets, ads, items=[{"kind": "IMAGE", "action": "REMOVE", "level": "ASSET_GROUP", "asset_group_id": "5",
                                          "asset_id": "73"}])
        self.assertEqual(_ops(ads), [{"asset_group_asset_operation": {
            "remove": f"customers/{CID}/assetGroupAssets/5~73~SQUARE_MARKETING_IMAGE"}}])
        with self.assertRaisesRegex(ValueError, "at least 300×300"):  # it still can't be placed again
            _call(manage_assets, _MediaAds(_media_state(**small), group_links=FULL_GROUP), items=[
                {"kind": "IMAGE", "action": "ADD", "level": "ASSET_GROUP", "asset_group_id": "5", "asset_id": "73"}])

    def test_a_feed_only_asset_group_can_drop_its_last_image(self):
        state = _media_state(**_square("70"), **{
            GROUP: ("asset_group", {"name": "Spring PMax", "campaign": PMAX}),
            PMAX: ("campaign", {"name": "Spring", "advertising_channel_type": "PERFORMANCE_MAX", "brand_guidelines_enabled": True,
                                "shopping_setting.merchant_id": 123}),
            f"customers/{CID}/assetGroupAssets/5~70~SQUARE_MARKETING_IMAGE": ("asset_group_asset", {"status": "ENABLED"})})
        item = {"kind": "IMAGE", "action": "REMOVE", "level": "ASSET_GROUP", "asset_group_id": "5", "asset_id": "70"}
        out = _call(manage_assets, _MediaAds(state, group_links=[("SQUARE_MARKETING_IMAGE", "70")]), items=[item])
        self.assertEqual(out["status"], "PROPOSED")
        state[PMAX][1]["shopping_setting.merchant_id"] = 0  # not retail: the group needs its square image
        with self.assertRaisesRegex(ValueError, "no square image"):
            _call(manage_assets, _MediaAds(state, group_links=[("SQUARE_MARKETING_IMAGE", "70")]), items=[item])

    def test_replacing_the_only_square_image_in_one_call_is_allowed_and_kept_together(self):
        ads = _MediaAds(_media_state(**_square("70"), **{
            f"customers/{CID}/assetGroupAssets/5~70~SQUARE_MARKETING_IMAGE": ("asset_group_asset", {"status": "ENABLED"})}),
            group_links=FULL_GROUP)
        out = _call(manage_assets, ads, items=[
            {"kind": "IMAGE", "action": "REMOVE", "level": "ASSET_GROUP", "asset_group_id": "5", "asset_id": "70"},
            self._new_square()])
        self.assertIs(out["keep_together"], True)

    def test_an_independent_add_is_not_kept_together(self):
        out = _call(manage_assets, _MediaAds(_media_state(), group_links=FULL_GROUP), items=[self._new_square()])
        self.assertNotIn("keep_together", out)

    def test_a_21st_image_or_6th_logo_is_refused(self):
        images = [("MARKETING_IMAGE", str(100 + i)) for i in range(10)] + [("SQUARE_MARKETING_IMAGE", str(200 + i)) for i in range(10)]
        with self.assertRaisesRegex(ValueError, "20 images"):
            _call(manage_assets, _MediaAds(_media_state(), group_links=[*images, ("LOGO", "72")]), items=[self._new_square()])
        from tests.test_media import png

        logos = [("LOGO", str(300 + i)) for i in range(5)]
        with self.assertRaisesRegex(ValueError, "5 logos"):
            _call(manage_assets, _MediaAds(_media_state(), group_links=[*FULL_GROUP[:2], *logos]), items=[
                {"kind": "LOGO", "action": "ADD", "level": "ASSET_GROUP", "asset_group_id": "5",
                 "image_base64": _b64(png(800, 800)), "image_filename": "logo.png"}])

    def test_with_brand_guidelines_a_logo_goes_on_the_campaign(self):
        from tests.test_media import png

        state = _media_state(**{GROUP: ("asset_group", {"name": "Spring PMax", "campaign": PMAX}),
                                PMAX: ("campaign", {"name": "Spring", "advertising_channel_type": "PERFORMANCE_MAX",
                                                    "brand_guidelines_enabled": True})})
        ads = _MediaAds(state, group_links=FULL_GROUP[:2])
        out = _call(manage_assets, ads, items=[{"kind": "LOGO", "action": "ADD", "level": "ASSET_GROUP", "asset_group_id": "5",
                                                "image_base64": _b64(png(800, 800)), "image_filename": "logo.png"}])
        link = _ops(ads)[1]["campaign_asset_operation"]["create"]
        self.assertEqual((link["campaign"], link["field_type"]), (PMAX, "LOGO"))
        self.assertTrue(any("brand guidelines" in w for line in out["change_items"] for w in line["warnings"]))

    def test_a_21st_search_image_is_refused(self):
        from tests.test_media import png

        with self.assertRaisesRegex(ValueError, "at most 20 images"):
            _call(manage_assets, _MediaAds(_media_state(), campaign_images=20), items=[
                {"kind": "IMAGE", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11",
                 "image_base64": _b64(png(1200, 1200)), "image_filename": "a.png"}])

    def test_swapping_an_image_on_a_full_search_campaign_is_kept_together(self):
        from tests.test_media import png

        state = _media_state(**_square("70"), **{f"customers/{CID}/campaignAssets/11~70~AD_IMAGE": ("campaign_asset", {"status": "ENABLED"})})
        out = _call(manage_assets, _MediaAds(state, campaign_images=20), items=[
            {"kind": "IMAGE", "action": "REMOVE", "level": "CAMPAIGN", "campaign_id": "11", "asset_id": "70"},
            {"kind": "IMAGE", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11",
             "image_base64": _b64(png(1200, 1200)), "image_filename": "a.png"}])
        self.assertIs(out["keep_together"], True)

    def test_an_asset_google_made_automatically_is_refused_before_google(self):
        made = f"customers/{CID}/assets/80"
        ads = FakeAds(_media_state(**{
            made: ("asset", {"callout_asset.callout_text": "14-Day Free Trial", "source": "AUTOMATICALLY_CREATED"}),
            f"customers/{CID}/assets/81": ("asset", {"callout_asset.callout_text": "Free returns", "source": "ADVERTISER"})}))
        with self.assertRaisesRegex(ValueError, '"14-Day Free Trial".*made automatically by Google'):
            _call(manage_assets, ads, items=[
                {"kind": "CALLOUT", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11", "asset_id": "81"},
                {"kind": "CALLOUT", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11", "asset_id": "80"}])
        self.assertEqual(ads.requests, [])  # Google was never asked

    def test_the_same_image_twice_in_one_call_is_one_new_asset(self):
        from tests.test_media import png

        data = _b64(png(1200, 1200))
        ads = FakeAds(_media_state(**{f"customers/{CID}/campaigns/12": ("campaign", {"name": "Other", "advertising_channel_type": "SEARCH"})}))
        _call(manage_assets, ads, items=[
            {"kind": "IMAGE", "action": "ADD", "level": "CAMPAIGN", "campaign_id": cid, "image_base64": data, "image_filename": "a.png"}
            for cid in ("11", "12")])
        kinds = [next(iter(op)) for op in _ops(ads)]
        self.assertEqual(kinds, ["asset_operation", "campaign_asset_operation", "campaign_asset_operation"])
        links = [op["campaign_asset_operation"]["create"]["asset"] for op in _ops(ads)[1:]]
        self.assertEqual(links[0], links[1])

    def test_a_failed_source_read_never_blocks_a_relink(self):
        class _ReadFails(FakeAds):
            def search(self, customer_id, query):
                if "asset.source" in query:
                    raise RuntimeError("Google Ads API error: internal error")
                return super().search(customer_id, query)

        ads = _ReadFails(_media_state())
        out = _call(manage_assets, ads, items=[
            {"kind": "CALLOUT", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11", "asset_id": "81"}])
        self.assertEqual(out["status"], "PROPOSED")

    def test_no_recent_spend_warns_on_search_images(self):
        from tests.test_media import png

        out = _call(manage_assets, _MediaAds(_media_state(), spend=0), items=[
            {"kind": "IMAGE", "action": "ADD", "level": "CAMPAIGN", "campaign_id": "11",
             "image_base64": _b64(png(1200, 1200)), "image_filename": "a.png"}])
        self.assertTrue(any("no spend" in w for line in out["change_items"] for w in line["warnings"]))



class _CountingAds(FakeAds):
    """FakeAds that also answers the removal's count reads: ``children`` maps a child resource to its row count."""

    def __init__(self, state, children):
        super().__init__(state)
        self.children = children

    def search(self, customer_id, query):
        for child, count in self.children.items():
            if f"FROM {child} WHERE" in query:
                return [NS(**{child: NS(resource_name=f"x/{i}")}) for i in range(count)]
        return super().search(customer_id, query)


class SharedRemoveTests(unittest.TestCase):
    """Removing is permanent and says what goes with it; exemptions ride ad and keyword writes."""

    def test_status_allows_removed_only_when_asked(self):
        from google_ads_mcp.tools import _area
        with self.assertRaisesRegex(ValueError, "ENABLED or PAUSED"):
            _area.status("REMOVED")
        self.assertEqual(_area.status("removed", allowed=("ENABLED", "PAUSED", "REMOVED")), "REMOVED")

    def test_campaign_removal_warns_and_counts(self):
        from google_ads_mcp.tools import _area
        campaign = f"customers/{CID}/campaigns/11"
        ads = _CountingAds({campaign: ("campaign", {"name": "Brand", "status": "ENABLED"})},
                           {"ad_group": 3, "ad_group_criterion": 41})
        change = _area.removal(_client(ads), CID, campaign, "campaign")
        out = json.loads(_area.respond(_client(ads), {"customer_id": CID}, CID, [change])[0].text)
        line = out["change_items"][0]
        self.assertIn("Removing this campaign is permanent: Google can't restore it.", line["warnings"])
        self.assertIn("It also stops 3 ad groups and 41 keywords.", line["warnings"])
        self.assertIs(line["permanent"], True)
        self.assertEqual(_ops(ads)[0], {"campaign_operation": {"remove": campaign}})

    def test_a_count_that_cant_be_read_is_left_out(self):
        from google_ads_mcp.tools import _area

        class Broken(FakeAds):
            def search(self, customer_id, query):
                raise RuntimeError("down")

        change = _area.removal(_client(Broken({})), CID, f"customers/{CID}/adGroups/7", "ad group")
        self.assertEqual(change.warnings, ["Removing this ad group is permanent: Google can't restore it."])
        self.assertEqual((change.resource, change.permanent), ("ad_group", True))

    def test_exemptions_ride_an_ad_update(self):
        from tests.test_area_adgroups_ads_keywords import KeywordFake, _state
        ads = KeywordFake(_state())
        _call(manage_ads, ads, items=[{"ad_group_id": "7", "ad_id": "99", "headlines": ["New 1", "New 2", "New 3"]}],
              exempt_policy_keys=[{"policy_name": "X", "violating_text": "y"}])
        op = _ops(ads)[0]["ad_operation"]
        self.assertEqual(op["policy_validation_parameter"]["exempt_policy_violation_keys"],
                         [{"policy_name": "X", "violating_text": "y"}])


if __name__ == "__main__":
    unittest.main()
