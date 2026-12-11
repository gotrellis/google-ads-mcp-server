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
        _call(ads, items=[{"campaign_id": "11", "kind": "LOCATION", "action": "REMOVE", "criterion_id": "777"}])
        self.assertEqual(ads.requests[0]["mutate_operations"][0]["campaign_criterion_operation"], {"remove": key})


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


if __name__ == "__main__":
    unittest.main()
