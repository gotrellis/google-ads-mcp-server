"""manage_targeting: locations, ad schedule, devices, audiences, languages, brand exclusions.

Run with: ``uv run python -m unittest tests.test_area_targeting``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from google_ads_mcp.tools import _planning, manage_targeting
from tests.test_engine import CID, FakeAds, _client

CAMP = f"customers/{CID}/campaigns/11"
MOBILE = f"customers/{CID}/campaignCriteria/11~30001"


class DeviceFake(FakeAds):
    def search(self, customer_id, query):
        if "campaign_criterion.type = 'DEVICE'" in query:
            return [SimpleNamespace(campaign_criterion=SimpleNamespace(resource_name=MOBILE, device=SimpleNamespace(type_=SimpleNamespace(name="MOBILE"))))]
        return super().search(customer_id, query)


def _call(ads, **args):
    out = manage_targeting.call(_client(ads), {"customer_id": CID, "_account_currency": "USD", **args})
    return json.loads(out[0].text)


def _create(ads):
    return ads.requests[0]["mutate_operations"][0]["campaign_criterion_operation"]["create"]


class TargetingTests(unittest.TestCase):
    def test_add_and_exclude_locations(self):
        ads = FakeAds({})
        _call(ads, items=[{"campaign_id": "11", "kind": "LOCATION", "action": "ADD", "location_id": "2840", "exclude": True}])
        self.assertEqual(_create(ads), {"campaign": CAMP, "location": {"geo_target_constant": "geoTargetConstants/2840"}, "negative": True})

    def test_ad_schedule_with_an_adjustment(self):
        ads = FakeAds({})
        _call(ads, items=[{"campaign_id": "11", "kind": "AD_SCHEDULE", "action": "ADD", "day": "monday", "start_hour": 9,
                           "end_hour": 17, "bid_adjustment": 1.2}])
        self.assertEqual(_create(ads)["ad_schedule"], {"day_of_week": "MONDAY", "start_hour": 9, "end_hour": 17,
                                                      "start_minute": "ZERO", "end_minute": "ZERO"})
        self.assertEqual(_create(ads)["bid_modifier"], 1.2)

    def test_targeting_lines_read_as_people_say_them(self):
        ads = FakeAds({})
        out = _call(ads, items=[{"campaign_id": "11", "kind": "AD_SCHEDULE", "action": "ADD", "day": "MONDAY", "start_hour": 9,
                                 "end_hour": 17, "bid_adjustment": 1.2}])
        self.assertEqual([(line["primary_key_readable"], line["field_readable"], line["value_readable"]) for line in out["change_items"]],
                         [("Monday 09:00-17:00", "bid adjustment", "1.2")])
        _planning._LANGUAGES.clear()
        _planning._LANGUAGES["fr"] = ("languageConstants/1002", "French")
        out = _call(FakeAds({}), items=[{"campaign_id": "11", "kind": "LANGUAGE", "action": "ADD", "language": "fr"}])
        self.assertEqual([(line["primary_key_readable"], line["value_readable"]) for line in out["change_items"]], [("French", "added")])

    def test_bad_hours_refused(self):
        with self.assertRaisesRegex(ValueError, "end_hour"):
            _call(FakeAds({}), items=[{"campaign_id": "11", "kind": "AD_SCHEDULE", "action": "ADD", "day": "MONDAY",
                                       "start_hour": 17, "end_hour": 9}])

    def test_device_adjustment_updates_the_campaigns_own_device_criterion(self):
        ads = DeviceFake({MOBILE: ("campaign_criterion", {"bid_modifier": 1.0, "display_name": "Mobile"})})
        out = _call(ads, items=[{"campaign_id": "11", "kind": "DEVICE", "action": "SET_ADJUSTMENT", "device": "MOBILE",
                                 "bid_adjustment": 0.8}])
        op = ads.requests[0]["mutate_operations"][0]["campaign_criterion_operation"]
        self.assertEqual(op["update"], {"resource_name": MOBILE, "bid_modifier": 0.8})
        self.assertEqual(out["change_items"][0]["original_value_readable"], "1.0")

    def test_adjustment_out_of_range_refused(self):
        with self.assertRaisesRegex(ValueError, "between 0.1 and 10"):
            _call(FakeAds({}), items=[{"campaign_id": "11", "kind": "AD_SCHEDULE", "action": "ADD", "day": "MONDAY",
                                       "start_hour": 9, "end_hour": 17, "bid_adjustment": 12}])

    def test_language_by_name(self):
        _planning._LANGUAGES.clear()
        _planning._LANGUAGES["english"] = ("languageConstants/1000", "English")
        ads = FakeAds({})
        _call(ads, items=[{"campaign_id": "11", "kind": "LANGUAGE", "action": "ADD", "language": "English"}])
        self.assertEqual(_create(ads)["language"], {"language_constant": "languageConstants/1000"})

    def test_brand_exclusion(self):
        ads = FakeAds({})
        _call(ads, items=[{"campaign_id": "11", "kind": "BRAND_LIST", "action": "ADD", "brand_list_id": "55"}])
        self.assertEqual(_create(ads), {"campaign": CAMP, "brand_list": {"shared_set": f"customers/{CID}/sharedSets/55"}, "negative": True})

    def test_remove_by_criterion(self):
        key = f"customers/{CID}/campaignCriteria/11~777"
        ads = FakeAds({key: ("campaign_criterion", {"display_name": "Toronto", "status": "ENABLED"})})
        out = _call(ads, items=[{"campaign_id": "11", "kind": "LOCATION", "action": "REMOVE", "criterion_id": "777"}])
        self.assertEqual(ads.requests[0]["mutate_operations"][0]["campaign_criterion_operation"], {"remove": key})
        line = out["change_items"][0]
        self.assertEqual((line["primary_key_readable"], line.get("permanent")), ("Toronto", True))


    def test_custom_segment_on_an_ad_group(self):
        ads = FakeAds({})
        out = _call(ads, items=[{"campaign_id": "11", "ad_group_id": "7", "kind": "AUDIENCE", "action": "ADD",
                                 "custom_audience_id": "321"}])
        create = ads.requests[0]["mutate_operations"][0]["ad_group_criterion_operation"]["create"]
        self.assertEqual(create, {"ad_group": f"customers/{CID}/adGroups/7",
                                  "custom_audience": {"custom_audience": f"customers/{CID}/customAudiences/321"}})
        self.assertEqual([(line["primary_key_readable"], line["value_readable"]) for line in out["change_items"]],
                         [("Custom segment 321", "added")])
        key = f"customers/{CID}/adGroupCriteria/7~888"
        ads = FakeAds({key: ("ad_group_criterion", {"display_name": "Trail runners", "status": "ENABLED"})})
        _call(ads, items=[{"campaign_id": "11", "ad_group_id": "7", "kind": "AUDIENCE", "action": "REMOVE", "criterion_id": "888"}])
        self.assertEqual(ads.requests[0]["mutate_operations"][0]["ad_group_criterion_operation"], {"remove": key})

    def test_an_audience_is_a_user_list_or_a_custom_segment_not_both(self):
        with self.assertRaisesRegex(ValueError, "audience_id or custom_audience_id"):
            _call(FakeAds({}), items=[{"campaign_id": "11", "ad_group_id": "7", "kind": "AUDIENCE", "action": "ADD",
                                       "audience_id": "1", "custom_audience_id": "2"}])

    def test_a_user_list_audience_unchanged(self):
        ads = FakeAds({})
        _call(ads, items=[{"campaign_id": "11", "kind": "AUDIENCE", "action": "ADD", "audience_id": "44"}])
        self.assertEqual(_create(ads), {"campaign": CAMP, "user_list": {"user_list": f"customers/{CID}/userLists/44"}})


GROUP = f"customers/{CID}/adGroups/7"


def _group_create(ads):
    return ads.requests[0]["mutate_operations"][0]["ad_group_criterion_operation"]["create"]


def _lines(out):
    return [(line["primary_key_readable"], line["value_readable"]) for line in out["change_items"]]


def _campaign_state(channel="SEARCH", upgraded=False, strategy="MANUAL_CPC"):
    return {CAMP: ("campaign", {"advertising_channel_type": channel, "demand_gen_campaign_settings.upgraded_targeting": upgraded,
                                "bidding_strategy_type": strategy, "name": "Shoes"})}


class NewKindTests(unittest.TestCase):
    def test_exclude_placement_on_display(self):
        ads = FakeAds({})
        out = _call(ads, items=[{"campaign_id": "11", "kind": "PLACEMENT", "action": "ADD", "url": "junkgames.example",
                                 "exclude": True}])
        self.assertEqual(_create(ads), {"campaign": CAMP, "placement": {"url": "junkgames.example"}, "negative": True})
        self.assertEqual(_lines(out), [("Website junkgames.example (excluded)", "added")])

    def test_exclude_app_placement(self):
        ads = FakeAds({})
        _call(ads, items=[{"campaign_id": "11", "kind": "PLACEMENT", "action": "ADD", "app_id": "2-com.junk.game", "exclude": True}])
        self.assertEqual(_create(ads)["mobile_application"], {"app_id": "2-com.junk.game"})

    def test_add_in_market_audience_to_ad_group(self):
        interest = f"customers/{CID}/userInterests/80432"
        ads = FakeAds({interest: ("user_interest", {"name": "Running Shoes"})})
        out = _call(ads, items=[{"campaign_id": "11", "ad_group_id": "7", "kind": "USER_INTEREST", "action": "ADD",
                                 "user_interest_id": "80432", "bid_adjustment": 1.3}])
        self.assertEqual(_group_create(ads), {"ad_group": GROUP, "user_interest": {"user_interest_category": interest},
                                              "bid_modifier": 1.3})
        self.assertEqual(out["change_items"][0]["primary_key_readable"], 'Google segment "Running Shoes"')

    def test_topic_named_by_its_path(self):
        topic = "topicConstants/42"
        ads = FakeAds({topic: ("topic_constant", {"path": ["", "Sports", "Running"]})})
        out = _call(ads, items=[{"campaign_id": "11", "ad_group_id": "7", "kind": "TOPIC", "action": "ADD", "topic_id": "42"}])
        self.assertEqual(_group_create(ads), {"ad_group": GROUP, "topic": {"topic_constant": topic}})
        self.assertEqual(_lines(out), [('Topic "Sports > Running"', "added")])

    def test_youtube_channel_and_video_exclusions(self):
        ads = FakeAds({})
        out = _call(ads, items=[
            {"campaign_id": "11", "kind": "YOUTUBE_CHANNEL", "action": "ADD", "youtube_channel_id": "UCkids", "exclude": True},
            {"campaign_id": "11", "kind": "YOUTUBE_VIDEO", "action": "ADD", "youtube_video_id": "dQw4w9WgXcQ", "exclude": True}])
        ops = [op["campaign_criterion_operation"]["create"] for op in ads.requests[0]["mutate_operations"]]
        self.assertEqual(ops[0]["youtube_channel"], {"channel_id": "UCkids"})
        self.assertEqual(ops[1]["youtube_video"], {"video_id": "dQw4w9WgXcQ"})
        self.assertEqual([name for name, _ in _lines(out)],
                         ["YouTube channel UCkids (excluded)", "YouTube video dQw4w9WgXcQ (excluded)"])

    def test_demographics_in_words(self):
        ads = FakeAds({})
        out = _call(ads, items=[
            {"campaign_id": "11", "ad_group_id": "7", "kind": "AGE", "action": "ADD", "value": "AGE_RANGE_18_24", "exclude": True},
            {"campaign_id": "11", "ad_group_id": "7", "kind": "GENDER", "action": "ADD", "value": "FEMALE"},
            {"campaign_id": "11", "ad_group_id": "7", "kind": "PARENTAL_STATUS", "action": "ADD", "value": "PARENT"},
            {"campaign_id": "11", "ad_group_id": "7", "kind": "INCOME", "action": "ADD", "value": "INCOME_RANGE_90_UP"}])
        ops = [op["ad_group_criterion_operation"]["create"] for op in ads.requests[0]["mutate_operations"]]
        self.assertEqual(ops[0], {"ad_group": GROUP, "age_range": {"type_": "AGE_RANGE_18_24"}, "negative": True})
        self.assertEqual(ops[3]["income_range"], {"type_": "INCOME_RANGE_90_UP"})
        self.assertEqual([name for name, _ in _lines(out)],
                         ["Ages 18-24 (excluded)", "Women", "Parents", "Household income: top 10%"])

    def test_unknown_demographic_refused_in_words(self):
        with self.assertRaisesRegex(ValueError, "AGE_RANGE_18_24"):
            _call(FakeAds({}), items=[{"campaign_id": "11", "ad_group_id": "7", "kind": "AGE", "action": "ADD", "value": "18-24"}])

    def test_life_event_and_combined_audience(self):
        life = f"customers/{CID}/lifeEvents/600"
        combined = f"customers/{CID}/combinedAudiences/9"
        ads = FakeAds({life: ("life_event", {"name": "Moving soon"}), combined: ("combined_audience", {"name": "Runners who buy"})})
        out = _call(ads, items=[
            {"campaign_id": "11", "ad_group_id": "7", "kind": "LIFE_EVENT", "action": "ADD", "life_event_id": "600"},
            {"campaign_id": "11", "ad_group_id": "7", "kind": "COMBINED_AUDIENCE", "action": "ADD", "combined_audience_id": "9"}])
        ops = [op["ad_group_criterion_operation"]["create"] for op in ads.requests[0]["mutate_operations"]]
        self.assertEqual(ops[0]["life_event"], {"life_event_id": 600})
        self.assertEqual(ops[1]["combined_audience"], {"combined_audience": combined})
        self.assertEqual([name for name, _ in _lines(out)], ['Life event "Moving soon"', 'Combined segment "Runners who buy"'])

    def test_combined_audience_cannot_be_excluded(self):
        with self.assertRaisesRegex(ValueError, "can't be excluded"):
            _call(FakeAds({}), items=[{"campaign_id": "11", "kind": "COMBINED_AUDIENCE", "action": "ADD",
                                       "combined_audience_id": "9", "exclude": True}])

    def test_user_list_named(self):
        user_list = f"customers/{CID}/userLists/44"
        out = _call(FakeAds({user_list: ("user_list", {"name": "Past buyers"})}),
                    items=[{"campaign_id": "11", "kind": "AUDIENCE", "action": "ADD", "audience_id": "44"}])
        self.assertEqual(_lines(out), [('Audience "Past buyers"', "added")])

    def test_radius(self):
        ads = FakeAds({})
        out = _call(ads, items=[{"campaign_id": "11", "kind": "PROXIMITY", "action": "ADD", "radius": 10, "units": "MILES",
                                 "address": {"city_name": "Austin", "country_code": "US"}}])
        self.assertEqual(_create(ads)["proximity"], {"radius": 10.0, "radius_units": "MILES",
                                                     "address": {"city_name": "Austin", "country_code": "US"}})
        self.assertEqual(_lines(out), [("10 miles around Austin, US", "added")])

    def test_radius_by_coordinates(self):
        ads = FakeAds({})
        _call(ads, items=[{"campaign_id": "11", "kind": "PROXIMITY", "action": "ADD", "radius": 5,
                           "latitude": 30.2672, "longitude": -97.7431}])
        self.assertEqual(_create(ads)["proximity"], {"radius": 5.0, "radius_units": "KILOMETERS", "geo_point": {
            "latitude_in_micro_degrees": 30_267_200, "longitude_in_micro_degrees": -97_743_100}})

    def test_an_unknown_address_key_is_refused_in_words(self):
        with self.assertRaisesRegex(ValueError, r"An address takes .*city_name.*; not town"):
            _call(FakeAds({}), items=[{"campaign_id": "11", "kind": "PROXIMITY", "action": "ADD", "radius": 10,
                                       "address": {"town": "Austin", "country_code": "US"}}])

    def test_an_audience_id_refusal_names_the_input_key(self):
        for key in ("audience_id", "custom_audience_id"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, f"^{key} must be digits"):
                _call(FakeAds({}), items=[{"campaign_id": "11", "kind": "AUDIENCE", "action": "ADD", key: "abc"}])

    def test_radius_needs_a_place(self):
        with self.assertRaisesRegex(ValueError, "address or latitude"):
            _call(FakeAds({}), items=[{"campaign_id": "11", "kind": "PROXIMITY", "action": "ADD", "radius": 10}])

    def test_ip_and_url_exclusions(self):
        ads = FakeAds({})
        out = _call(ads, items=[{"campaign_id": "11", "kind": "IP_BLOCK", "action": "ADD", "ip_address": "203.0.113.7"},
                                {"campaign_id": "11", "kind": "WEBPAGE", "action": "ADD", "url": "example.com/careers",
                                 "exclude": True}])
        ops = [op["campaign_criterion_operation"]["create"] for op in ads.requests[0]["mutate_operations"]]
        self.assertEqual(ops[0], {"campaign": CAMP, "ip_block": {"ip_address": "203.0.113.7"}, "negative": True})
        self.assertEqual(ops[1]["webpage"]["criterion_name"], "example.com/careers")
        self.assertTrue(ops[1]["negative"])
        self.assertEqual([name for name, _ in _lines(out)], ["IP address 203.0.113.7 (excluded)", "Page example.com/careers (excluded)"])

    def test_content_label_excluded(self):
        ads = FakeAds({})
        out = _call(ads, items=[{"campaign_id": "11", "kind": "CONTENT_LABEL", "action": "ADD", "content_label": "TRAGEDY"}])
        self.assertEqual(_create(ads), {"campaign": CAMP, "content_label": {"type_": "TRAGEDY"}, "negative": True})
        self.assertEqual(_lines(out), [("Content: tragedy and conflict (excluded)", "added")])

    def test_location_and_brand_list_named(self):
        brands = f"customers/{CID}/sharedSets/55"
        ads = FakeAds({"geoTargetConstants/2840": ("geo_target_constant", {"name": "United States"}),
                       brands: ("shared_set", {"name": "Competitors"})})
        out = _call(ads, items=[{"campaign_id": "11", "kind": "LOCATION", "action": "ADD", "location_id": "2840"},
                                {"campaign_id": "11", "kind": "LOCATION", "action": "ADD", "location_id": "2124", "exclude": True},
                                {"campaign_id": "11", "kind": "BRAND_LIST", "action": "ADD", "brand_list_id": "55"}])
        self.assertEqual([name for name, _ in _lines(out)],
                         ['Location "United States"', "Location 2124 (excluded)", 'Brand list "Competitors" (excluded)'])

    def test_a_failed_name_read_keeps_the_id(self):
        class Failing(FakeAds):
            def search(self, customer_id, query):
                if "geo_target_constant" in query:
                    raise RuntimeError("read failed")
                return super().search(customer_id, query)

        out = _call(Failing({}), items=[{"campaign_id": "11", "kind": "LOCATION", "action": "ADD", "location_id": "2840"}])
        self.assertEqual(_lines(out), [("Location 2840", "added")])

    def test_campaign_only_kind_refused_on_an_ad_group(self):
        with self.assertRaisesRegex(ValueError, "campaign, not the ad group"):
            _call(FakeAds({}), items=[{"campaign_id": "11", "ad_group_id": "7", "kind": "IP_BLOCK", "action": "ADD",
                                       "ip_address": "203.0.113.7"}])


class ModeStatusBidTests(unittest.TestCase):
    def test_set_mode_is_not_here(self):
        """Audience mode has one entry point: audience_mode on manage_campaigns / manage_ad_groups."""
        self.assertNotIn("SET_MODE", manage_targeting.ACTIONS)
        self.assertIn("audience_mode", manage_targeting.TOOL.description)
        with self.assertRaisesRegex(ValueError, "action one of"):
            _call(FakeAds({}), items=[{"campaign_id": "11", "kind": "AUDIENCE", "action": "SET_MODE", "mode": "TARGETING"}])

    def test_pause_one_criterion(self):
        key = f"customers/{CID}/adGroupCriteria/7~888"
        ads = FakeAds({key: ("ad_group_criterion", {"display_name": "Trail runners", "status": "ENABLED"})})
        out = _call(ads, items=[{"campaign_id": "11", "ad_group_id": "7", "kind": "AUDIENCE", "action": "PAUSE", "criterion_id": "888"}])
        self.assertEqual(ads.requests[0]["mutate_operations"][0]["ad_group_criterion_operation"]["update"],
                         {"resource_name": key, "status": "PAUSED"})
        self.assertEqual(out["change_items"][0]["primary_key_readable"], "Trail runners")

    def test_cpm_bid_on_a_display_placement(self):
        key = f"customers/{CID}/adGroupCriteria/7~888"
        ads = FakeAds({key: ("ad_group_criterion", {"display_name": "news.example", "cpm_bid_micros": 0}),
                       **_campaign_state(channel="DISPLAY", strategy="MANUAL_CPM")})
        _call(ads, items=[{"campaign_id": "11", "ad_group_id": "7", "kind": "PLACEMENT", "action": "SET_BID",
                           "criterion_id": "888", "bid": 4.5}])
        self.assertEqual(ads.requests[0]["mutate_operations"][0]["ad_group_criterion_operation"]["update"],
                         {"resource_name": key, "cpm_bid_micros": 4_500_000})

    def test_set_bid_follows_the_strategy(self):
        key = f"customers/{CID}/adGroupCriteria/7~888"
        for strategy, path, warned in (("MANUAL_CPV", "cpv_bid_micros", False), ("MANUAL_CPC", "cpc_bid_micros", False),
                                       ("TARGET_SPEND", "cpc_bid_micros", True)):
            ads = FakeAds({key: ("ad_group_criterion", {"display_name": "Shoes", path: 0}),
                           **_campaign_state(channel="VIDEO" if strategy == "MANUAL_CPV" else "SEARCH", strategy=strategy)})
            out = _call(ads, items=[{"campaign_id": "11", "ad_group_id": "7", "kind": "AUDIENCE", "action": "SET_BID",
                                     "criterion_id": "888", "bid": 0.25}])
            with self.subTest(strategy=strategy):
                self.assertEqual(ads.requests[0]["mutate_operations"][0]["ad_group_criterion_operation"]["update"],
                                 {"resource_name": key, path: 250_000})
                self.assertEqual(bool(out["change_items"][0]["warnings"]), warned)

    def test_hours_are_whole(self):
        with self.assertRaisesRegex(ValueError, "whole hours"):
            _call(FakeAds({}), items=[{"campaign_id": "11", "kind": "AD_SCHEDULE", "action": "ADD", "day": "MONDAY",
                                       "start_hour": 9.5, "end_hour": 17}])
        ads = FakeAds({})
        _call(ads, items=[{"campaign_id": "11", "kind": "AD_SCHEDULE", "action": "ADD", "day": "MONDAY",
                           "start_hour": 9.0, "end_hour": "17"}])
        self.assertEqual((_create(ads)["ad_schedule"]["start_hour"], _create(ads)["ad_schedule"]["end_hour"]), (9, 17))

    def test_quarter_hour_schedule(self):
        ads = FakeAds({})
        out = _call(ads, items=[{"campaign_id": "11", "kind": "AD_SCHEDULE", "action": "ADD", "day": "MONDAY", "start_hour": 9,
                                 "start_minute": 15, "end_hour": 17, "end_minute": 45}])
        self.assertEqual(_create(ads)["ad_schedule"], {"day_of_week": "MONDAY", "start_hour": 9, "end_hour": 17,
                                                      "start_minute": "FIFTEEN", "end_minute": "FORTY_FIVE"})
        self.assertEqual(_lines(out), [("Monday 09:15-17:45", "added")])

    def test_odd_minute_refused(self):
        with self.assertRaisesRegex(ValueError, "0, 15, 30 or 45"):
            _call(FakeAds({}), items=[{"campaign_id": "11", "kind": "AD_SCHEDULE", "action": "ADD", "day": "MONDAY",
                                       "start_hour": 9, "start_minute": 10, "end_hour": 17}])

    def test_null_start_hour_refused_in_words(self):
        with self.assertRaisesRegex(ValueError, "start_hour and end_hour"):
            _call(FakeAds({}), items=[{"campaign_id": "11", "kind": "AD_SCHEDULE", "action": "ADD", "day": "MONDAY",
                                       "start_hour": None, "end_hour": 17}])


class AdGroupLocationTests(unittest.TestCase):
    def test_demand_gen_ad_group_location(self):
        ads = FakeAds(_campaign_state(channel="DEMAND_GEN", upgraded=True))
        _call(ads, items=[{"campaign_id": "11", "ad_group_id": "7", "kind": "LOCATION", "action": "ADD", "location_id": "2840"}])
        self.assertEqual(_group_create(ads), {"ad_group": GROUP, "location": {"geo_target_constant": "geoTargetConstants/2840"}})

    def test_demand_gen_ad_group_language(self):
        _planning._LANGUAGES["english"] = ("languageConstants/1000", "English")
        ads = FakeAds(_campaign_state(channel="DEMAND_GEN", upgraded=True))
        _call(ads, items=[{"campaign_id": "11", "ad_group_id": "7", "kind": "LANGUAGE", "action": "ADD", "language": "English"}])
        self.assertEqual(_group_create(ads), {"ad_group": GROUP, "language": {"language_constant": "languageConstants/1000"}})

    def test_the_campaign_is_read_once_for_many_ad_group_places(self):
        ads = FakeAds(_campaign_state(channel="DEMAND_GEN", upgraded=True))
        queries = []
        search = ads.search
        ads.search = lambda customer_id, query: queries.append(query) or search(customer_id, query)
        _call(ads, items=[{"campaign_id": "11", "ad_group_id": "7", "kind": "LOCATION", "action": "ADD", "location_id": loc}
                          for loc in ("2840", "2124", "2826")])
        self.assertEqual(sum("upgraded_targeting" in q for q in queries), 1)

    def test_search_ad_group_location_refused(self):
        with self.assertRaisesRegex(ValueError, "Demand Gen campaign with per-ad-group targeting"):
            _call(FakeAds(_campaign_state()), items=[{"campaign_id": "11", "ad_group_id": "7", "kind": "LANGUAGE",
                                                      "action": "ADD", "language": "en"}])


if __name__ == "__main__":
    unittest.main()
