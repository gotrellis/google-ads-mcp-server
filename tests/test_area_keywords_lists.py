"""Keywords (replace, URL options, exemptions), placement lists, account negatives, list rename and remove (task F7).

Run with: ``uv run python -m unittest tests.test_area_keywords_lists``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from google_ads_mcp.tools import find_brands, manage_keywords, manage_negative_keywords, manage_shared_negative_lists  # isort: skip
from google_ads_mcp.launch import steps
from tests.test_area_adgroups_ads_keywords import AG, KW, KeywordFake, _state
from tests.test_area_negatives import ScopeFake
from tests.test_engine import CID, FakeAds, _client
from tests.test_launch_shopping import _build, _by, _campaign, _tree

SET = f"customers/{CID}/sharedSets/44"
ACCT_SET = f"customers/{CID}/sharedSets/45"
KEY = {"policy_name": "Trademarks", "violating_text": "acme"}


def _call(tool, ads, **args):
    out = tool.call(_client(ads), {"customer_id": CID, "_account_currency": "USD", **args})
    return json.loads(out[0].text)


def _ops(ads, kind=None):
    ops = [next(iter(op.items())) for op in ads.requests[0]["mutate_operations"]]
    return [body for k, body in ops if kind is None or k == kind]


def _ns(**kw):
    return SimpleNamespace(**kw)


class NegativePlacementTests(unittest.TestCase):
    def test_placements_at_campaign_or_ad_group_level_are_refused_in_words(self):
        for level in ("CAMPAIGN", "AD_GROUP"):
            with self.subTest(level=level), self.assertRaisesRegex(ValueError, "placement exclusion list .* manage_targeting"):
                _call(manage_negative_keywords, FakeAds({}), operation="CREATE", level=level, target_id="11",
                      placements=[{"url": "example.com"}])


class ReplaceTests(unittest.TestCase):
    def test_replace_match_type_one_call(self):
        ads = KeywordFake(_state())
        out = _call(manage_keywords, ads, operation="REPLACE", items=[{"ad_group_id": "7", "criterion_id": "555", "match_type": "EXACT"}],
                    exempt_policy_keys=[KEY])
        create, remove = [next(iter(op.values())) for op in ads.requests[0]["mutate_operations"]]
        self.assertEqual(len(ads.requests), 1)
        self.assertEqual(create["create"], {"ad_group": AG, "status": "ENABLED", "keyword": {"text": "wool rugs", "match_type": "EXACT"},
                                            "cpc_bid_micros": 900_000})
        self.assertEqual(create["exempt_policy_violation_keys"], [KEY])
        self.assertEqual(remove, {"remove": KW})  # no exemption on a removal
        self.assertEqual(sorted({c["operation"] for c in out["change_items"]}), ["CREATE", "REMOVE"])  # one card, both parts
        applied = _call(manage_keywords, ads, operation="REPLACE", validate_only=False, checksum=out["checksum"],
                        items=[{"ad_group_id": "7", "criterion_id": "555", "match_type": "EXACT"}], exempt_policy_keys=[KEY])
        self.assertIs(ads.requests[-1]["partial_failure"], False)  # all or nothing
        self.assertIn("status", applied)

    def test_replace_carries_landing_pages_and_url_options(self):
        state = _state()
        state[KW][1].update({"final_urls": ["https://a.com/rugs"], "final_mobile_urls": ["https://m.a.com/rugs"],
                             "tracking_url_template": "{lpurl}?k=1", "final_url_suffix": "src=kw",
                             "url_custom_parameters": [{"key": "season", "value": "winter"}]})
        ads = KeywordFake(state)
        _call(manage_keywords, ads, operation="REPLACE",
              items=[{"ad_group_id": "7", "criterion_id": "555", "match_type": "EXACT", "final_url_suffix": "src=new"}])
        create = _ops(ads)[0]["create"]
        self.assertEqual({k: create[k] for k in ("final_urls", "final_mobile_urls", "tracking_url_template",
                                                 "final_url_suffix", "url_custom_parameters")},
                         {"final_urls": ["https://a.com/rugs"], "final_mobile_urls": ["https://m.a.com/rugs"],
                          "tracking_url_template": "{lpurl}?k=1", "final_url_suffix": "src=new",
                          "url_custom_parameters": [{"key": "season", "value": "winter"}]})

    def test_replace_text_and_refuses_a_keyword_already_there(self):
        ads = KeywordFake(_state())
        _call(manage_keywords, ads, operation="REPLACE", items=[{"ad_group_id": "7", "criterion_id": "555", "text": "Wool Runners"}])
        self.assertEqual(_ops(ads)[0]["create"]["keyword"], {"text": "Wool Runners", "match_type": "PHRASE"})
        with self.assertRaisesRegex(ValueError, "already"):
            _call(manage_keywords, KeywordFake(_state()), operation="REPLACE",
                  items=[{"ad_group_id": "7", "criterion_id": "555", "match_type": "PHRASE"}])

    def test_keyword_limits_come_from_the_settings_builder(self):
        for item in ({"text": "x" * 81}, {"text": " ".join(["w"] * 11)}):
            with self.assertRaisesRegex(ValueError, "characters|words"):
                _call(manage_keywords, KeywordFake(_state()), operation="CREATE", items=[{"ad_group_id": "7", "match_type": "EXACT", **item}])

    def test_url_options_on_create_and_update(self):
        ads = KeywordFake(_state())
        _call(manage_keywords, ads, operation="CREATE", items=[{
            "ad_group_id": "7", "text": "new rugs", "match_type": "EXACT", "tracking_template": "{lpurl}?a=1", "final_url_suffix": "x=1",
            "custom_parameters": [{"key": "c", "value": "v"}], "mobile_final_urls": ["https://m.a.com"]}])
        create = _ops(ads)[0]["create"]
        self.assertEqual((create["tracking_url_template"], create["final_url_suffix"], create["final_mobile_urls"]),
                         ("{lpurl}?a=1", "x=1", ["https://m.a.com"]))
        self.assertEqual(create["url_custom_parameters"], [{"key": "c", "value": "v"}])
        ads = KeywordFake(_state())
        _call(manage_keywords, ads, items=[{"ad_group_id": "7", "criterion_id": "555", "final_url_suffix": ""}])
        self.assertEqual(_ops(ads)[0]["update_mask"], {"paths": ["final_url_suffix"]})

    def test_exemptions_ride_a_create_not_an_update(self):
        ads = KeywordFake(_state())
        _call(manage_keywords, ads, operation="CREATE", items=[{"ad_group_id": "7", "text": "acme rugs", "match_type": "EXACT"}], exempt_policy_keys=[KEY])
        self.assertEqual(_ops(ads)[0]["exempt_policy_violation_keys"], [KEY])
        self.assertIn("exempt_policy_keys", manage_keywords.TOOL.input_schema["properties"])
        ads = KeywordFake(_state())
        _call(manage_keywords, ads, items=[{"ad_group_id": "7", "criterion_id": "555", "status": "PAUSED"}], exempt_policy_keys=[KEY])
        self.assertNotIn("exempt_policy_violation_keys", _ops(ads)[0])


class PlacementListTests(unittest.TestCase):
    def test_placement_exclusion_list(self):
        ads = FakeAds({})
        _call(manage_shared_negative_lists, ads, operation="CREATE", items=[{"name": "Junk", "type": "PLACEMENT"}])
        self.assertEqual(_ops(ads)[0]["create"], {"name": "Junk", "type": "NEGATIVE_PLACEMENTS"})
        ads = ScopeFake({SET: ("shared_set", {"name": "Junk", "type": "NEGATIVE_PLACEMENTS"})},
                        {"FROM campaign_shared_set": [], "FROM shared_criterion": []})
        out = _call(manage_negative_keywords, ads, operation="CREATE", level="SHARED_SET", target_id="44", placements=[
            {"url": "junk.example"}, {"app_id": "2-com.junk.app"}, {"youtube_channel_id": "UC1"}, {"youtube_video_id": "v1"}])
        creates = [op["create"] for op in _ops(ads, "shared_criterion_operation")]
        self.assertEqual(creates, [{"shared_set": SET, "placement": {"url": "junk.example"}},
                                   {"shared_set": SET, "mobile_application": {"app_id": "2-com.junk.app"}},
                                   {"shared_set": SET, "youtube_channel": {"channel_id": "UC1"}},
                                   {"shared_set": SET, "youtube_video": {"video_id": "v1"}}])
        self.assertEqual(len(out["change_items"]), 4)

    def test_placement_items_are_checked(self):
        ads = ScopeFake({SET: ("shared_set", {"name": "Junk", "type": "NEGATIVE_PLACEMENTS"})}, {"FROM campaign_shared_set": []})
        for bad in ({}, {"url": "a.com", "app_id": "1-1"}, {"app_id": "com.x"}):
            with self.assertRaises(ValueError):
                _call(manage_negative_keywords, ads, operation="CREATE", level="SHARED_SET", target_id="44", placements=[bad])
        with self.assertRaisesRegex(ValueError, "placement list"):  # keywords don't go in a placement list
            _call(manage_negative_keywords, ads, operation="CREATE", level="SHARED_SET", target_id="44",
                  keywords=[{"text": "a", "match_type": "EXACT"}])



class BrandTests(unittest.TestCase):
    def test_find_brands(self):
        seen = {}

        class Service:
            def suggest_brands(self, request):
                seen.update(request)
                # The real v26 message, so a field name it lacks fails here as it did live.
                from google.ads.googleads.v26.services.types.brand_suggestion_service import BrandSuggestion

                return _ns(brands=[BrandSuggestion(id="b1", name="Acme", urls=["acme.com"], state="APPROVED")])

        out = json.loads(find_brands.call(_ns(get_service=lambda n: Service()), {"customer_id": CID, "prefix": "Ac"})[0].text)
        self.assertEqual(out["brands"], [{"id": "b1", "name": "Acme", "url": "acme.com", "state": "APPROVED"}])
        self.assertEqual((seen["brand_prefix"], seen["customer_id"]), ("Ac", CID))

    def test_create_brand_list_with_brands(self):
        ads = FakeAds({})
        out = _call(manage_shared_negative_lists, ads, operation="CREATE",
                    items=[{"name": "Rivals", "type": "BRAND", "brands": [{"id": "/g/11v9yks6t9", "name": "Acme"}, {"id": "12", "name": "Zeta"}]}])
        ops = _ops(ads)
        self.assertEqual(len(ads.requests), 1)
        self.assertEqual(ops[0]["create"], {"resource_name": f"customers/{CID}/sharedSets/-1", "name": "Rivals", "type": "BRANDS"})
        self.assertEqual([o["create"] for o in ops[1:]], [{"shared_set": f"customers/{CID}/sharedSets/-1", "brand": {"entity_id": "/g/11v9yks6t9"}},
                                                           {"shared_set": f"customers/{CID}/sharedSets/-1", "brand": {"entity_id": "12"}}])
        shown = " ".join(str(c) for c in out["change_items"])
        self.assertIn("Acme", shown)
        with self.assertRaisesRegex(ValueError, "find_brands"):
            _call(manage_shared_negative_lists, FakeAds({}), operation="CREATE", items=[{"name": "B", "type": "BRAND"}])

    def test_add_and_remove_brands(self):
        member = f"customers/{CID}/sharedCriteria/44~13"
        beta = _ns(shared_criterion=_ns(resource_name=member, brand=_ns(entity_id="13", display_name="Beta")))
        ads = ScopeFake({SET: ("shared_set", {"type": "BRANDS"})}, {"FROM shared_criterion": []})
        _call(manage_shared_negative_lists, ads, operation="ADD_BRANDS", items=[{"shared_set_id": "44", "brands": [{"id": "13", "name": "Beta"}]}])
        self.assertEqual(_ops(ads)[0]["create"], {"shared_set": SET, "brand": {"entity_id": "13"}})
        ads = ScopeFake({SET: ("shared_set", {"type": "BRANDS"})}, {"FROM shared_criterion": [beta]})
        out = _call(manage_shared_negative_lists, ads, operation="ADD_BRANDS", items=[{"shared_set_id": "44", "brands": [
            {"id": "13", "name": "Beta"}, {"id": "14", "name": "Gamma"}, {"id": "14", "name": "Gamma"}]}])
        self.assertEqual(_ops(ads), [{"create": {"shared_set": SET, "brand": {"entity_id": "14"}}}])  # Beta there, Gamma once
        self.assertEqual([(s["name"], s["reason"]) for s in out["skipped"]], [("Beta", "already in the list"), ("Gamma", "given twice")])
        for kind, message in (("NEGATIVE_KEYWORDS", "is a negative keyword list; brands go only in a brand list"),
                              ("", "was not found")):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, message):
                _call(manage_shared_negative_lists, ScopeFake({SET: ("shared_set", {"type": kind})} if kind else {}, {}),
                      operation="ADD_BRANDS", items=[{"shared_set_id": "44", "brands": [{"id": "13", "name": "Beta"}]}])
        ads = ScopeFake({}, {"FROM shared_criterion": [_ns(shared_criterion=_ns(resource_name=member, brand=_ns(entity_id="13", display_name="Beta")))]})
        out = _call(manage_shared_negative_lists, ads, operation="REMOVE_BRANDS", items=[{"shared_set_id": "44", "brands": ["13"]}])
        self.assertEqual(_ops(ads), [{"remove": member}])
        self.assertEqual(out["change_items"][0]["primary_key_readable"], "Beta")


class AccountNegativeTests(unittest.TestCase):
    def test_account_negative_list(self):
        ads = FakeAds({})
        _call(manage_shared_negative_lists, ads, operation="CREATE", items=[{"name": "Account negatives", "type": "ACCOUNT_KEYWORD"}])
        self.assertEqual(_ops(ads)[0]["create"], {"name": "Account negatives", "type": "ACCOUNT_LEVEL_NEGATIVE_KEYWORDS"})
        ads = FakeAds({ACCT_SET: ("shared_set", {"name": "Account negatives", "type": "ACCOUNT_LEVEL_NEGATIVE_KEYWORDS"})})
        _call(manage_shared_negative_lists, ads, operation="ATTACH", items=[{"shared_set_id": "45"}])
        self.assertEqual(_ops(ads, "customer_negative_criterion_operation")[0]["create"], {"negative_keyword_list": {"shared_set": ACCT_SET}})
        # a placement list attaches the same way, as a placement list
        ads = FakeAds({SET: ("shared_set", {"name": "Junk", "type": "NEGATIVE_PLACEMENTS"})})
        _call(manage_shared_negative_lists, ads, operation="ATTACH", items=[{"shared_set_id": "44"}])
        self.assertEqual(_ops(ads)[0]["create"], {"placement_list": {"shared_set": SET}})
        # an ordinary keyword list goes on campaigns, not the account
        ads = FakeAds({SET: ("shared_set", {"name": "Competitors", "type": "NEGATIVE_KEYWORDS"})})
        with self.assertRaisesRegex(ValueError, "campaign"):
            _call(manage_shared_negative_lists, ads, operation="ATTACH", items=[{"shared_set_id": "44"}])

    def test_account_detach_finds_the_link(self):
        link = f"customers/{CID}/customerNegativeCriteria/901"
        ads = ScopeFake({ACCT_SET: ("shared_set", {"name": "Account negatives"})}, {
            "FROM customer_negative_criterion": [_ns(customer_negative_criterion=_ns(
                resource_name=link, negative_keyword_list=_ns(shared_set=ACCT_SET), placement_list=_ns(shared_set=""))),
                _ns(customer_negative_criterion=_ns(resource_name=f"{link}9", negative_keyword_list=_ns(shared_set="other"),
                                                    placement_list=_ns(shared_set="")))]})
        _call(manage_shared_negative_lists, ads, operation="DETACH", items=[{"shared_set_id": "45"}])
        self.assertEqual(_ops(ads, "customer_negative_criterion_operation"), [{"remove": link}])

    def test_account_level_keywords_go_in_the_accounts_list(self):
        ads = ScopeFake({ACCT_SET: ("shared_set", {"name": "Account negatives", "type": "ACCOUNT_LEVEL_NEGATIVE_KEYWORDS"})}, {
            "shared_set.type = 'ACCOUNT_LEVEL_NEGATIVE_KEYWORDS'": [_ns(shared_set=_ns(resource_name=ACCT_SET))],
            "FROM campaign_shared_set": [], "ad_group_criterion.negative = FALSE": [], "FROM shared_criterion": []})
        out = _call(manage_negative_keywords, ads, operation="CREATE", level="ACCOUNT", keywords=[{"text": "free", "match_type": "PHRASE"}])
        self.assertEqual(_ops(ads, "shared_criterion_operation")[0]["create"], {"shared_set": ACCT_SET, "keyword": {"text": "free", "match_type": "PHRASE"}})
        self.assertIn("every campaign", " ".join(out["change_items"][0]["warnings"]))
        with self.assertRaisesRegex(ValueError, "account"):  # none yet: say how to make one
            _call(manage_negative_keywords, ScopeFake({}, {"shared_set.type = 'ACCOUNT_LEVEL_NEGATIVE_KEYWORDS'": []}),
                  operation="CREATE", level="ACCOUNT", keywords=[{"text": "free", "match_type": "PHRASE"}])


class ListRenameRemoveTests(unittest.TestCase):
    def test_rename_and_remove_list(self):
        ads = FakeAds({SET: ("shared_set", {"name": "Competitors", "status": "ENABLED"})})
        out = _call(manage_shared_negative_lists, ads, operation="RENAME", items=[{"shared_set_id": "44", "name": "Rivals"}])
        self.assertEqual(_ops(ads)[0]["update_mask"], {"paths": ["name"]})
        self.assertEqual((out["change_items"][0]["original_value_readable"], out["change_items"][0]["value_readable"]), ("Competitors", "Rivals"))
        ads = ScopeFake({SET: ("shared_set", {"name": "Competitors", "status": "ENABLED"})},
                        {"FROM campaign_shared_set": [_ns(campaign=_ns(name="Brand", resource_name="c"))]})
        out = _call(manage_shared_negative_lists, ads, operation="REMOVE", items=[{"shared_set_id": "44"}])
        self.assertEqual(_ops(ads), [{"remove": SET}])
        line = out["change_items"][0]
        self.assertTrue(line["permanent"])
        self.assertIn("permanent", line["warnings"][0])
        self.assertIn("Brand", " ".join(line["warnings"]))
        self.assertIn("name", manage_shared_negative_lists.CHANGES["SharedSet"])


class ShoppingLaunchNegativeTests(unittest.TestCase):
    def test_shopping_launch_negatives(self):
        self.assertEqual(steps.question("shopping_campaign", "negative_keywords").kind, "list")
        items = _build(_tree(_campaign(negative_keywords=[{"text": "free", "match_type": "BROAD"}])))
        negatives = [i for i in _by(items, "campaign_criterion") if i.fields.get("keyword.text") == "free"]
        self.assertEqual(len(negatives), 1)
        self.assertEqual((negatives[0].fields["negative"], negatives[0].fields["keyword.match_type"]), (True, "BROAD"))
        with self.assertRaisesRegex(ValueError, "81 characters"):
            _build(_tree(_campaign(negative_keywords=[{"text": "x" * 81, "match_type": "BROAD"}])))


if __name__ == "__main__":
    unittest.main()
