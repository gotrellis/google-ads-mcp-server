"""manage_campaigns and manage_budgets on the shared engine.

Run with: ``uv run python -m unittest tests.test_area_campaigns``
"""

from __future__ import annotations

import json
import re
import unittest
from types import SimpleNamespace

from google_ads_mcp.tools import _engine, manage_budgets, manage_campaigns
from tests.test_engine import CID, FakeAds, _client, _row

CAMP = f"customers/{CID}/campaigns/11"
CAMP2 = f"customers/{CID}/campaigns/12"
BUDGET = f"customers/{CID}/campaignBudgets/22"


class SharedFake(FakeAds):
    """Also answers 'campaigns on this budget' and 'this campaign's inventory filter' queries."""

    def search(self, customer_id, query):
        kind = re.search(r"campaign_criterion\.type = '(\w+)'", query)
        if kind:
            return [_row("campaign_criterion", rn, values) for rn, (res, values) in self.state.items()
                    if res == "campaign_criterion" and values.get("type") == kind.group(1) and values.get("campaign") in query
                    and not ("negative = FALSE" in query and values.get("negative"))]
        m = re.search(r"campaign\.campaign_budget = '([^']+)'", query)
        if m:
            return [
                _row("campaign", rn, values)
                for rn, (res, values) in self.state.items()
                if res == "campaign" and values.get("campaign_budget") == m.group(1)
            ]
        return super().search(customer_id, query)


def _state(campaign=None, **extra):
    return {
        CAMP: ("campaign", {"name": "Custom Runners", "status": "ENABLED", "campaign_budget": BUDGET,
                            "advertising_channel_type": "SEARCH", "bidding_strategy_type": "MAXIMIZE_CONVERSIONS",
                            "maximize_conversions.target_cpa_micros": 40_000_000, "bidding_strategy": "", **(campaign or {})}),
        BUDGET: ("campaign_budget", {"name": "Runners budget", "amount_micros": 15_000_000}),
        **extra,
    }


def _call(tool, ads, **args):
    out = tool.call(_client(ads), {"customer_id": CID, "_account_currency": "USD", **args})
    return json.loads(out[0].text)


def _lines(out):
    """(label, before, after) of each change line."""
    return [(line["field_readable"], line["original_value_readable"], line["value_readable"]) for line in out["change_items"]]


def _update(ads):
    return ads.requests[0]["mutate_operations"][0]["campaign_operation"]


def _change(ads, **item):
    return _call(manage_campaigns, ads, items=[{"campaign_id": "11", **item}])


class ManageCampaignsTests(unittest.TestCase):
    def test_pause_shows_current_and_new_status_by_name(self):
        out = _call(manage_campaigns, SharedFake(_state()), items=[{"campaign_id": "11", "status": "PAUSED"}])
        line = out["change_items"][0]
        self.assertEqual((line["primary_key_readable"], line["field_readable"], line["original_value_readable"], line["value_readable"]),
                         ("Custom Runners", "status", "Enabled", "Paused"))

    def test_target_cpa_uses_the_campaigns_own_strategy_field_in_currency(self):
        ads = SharedFake(_state())
        out = _call(manage_campaigns, ads, items=[{"campaign_id": "11", "target_cpa": 45}])
        op = ads.requests[0]["mutate_operations"][0]["campaign_operation"]
        self.assertEqual(op["update_mask"], {"paths": ["maximize_conversions.target_cpa_micros"]})
        self.assertEqual(out["change_items"][0]["original_value_readable"], "40.00 USD")

    def test_a_strategy_switch_that_would_drop_the_target_is_refused(self):
        with self.assertRaisesRegex(ValueError, "target CPA"):
            _call(manage_campaigns, SharedFake(_state()), items=[{"campaign_id": "11", "bidding_strategy": "TARGET_SPEND"}])

    def test_a_campaign_on_a_portfolio_points_at_manage_bid_strategies(self):
        with self.assertRaisesRegex(ValueError, "manage_bid_strategies"):
            _call(manage_campaigns, SharedFake(_state({"bidding_strategy": f"customers/{CID}/biddingStrategies/5"})),
                  items=[{"campaign_id": "11", "target_cpa": 45}])

    def test_dates_and_networks_and_budget_link(self):
        ads = SharedFake(_state())
        _call(manage_campaigns, ads, items=[{"campaign_id": "11", "end_date": "2027-01-31", "search_partners": False,
                                              "campaign_budget_id": "33"}])
        paths = ads.requests[0]["mutate_operations"][0]["campaign_operation"]["update_mask"]["paths"]
        self.assertEqual(sorted(paths), ["campaign_budget", "end_date_time", "network_settings.target_search_network"])

    def test_eu_political_ads_declaration(self):
        ads = SharedFake(_state())
        out = _call(manage_campaigns, ads, items=[{"campaign_id": "11", "eu_political_ads": False}])
        op = ads.requests[0]["mutate_operations"][0]["campaign_operation"]
        self.assertEqual(op["update"]["contains_eu_political_advertising"], "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING")
        self.assertEqual(out["change_items"][0]["field_readable"], "EU political ads declaration")

    def test_unknown_status_refused(self):
        with self.assertRaisesRegex(ValueError, "status"):
            _call(manage_campaigns, SharedFake(_state()), items=[{"campaign_id": "11", "status": "DELETED"}])

    def test_nothing_to_change_refused(self):
        with self.assertRaisesRegex(ValueError, "nothing to change"):
            _call(manage_campaigns, SharedFake(_state()), items=[{"campaign_id": "11"}])


class EveryCampaignSettingTests(unittest.TestCase):
    """Every campaign setting a launch sets, changed with the launch's keys, words and units (F3)."""

    def test_switch_to_target_roas_takes_a_percent(self):
        ads = SharedFake(_state({"advertising_channel_type": "SHOPPING", "bidding_strategy_type": "MANUAL_CPC",
                                 "maximize_conversions.target_cpa_micros": 0}))
        out = _change(ads, bidding_strategy="TARGET_ROAS", target_roas=400)
        self.assertIn(("Target ROAS", "not set", "400%"), _lines(out))
        self.assertIn(("Bid strategy", "Manual CPC", "Target ROAS"), _lines(out))
        self.assertEqual(_update(ads)["update"]["target_roas"], {"target_roas": 4.0})

    def test_target_roas_on_search_is_maximize_conversion_value_with_a_target(self):
        """Seen live: Q told the person a Search campaign can't use target ROAS. Google holds it as Maximize conversion
        value with a target there, as a portfolio's target ROAS already is."""
        ads = SharedFake(_state({"bidding_strategy_type": "MAXIMIZE_CONVERSIONS", "maximize_conversions.target_cpa_micros": 0}))
        out = _change(ads, bidding_strategy="TARGET_ROAS", target_roas=300)
        self.assertEqual(_update(ads)["update"]["maximize_conversion_value"], {"target_roas": 3.0})
        self.assertIn(("Bid strategy", "Maximize conversions", "Maximize conversion value"), _lines(out))

    def test_target_cpa_on_search_is_maximize_conversions_with_a_target(self):
        ads = SharedFake(_state({"bidding_strategy_type": "TARGET_SPEND", "maximize_conversions.target_cpa_micros": 0}))
        _change(ads, bidding_strategy="TARGET_CPA", target_cpa=50)
        self.assertEqual(_update(ads)["update"]["maximize_conversions"], {"target_cpa_micros": 50_000_000})

    def test_a_demand_gen_campaign_refuses_a_frequency_cap_in_words(self):
        """Proven live (validate_only): Google refuses a Demand Gen frequency cap at every level with only "The
        operation is not allowed for the given context"."""
        ads = SharedFake(_state({"advertising_channel_type": "DEMAND_GEN"}))
        with self.assertRaisesRegex(ValueError, "Demand Gen"):
            _change(ads, frequency_caps=[{"cap": 3, "time_unit": "WEEK"}])
        self.assertEqual(ads.requests, [])

    def test_a_demand_gen_campaigns_asset_automation_points_to_its_ads(self):
        ads = SharedFake(_state({"advertising_channel_type": "DEMAND_GEN"}))
        with self.assertRaisesRegex(ValueError, "manage_ads"):
            _change(ads, image_enhancement="OPTED_IN")
        self.assertEqual(ads.requests, [])

    def test_ratio_target_roas_refused(self):
        ads = SharedFake(_state({"bidding_strategy_type": "MAXIMIZE_CONVERSION_VALUE", "maximize_conversions.target_cpa_micros": 0,
                                 "maximize_conversion_value.target_roas": 3.5}))
        with self.assertRaisesRegex(ValueError, "^Target ROAS is a percent: 400 means 400%.$"):
            _change(ads, target_roas=4)

    def test_a_strategy_the_campaign_type_cant_hold_is_refused_in_words(self):
        with self.assertRaisesRegex(ValueError, r"^Manual CPC bidding isn't offered for this campaign type; choose one of "
                                                r"Maximize conversions \(MAXIMIZE_CONVERSIONS\), "):
            _change(SharedFake(_state({"advertising_channel_type": "PERFORMANCE_MAX"})), bidding_strategy="MANUAL_CPC",
                    clear_existing_targets=True)

    def test_target_impression_share(self):
        ads = SharedFake(_state({"maximize_conversions.target_cpa_micros": 0, "target_impression_share.location": "UNSPECIFIED",
                                 "target_impression_share.location_fraction_micros": 0,
                                 "target_impression_share.cpc_bid_ceiling_micros": 0}))  # a live read's defaults
        out = _change(ads, bidding_strategy="TARGET_IMPRESSION_SHARE", impression_share_location="TOP_OF_PAGE",
                      impression_share_percent=65, impression_share_max_cpc=3)
        self.assertEqual(_lines(out), [
            ("Bid strategy", "Maximize conversions", "Target impression share"),
            ("Impression share location", "not set", "Top of page"),
            ("Impression share target", "not set", "65%"),
            ("Impression share maximum CPC", "not set", "3.00 USD"),
        ])

    def test_one_impression_share_input_keeps_the_others(self):
        ads = SharedFake(_state({"bidding_strategy_type": "TARGET_IMPRESSION_SHARE", "maximize_conversions.target_cpa_micros": 0,
                                 "target_impression_share.location": "TOP_OF_PAGE",
                                 "target_impression_share.location_fraction_micros": 500_000,
                                 "target_impression_share.cpc_bid_ceiling_micros": 3_000_000}))
        out = _change(ads, impression_share_percent=65)
        self.assertEqual(_lines(out), [("Impression share target", "50%", "65%")])

    def test_clear_end_date(self):
        ads = SharedFake(_state({"end_date_time": "2027-01-31 23:59:59"}))
        out = _change(ads, end_date=None)
        self.assertEqual(_lines(out), [("end date", "2027-01-31 23:59:59", "no end date")])
        self.assertEqual(_update(ads)["update_mask"], {"paths": ["end_date_time"]})
        self.assertIsNone(_update(ads)["update"]["end_date_time"])
        self.assertEqual(_engine._readable("end_date_time", "", "USD"), "no end date")  # a live read of no end date

    def test_location_option(self):
        ads = SharedFake(_state({"geo_target_type_setting.positive_geo_target_type": "PRESENCE_OR_INTEREST"}))
        out = _change(ads, location_target_type="PRESENCE")
        self.assertEqual(_lines(out), [("Location option", "Presence or interest", "Presence")])

    def test_url_options(self):
        ads = SharedFake(_state({"url_custom_parameters": [], "tracking_url_template": "", "final_url_suffix": ""}))
        out = _change(ads, tracking_template="{lpurl}?src=qore", final_url_suffix="utm_source=google",
                      custom_parameters=[{"key": "season", "value": "winter"}])
        self.assertEqual(_lines(out), [
            ("Tracking template", "not set", "{lpurl}?src=qore"),
            ("Final URL suffix", "not set", "utm_source=google"),
            ("Custom parameters", "none", "season=winter"),
        ])

    def test_ai_max_off(self):
        out = _change(SharedFake(_state({"ai_max_setting.enable_ai_max": True})), ai_max=False)
        self.assertEqual(_lines(out), [("AI Max", "on", "off")])

    def test_asset_automation(self):
        now = [{"asset_automation_type": "TEXT_ASSET_AUTOMATION", "asset_automation_status": "OPTED_IN"},
               {"asset_automation_type": "FINAL_URL_EXPANSION_TEXT_ASSET_AUTOMATION", "asset_automation_status": "OPTED_IN"},
               {"asset_automation_type": "GENERATE_ENHANCED_YOUTUBE_VIDEOS", "asset_automation_status": "OPTED_IN"}]
        ads = SharedFake(_state({"advertising_channel_type": "PERFORMANCE_MAX", "asset_automation_settings": now}))
        out = _change(ads, final_url_expansion="OPTED_OUT")
        self.assertEqual(_lines(out), [(
            "Asset optimization", "text customization on, final URL expansion on, video enhancement on",
            "text customization on, final URL expansion off, video enhancement on")])
        with self.assertRaisesRegex(ValueError, "text customization off while final URL expansion is on"):
            _change(ads, text_customization="OPTED_OUT")

    def test_shopping_priority_and_feed_label(self):
        ads = SharedFake(_state({"advertising_channel_type": "SHOPPING", "shopping_setting.campaign_priority": 0,
                                 "shopping_setting.feed_label": "US",
                                 "shopping_setting.ignore_brand_exclusion_in_shopping_ads": False}))
        out = _change(ads, campaign_priority=2, feed_label="UK", shopping_ads_on_excluded_brands=True)
        self.assertEqual(_lines(out), [("Campaign priority", "Low", "High"), ("Feed label", "US", "UK"),
                                       ("Shopping ads on excluded brands", "off", "on")])
        self.assertIn("shopping_setting.ignore_brand_exclusion_in_shopping_ads", _update(ads)["update_mask"]["paths"])

    def test_inventory_filter(self):
        old = f"customers/{CID}/campaignCriteria/11~77"
        ads = SharedFake(_state({"advertising_channel_type": "SHOPPING"}, **{
            old: ("campaign_criterion", {"type": "LISTING_SCOPE", "campaign": CAMP, "status": "ENABLED"})}))
        out = _change(ads, inventory_filter=[{"dimension": "brand", "value": "Acme"}, {"dimension": "condition", "value": "new"}])
        ops = ads.requests[0]["mutate_operations"]
        self.assertEqual(ops[0], {"campaign_criterion_operation": {"remove": old}})
        self.assertEqual(ops[1]["campaign_criterion_operation"]["create"]["listing_scope"]["dimensions"],
                         [{"product_brand": {"value": "Acme"}}, {"product_condition": {"condition": "NEW"}}])
        self.assertEqual([line["primary_key_readable"] for line in out["change_items"]],
                         ["inventory filter", "inventory filter: brand 'Acme', condition 'NEW'"])
        self.assertTrue(ads.requests[0].get("validate_only"))

    def test_frequency_caps_on_display(self):
        ads = SharedFake(_state({"advertising_channel_type": "DISPLAY", "frequency_caps": []}))
        out = _change(ads, frequency_caps=[{"cap": 3, "time_unit": "WEEK"}])
        self.assertEqual(_lines(out), [("Frequency caps", "none", "3 impressions per week")])
        self.assertEqual(_update(ads)["update"]["frequency_caps"], [
            {"key": {"level": "CAMPAIGN", "event_type": "IMPRESSION", "time_unit": "WEEK", "time_length": 1}, "cap": 3}])

    def test_cpm_and_cpv_on_video(self):
        ads = SharedFake(_state({"advertising_channel_type": "VIDEO", "bidding_strategy_type": "MANUAL_CPV",
                                 "maximize_conversions.target_cpa_micros": 0, "target_cpm.target_frequency_goal.target_count": 0,
                                 "target_cpm.target_frequency_goal.time_unit": "UNSPECIFIED"}))
        out = _change(ads, bidding_strategy="TARGET_CPM", target_frequency={"count": 3, "time_unit": "WEEK"})
        self.assertEqual(_lines(out), [("Bid strategy", "Manual CPV", "Target CPM"),
                                       ("Target frequency", "not set", "3"), ("Target frequency per", "not set", "Week")])
        ads = SharedFake(_state({"advertising_channel_type": "VIDEO", "bidding_strategy_type": "TARGET_CPM",
                                 "maximize_conversions.target_cpa_micros": 0}))
        out = _change(ads, bidding_strategy="MANUAL_CPV")
        self.assertEqual(_lines(out), [("Bid strategy", "Target CPM", "Manual CPV")])
        self.assertEqual(_update(ads), {"update": {"resource_name": CAMP, "manual_cpv": {}}, "update_mask": {"paths": ["manual_cpv"]}})

    def test_brand_colors(self):
        ads = SharedFake(_state({"advertising_channel_type": "PERFORMANCE_MAX", "brand_guidelines.main_color": "#000000",
                                 "brand_guidelines.accent_color": "#ffffff", "brand_guidelines.predefined_font_family": ""}))
        out = _change(ads, main_color="#112233", font="Lato")
        self.assertEqual(_lines(out), [("Brand main colour", "#000000", "#112233"), ("Brand font", "not set", "Lato")])
        update = _update(ads)  # Google takes both colours together: the kept one is sent, without a line
        self.assertEqual((update["update"]["brand_guidelines"]["accent_color"], "brand_guidelines.accent_color" in
                          update["update_mask"]["paths"]), ("#ffffff", True))
        with self.assertRaisesRegex(ValueError, "#rrggbb"):
            _change(ads, main_color="red")
        with self.assertRaisesRegex(ValueError, "nothing to change; the brand colours are already those"):
            _change(ads, main_color="#000000")

    def test_colours_are_read_only_when_a_colour_is_given(self):
        ads = SharedFake(_state({"advertising_channel_type": "PERFORMANCE_MAX"}))
        queries = []
        search = ads.search
        ads.search = lambda customer_id, query: queries.append(query) or search(customer_id, query)
        _change(ads, ai_max=True)
        self.assertFalse(any("brand_guidelines" in q for q in queries))

    def test_a_setting_sent_as_null_is_not_given(self):
        ads = SharedFake(_state({"ai_max_setting.enable_ai_max": True}))
        out = _change(ads, ai_max=None, bidding_strategy=None, brand_guidelines=None, inventory_filter=None, name="Runners 2")
        self.assertEqual([line["field_readable"] for line in out["change_items"]], ["name"])
        self.assertEqual(_update(ads)["update_mask"]["paths"], ["name"])
        with self.assertRaisesRegex(ValueError, "nothing to change"):
            _change(SharedFake(_state()), product_feed=None)

    def test_product_feed_reads_as_itself(self):
        out = _change(SharedFake(_state({"advertising_channel_type": "SHOPPING", "shopping_setting.disable_product_feed": False})),
                      product_feed=False)
        self.assertEqual(_lines(out), [("Product feed", "on", "off")])

    def test_an_empty_feed_label_is_refused_in_words(self):
        with self.assertRaisesRegex(ValueError, "a feed label can't be emptied"):
            _change(SharedFake(_state({"advertising_channel_type": "SHOPPING"})), feed_label="")

    def test_turn_on_brand_guidelines(self):
        ads = SharedFake(_state({"advertising_channel_type": "PERFORMANCE_MAX", "brand_guidelines_enabled": False}))
        out = _change(ads, brand_guidelines=True)
        self.assertEqual(_lines(out), [("Brand guidelines", "off", "on")])
        self.assertIn("can't be turned off", " ".join(out["change_items"][0]["warnings"]))
        self.assertEqual(ads.requests, [])  # Google has no preview for it: nothing is sent
        with self.assertRaisesRegex(ValueError, "can't turn brand guidelines off"):
            _change(ads, brand_guidelines=False)

    def test_brand_guidelines_go_through_googles_enable_call(self):
        ads = SharedFake(_state({"advertising_channel_type": "PERFORMANCE_MAX", "brand_guidelines_enabled": False}))
        sent = []

        class Campaigns:
            def enable_p_max_brand_guidelines(self, request):
                sent.append(request)
                ads.state[CAMP][1].update({"brand_guidelines_enabled": True, "brand_guidelines.predefined_font_family": "Lato"})
                return SimpleNamespace(results=[SimpleNamespace(campaign=CAMP, enablement_error=SimpleNamespace(code=0, message=""))])

        client = SimpleNamespace(get_service=lambda name: Campaigns() if name == "CampaignService" else ads)
        args = {"customer_id": CID, "_account_currency": "USD", "items": [{"campaign_id": "11", "brand_guidelines": True, "font": "Lato"}]}
        preview = json.loads(manage_campaigns.call(client, args)[0].text)
        out = json.loads(manage_campaigns.call(client, {**args, "validate_only": False, "checksum": preview["checksum"]})[0].text)
        self.assertEqual(sent, [{"customer_id": CID, "operations": [
            {"campaign": CAMP, "auto_populate_brand_assets": True, "font_family": "Lato"}]}])
        self.assertEqual(out["status"], "APPLIED")

    def test_remove_campaign_is_permanent(self):
        ads = SharedFake(_state())
        out = _change(ads, status="REMOVED")
        line = out["change_items"][0]
        self.assertEqual((line["operation"], line.get("permanent")), ("REMOVE", True))
        self.assertIn("permanent", line["warnings"][0])
        self.assertEqual(ads.requests[0]["mutate_operations"][0], {"campaign_operation": {"remove": CAMP}})

    def test_manual_cpc_switch_has_no_false_line(self):
        ads = SharedFake(_state())
        out = _change(ads, bidding_strategy="MANUAL_CPC", clear_existing_targets=True)
        self.assertEqual(_lines(out), [("Bid strategy", "Maximize conversions", "Manual CPC")])
        # Proven live (validate_only): Google refuses a mask naming the message ("The field mask updated a field with
        # subfields: 'manual_cpc'") and accepts one of its fields, named and left empty.
        self.assertEqual(_update(ads)["update_mask"], {"paths": ["manual_cpc.enhanced_cpc_enabled"]})

    def test_a_switch_to_a_strategy_with_no_target_names_one_of_its_fields(self):
        """Seen live: every switch to Maximize clicks, or to Maximize conversions with no target, failed first."""
        for strategy, path in (("TARGET_SPEND", "target_spend.cpc_bid_ceiling_micros"),
                               ("MAXIMIZE_CONVERSION_VALUE", "maximize_conversion_value.target_roas")):
            with self.subTest(strategy=strategy):
                ads = SharedFake(_state())
                out = _change(ads, bidding_strategy=strategy, clear_existing_targets=True)
                self.assertEqual(_update(ads)["update_mask"], {"paths": [path]})
                self.assertEqual(out["change_items"][0]["value_readable"], manage_campaigns.strategy_words(strategy))
        ads = SharedFake(_state({"bidding_strategy_type": "TARGET_SPEND", "maximize_conversions.target_cpa_micros": 0}))
        _change(ads, bidding_strategy="MAXIMIZE_CONVERSIONS")
        self.assertEqual(_update(ads)["update_mask"], {"paths": ["maximize_conversions.target_cpa_micros"]})

    def test_zero_max_cpc_limit_removes_it(self):
        ads = SharedFake(_state({"bidding_strategy_type": "TARGET_SPEND", "maximize_conversions.target_cpa_micros": 0,
                                 "target_spend.cpc_bid_ceiling_micros": 2_000_000}))
        out = _change(ads, max_cpc_limit=0)
        self.assertEqual(_lines(out), [("Maximum CPC bid limit", "2.00 USD", "not set")])
        self.assertEqual(_update(ads)["update_mask"], {"paths": ["target_spend.cpc_bid_ceiling_micros"]})

    def test_custom_conversion_goal(self):
        ads = SharedFake(_state(**{
            f"customers/{CID}/conversionGoalCampaignConfigs/11": (
                "conversion_goal_campaign_config", {"goal_config_level": "CUSTOMER", "custom_conversion_goal": ""}),
            f"customers/{CID}/customConversionGoals/555": ("custom_conversion_goal", {"name": "Purchases only"})}))
        out = _change(ads, custom_conversion_goal_id="555")
        self.assertEqual(_lines(out), [("Conversion goals used", "the account's goals", "this campaign's own goals"),
                                       ("Custom conversion goal", "not set", 'custom goal "Purchases only"')])

    def test_a_target_alone_keeps_a_strategy_outside_the_switch_set(self):
        for channel, kind, item, line in (
            ("SEARCH", "TARGET_CPA", {"target_cpa": 50}, ("Target CPA", "40.00 USD", "50.00 USD")),
            ("SEARCH", "TARGET_ROAS", {"target_roas": 400}, ("Target ROAS", "350%", "400%")),
            ("DISPLAY", "TARGET_CPA", {"target_cpa": 50}, ("Target CPA", "40.00 USD", "50.00 USD")),
        ):
            with self.subTest(channel=channel, kind=kind):
                ads = SharedFake(_state({"advertising_channel_type": channel, "bidding_strategy_type": kind,
                                         "maximize_conversions.target_cpa_micros": 0, "target_cpa.target_cpa_micros": 40_000_000,
                                         "target_roas.target_roas": 3.5}))
                self.assertEqual(_lines(_change(ads, **item)), [line])

    def test_brand_inclusions_are_the_whole_list(self):
        old = f"customers/{CID}/campaignCriteria/11~31"
        ads = SharedFake(_state(**{
            old: ("campaign_criterion", {"type": "BRAND_LIST", "campaign": CAMP, "negative": False, "status": "ENABLED",
                                         "brand_list.shared_set": f"customers/{CID}/sharedSets/901"}),
            f"customers/{CID}/campaignCriteria/11~32": ("campaign_criterion", {
                "type": "BRAND_LIST", "campaign": CAMP, "negative": True, "brand_list.shared_set": f"customers/{CID}/sharedSets/903"}),
            f"customers/{CID}/sharedSets/901": ("shared_set", {"name": "Our brands"}),
            f"customers/{CID}/sharedSets/902": ("shared_set", {"name": "Partner brands"})}))
        out = _change(ads, brand_inclusions=["902"])
        ops = ads.requests[0]["mutate_operations"]
        self.assertEqual(ops[0], {"campaign_criterion_operation": {"remove": old}})  # the exclusion (903) is left alone
        self.assertEqual(ops[1]["campaign_criterion_operation"]["create"],
                         {"campaign": CAMP, "brand_list": {"shared_set": f"customers/{CID}/sharedSets/902"}, "negative": False})
        self.assertEqual([(line["operation"], line["primary_key_readable"]) for line in out["change_items"]],
                         [("REMOVE", 'brand list "Our brands"'), ("CREATE", 'brand list "Partner brands"')])

    def test_other_operations_point_to_the_launch(self):
        with self.assertRaises(ValueError) as caught:
            _call(manage_campaigns, SharedFake(_state()), operation="CREATE", items=[{"campaign_id": "11"}])
        self.assertEqual(str(caught.exception),
                         "This tool changes campaigns that exist; launch a new campaign with stage_google_structure.")

    def test_an_unknown_key_is_refused(self):
        with self.assertRaisesRegex(ValueError, "tracking_url"):
            _change(SharedFake(_state()), tracking_url="x")


class ManageBudgetsTests(unittest.TestCase):
    def test_a_campaign_resolves_to_its_budget_and_amount_is_in_currency(self):
        ads = SharedFake(_state())
        out = _call(manage_budgets, ads, items=[{"campaign_id": "11", "amount": 18}])
        op = ads.requests[0]["mutate_operations"][0]["campaign_budget_operation"]
        self.assertEqual(op["update"], {"resource_name": BUDGET, "amount_micros": 18_000_000})
        self.assertEqual(out["change_items"][0]["value_readable"], "18.00 USD")
        self.assertEqual(out["change_items"][0]["warnings"], [])

    def test_a_total_budget_changes_its_total_and_says_so(self):
        ads = SharedFake(_state(**{BUDGET: ("campaign_budget", {"name": "Runners budget", "amount_micros": 0,
                                                                "total_amount_micros": 500_000,
                                                                "period": "CUSTOM_PERIOD"})}))
        out = _call(manage_budgets, ads, items=[{"campaign_id": "11", "amount": 2}])
        op = ads.requests[0]["mutate_operations"][0]["campaign_budget_operation"]
        self.assertEqual(op["update"], {"resource_name": BUDGET, "total_amount_micros": 2_000_000})
        line = out["change_items"][0]
        self.assertEqual(line["field_readable"], "total budget (whole run)")
        self.assertEqual((line["original_value_readable"], line["value_readable"]), ("0.50 USD", "2.00 USD"))

    def test_a_daily_budget_says_daily(self):
        out = _call(manage_budgets, SharedFake(_state()), items=[{"campaign_id": "11", "amount": 18}])
        self.assertEqual(out["change_items"][0]["field_readable"], "daily budget")

    def test_a_shared_budget_names_every_campaign_on_it(self):
        ads = SharedFake(_state(**{CAMP2: ("campaign", {"name": "Brand", "status": "ENABLED", "campaign_budget": BUDGET}),
                                   BUDGET: ("campaign_budget", {"name": "Runners budget", "amount_micros": 15_000_000, "reference_count": 2})}))
        out = _call(manage_budgets, ads, items=[{"budget_id": "22", "amount": 18}])
        self.assertIn("Brand", out["change_items"][0]["warnings"][0])
        self.assertIn("Custom Runners", out["change_items"][0]["warnings"][0])

    def test_create_a_shared_budget(self):
        ads = SharedFake(_state())
        out = _call(manage_budgets, ads, operation="CREATE", items=[{"name": "Q1 shared", "amount": 50}])
        op = ads.requests[0]["mutate_operations"][0]["campaign_budget_operation"]
        self.assertEqual(op["create"], {"name": "Q1 shared", "amount_micros": 50_000_000, "explicitly_shared": True})
        self.assertEqual(out["change_items"][0]["operation"], "CREATE")

    def test_a_zero_or_negative_amount_is_refused(self):
        with self.assertRaisesRegex(ValueError, "amount"):
            _call(manage_budgets, SharedFake(_state()), items=[{"campaign_id": "11", "amount": 0}])

    def test_create_total_budget(self):
        ads = SharedFake(_state())
        _call(manage_budgets, ads, operation="CREATE", items=[{"name": "Launch", "amount": 500, "budget_type": "TOTAL"}])
        op = ads.requests[0]["mutate_operations"][0]["campaign_budget_operation"]
        self.assertEqual(op["create"], {"name": "Launch", "total_amount_micros": 500_000_000, "period": "CUSTOM_PERIOD",
                                        "explicitly_shared": True})

    def test_create_unshared_daily_with_delivery(self):
        ads = SharedFake(_state())
        _call(manage_budgets, ads, operation="CREATE",
              items=[{"name": "Own", "amount": 5, "shared": False, "delivery_method": "accelerated"}])
        create = ads.requests[0]["mutate_operations"][0]["campaign_budget_operation"]["create"]
        self.assertEqual((create["explicitly_shared"], create["delivery_method"]), (False, "ACCELERATED"))

    def test_share_a_launch_budget(self):
        ads = SharedFake(_state())
        ads.state[BUDGET][1]["explicitly_shared"] = False
        out = _call(manage_budgets, ads, items=[{"budget_id": "22", "shared": True}])
        op = ads.requests[0]["mutate_operations"][0]["campaign_budget_operation"]
        self.assertEqual(op["update"], {"resource_name": BUDGET, "explicitly_shared": True})
        self.assertEqual(_lines(out), [("shared by several campaigns", "no", "yes")])

    def test_unshare_refused(self):
        with self.assertRaisesRegex(ValueError, "Google can't make a shared budget unshared."):
            _call(manage_budgets, SharedFake(_state()), items=[{"budget_id": "22", "shared": False}])

    def test_string_false_never_shares_a_budget(self):
        with self.assertRaisesRegex(ValueError, "Google can't make a shared budget unshared."):
            _call(manage_budgets, SharedFake(_state()), items=[{"budget_id": "22", "shared": "false"}])
        ads = SharedFake(_state())
        _call(manage_budgets, ads, operation="CREATE", items=[{"name": "Own", "amount": 5, "shared": "False"}])
        self.assertFalse(ads.requests[0]["mutate_operations"][0]["campaign_budget_operation"]["create"]["explicitly_shared"])
        with self.assertRaisesRegex(ValueError, "shared must be true or false"):
            _call(manage_budgets, SharedFake(_state()), operation="CREATE", items=[{"name": "Own", "amount": 5, "shared": "no"}])

    def test_rename_and_delivery(self):
        ads = SharedFake(_state())
        out = _call(manage_budgets, ads, items=[{"budget_id": "22", "name": "Spring", "delivery_method": "ACCELERATED"}])
        op = ads.requests[0]["mutate_operations"][0]["campaign_budget_operation"]
        self.assertEqual(op["update"], {"resource_name": BUDGET, "name": "Spring", "delivery_method": "ACCELERATED"})
        self.assertEqual({line["field_readable"] for line in out["change_items"]}, {"name", "delivery"})

    def test_bad_delivery_and_switching_period_refused(self):
        with self.assertRaisesRegex(ValueError, "delivery_method"):
            _call(manage_budgets, SharedFake(_state()), items=[{"budget_id": "22", "delivery_method": "FAST"}])
        with self.assertRaisesRegex(ValueError, "can't switch"):
            _call(manage_budgets, SharedFake(_state()), items=[{"budget_id": "22", "budget_type": "TOTAL"}])

    def test_channel_tiers(self):
        ads = SharedFake(_state())
        _call(manage_budgets, ads, items=[{"campaign_id": "11", "channel_prioritization": {"tier2": ["SEARCH_PARTNER"], "caps": {"SEARCH_PARTNER": 20}}}])
        update = ads.requests[0]["mutate_operations"][0]["campaign_budget_operation"]["update"]
        setting = update["budget_network_settings"]["settings"][0]
        self.assertEqual(setting["advertising_channel_type"], "SEARCH")
        self.assertEqual(setting["budget_caps"], [{"network_channel": "SEARCH_PARTNER", "cap_percent_millis": 20_000}])

    def test_remove_budget(self):
        ads = SharedFake(_state(**{CAMP: ("campaign", {"name": "Custom Runners", "campaign_budget": f"customers/{CID}/campaignBudgets/99"})}))
        out = _call(manage_budgets, ads, operation="REMOVE", items=[{"budget_id": "22"}])
        self.assertTrue(out["change_items"][0]["permanent"])
        self.assertEqual(ads.requests[0]["mutate_operations"][0]["campaign_budget_operation"]["remove"], BUDGET)

    def test_remove_budget_in_use_refused(self):
        with self.assertRaisesRegex(ValueError, "Custom Runners"):
            _call(manage_budgets, SharedFake(_state()), operation="REMOVE", items=[{"budget_id": "22"}])
        with self.assertRaisesRegex(ValueError, "REMOVE takes budget_id, not campaign_id"):
            _call(manage_budgets, SharedFake(_state()), operation="REMOVE", items=[{"campaign_id": "11"}])


if __name__ == "__main__":
    unittest.main()
