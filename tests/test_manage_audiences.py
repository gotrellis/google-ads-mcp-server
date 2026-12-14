"""manage_audiences: custom segments (made, edited, removed), website visitor lists, combined lists, lookalikes and
empty customer lists.

Run with: ``uv run python -m unittest tests.test_manage_audiences``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from google_ads_mcp.tools import manage_audiences, manage_labels
from tests.test_engine import CID, FakeAds, _client, _google_refusal, _row

ITEM = {"kind": "CUSTOM_SEGMENT", "action": "ADD", "name": "Trail runners", "members": [
    {"kind": "KEYWORD", "value": "trail running shoes"}, {"kind": "URL", "value": "https://runner.example/blog"},
    {"kind": "APP", "value": "com.strava"}, {"kind": "PLACE_CATEGORY", "value": "1020"}]}


class FakeServices:
    """GoogleAdsService.search (the name read, and the read-back of what was made) and CustomAudienceService."""

    def __init__(self, existing=(), raise_on_commit=None, raise_on_validate=None):
        self.existing = {f"customers/{CID}/customAudiences/{i}": n for i, n in existing}
        self.values: dict[str, dict] = {}  # resource name -> its other fields (members, status...)
        self.requests, self.queries = [], []
        self.raise_on_commit, self.raise_on_validate = raise_on_commit, raise_on_validate

    def get_service(self, name):
        return self

    def search(self, customer_id, query):
        self.queries.append(query)
        if "custom_audience.name IN" in query:  # the read of existing names, honouring the ENABLED filter
            return [SimpleNamespace(custom_audience=SimpleNamespace(id=rn.rsplit("/", 1)[-1], name=n))
                    for rn, n in self.existing.items() if "status = 'ENABLED'" in query]
        return [_row("custom_audience", rn, {"name": n, "type_": "AUTO", "status": "ENABLED", **self.values.get(rn, {})})
                for rn, n in self.existing.items() if rn in query]

    def mutate_custom_audiences(self, request):
        self.requests.append(request)
        if request.get("validate_only"):
            if self.raise_on_validate:
                raise self.raise_on_validate
            return SimpleNamespace(results=[], partial_failure_error=None)
        if self.raise_on_commit:
            raise self.raise_on_commit
        results = []
        for i, op in enumerate(request["operations"]):
            if "update" in op:  # applied as Google would: each path of the mask
                rn = op["update"]["resource_name"]
                for path in op["update_mask"]["paths"]:
                    if path == "name":
                        self.existing[rn] = op["update"]["name"]
                    else:
                        self.values.setdefault(rn, {})[path] = op["update"][path]
            elif "remove" in op:
                rn = op["remove"]
                self.values.setdefault(rn, {})["status"] = "REMOVED"
            else:
                rn = f"customers/{CID}/customAudiences/{500 + i}"
                self.existing[rn] = op["create"]["name"]
            results.append(SimpleNamespace(resource_name=rn))
        return SimpleNamespace(results=results, partial_failure_error=None)


def _call(fake, **args):
    return json.loads(manage_audiences.call(fake, {"customer_id": CID, **args})[0].text)


class PreviewTests(unittest.TestCase):
    def test_add_previews_through_the_custom_audience_service(self):
        fake = FakeServices()
        out = _call(fake, items=[ITEM])
        self.assertEqual(out["status"], "PROPOSED")
        self.assertTrue(out["checksum"])
        request = fake.requests[0]
        self.assertTrue(request["validate_only"])
        self.assertNotIn("mutate_operations", request)
        create = request["operations"][0]["create"]
        self.assertEqual((create["name"], create["type_"]), ("Trail runners", "AUTO"))
        self.assertEqual(create["members"], [
            {"member_type": "KEYWORD", "keyword": "trail running shoes"},
            {"member_type": "URL", "url": "https://runner.example/blog"},
            {"member_type": "APP", "app": "com.strava"},
            {"member_type": "PLACE_CATEGORY", "place_category": 1020}])

    def test_preview_and_apply_answers_have_the_keys_of_another_manage_tool(self):
        label = {"operation": "CREATE", "name": "Sale"}
        ads = FakeAds({})
        ads_client = _client(ads)
        preview_label = json.loads(manage_labels.call(ads_client, {"customer_id": CID, **label})[0].text)
        fake = FakeServices()
        preview = _call(fake, items=[ITEM])
        self.assertEqual(set(preview), set(preview_label) | {"reused"})
        self.assertEqual(set(preview["change_items"][0]), set(preview_label["change_items"][0]))
        applied_label = json.loads(manage_labels.call(
            ads_client, {"customer_id": CID, **label, "validate_only": False, "checksum": preview_label["checksum"]})[0].text)
        applied = _call(fake, items=[ITEM], validate_only=False, checksum=preview["checksum"])
        self.assertEqual(set(applied), set(applied_label) | {"reused"})
        # (the label's fake has no read-back, so its result says "unknown" with a reason; ours reads back and has an id)
        self.assertEqual(set(applied["results"][0]), set(applied_label["results"][0]) - {"reason"} | {"id"})

    def test_existing_name_returns_its_id_and_sends_nothing(self):
        fake = FakeServices(existing=[(321, "Trail runners")])
        out = _call(fake, items=[ITEM], validate_only=False, checksum="whatever")
        self.assertEqual(fake.requests, [])
        self.assertEqual(out["status"], "NOTHING_TO_DO")  # what _area.respond says when a call changes nothing
        self.assertEqual(out["results"], [{"item_key": f"customers/{CID}/customAudiences/321", "name": "Trail runners",
                                           "id": "321", "reused": True}])

    def test_reused_and_new_in_one_call(self):
        fake = FakeServices(existing=[(321, "Trail runners")])
        out = _call(fake, items=[ITEM, {**ITEM, "name": "Road runners"}])
        self.assertEqual([r["id"] for r in out["reused"]], ["321"])
        self.assertEqual([c["primary_key_readable"] for c in out["change_items"]], ["Road runners"] * len(out["change_items"]))

    def test_the_name_match_is_case_sensitive(self):
        fake = FakeServices(existing=[(321, "trail runners")])
        out = _call(fake, items=[ITEM])
        self.assertEqual(out["status"], "PROPOSED")

    def test_the_name_read_takes_only_enabled_segments_and_escapes_the_name(self):
        fake = FakeServices()
        _call(fake, items=[{**ITEM, "name": "O'Neil \\ co"}])
        self.assertIn("custom_audience.status = 'ENABLED'", fake.queries[0])
        self.assertIn("IN ('O\\'Neil \\\\ co')", fake.queries[0])

    def test_a_removed_segment_of_the_same_name_is_not_reused(self):
        fake = FakeServices(existing=[(321, "Trail runners")])
        fake.search = lambda customer_id, query: [] if "status = 'ENABLED'" in query else fake.existing  # REMOVED ones never match
        self.assertEqual(_call(fake, items=[ITEM])["status"], "PROPOSED")

    def test_the_same_name_twice_is_refused(self):
        with self.assertRaisesRegex(ValueError, "'Trail runners' is asked for twice"):
            _call(FakeServices(), items=[ITEM, ITEM])

    def test_google_refusing_the_preview_is_an_error_naming_why(self):
        refusal = _google_refusal(("A custom audience with this name exists.", 0, None, None))
        with self.assertRaisesRegex(ValueError, "Google refused"):
            _call(FakeServices(raise_on_validate=refusal), items=[ITEM])


class ApplyTests(unittest.TestCase):
    def test_apply_needs_the_checksum_and_returns_the_new_id(self):
        fake = FakeServices()
        checksum = _call(fake, items=[ITEM])["checksum"]
        with self.assertRaisesRegex(ValueError, "checksum"):
            _call(fake, items=[ITEM], validate_only=False)
        self.assertEqual(_call(fake, items=[ITEM], validate_only=False, checksum="0" * 16)["status"], "STALE")
        out = _call(fake, items=[ITEM], validate_only=False, checksum=checksum)
        self.assertEqual(out["status"], "APPLIED")
        self.assertEqual((out["results"][0]["outcome"], out["results"][0]["id"]), ("applied", "500"))
        self.assertFalse(fake.requests[-1].get("validate_only"))
        self.assertNotIn("partial_failure", fake.requests[-1])

    def test_a_name_that_appears_after_the_preview_is_stale(self):
        fake = FakeServices()
        checksum = _call(fake, items=[ITEM, {**ITEM, "name": "Road runners"}])["checksum"]
        fake.existing[f"customers/{CID}/customAudiences/9"] = "Road runners"
        out = _call(fake, items=[ITEM, {**ITEM, "name": "Road runners"}], validate_only=False, checksum=checksum)
        self.assertEqual(out["status"], "STALE")
        self.assertEqual([r for r in fake.requests if not r.get("validate_only")], [])

    def test_a_transient_google_error_is_unknown_never_refused(self):
        from google.ads.googleads.v26.errors.types.errors import ErrorCode
        from google.ads.googleads.v26.errors.types.internal_error import InternalErrorEnum

        code = ErrorCode(internal_error=InternalErrorEnum.InternalError.TRANSIENT_ERROR)
        fake = FakeServices(raise_on_commit=_google_refusal(("Try again.", None, code, None)))
        checksum = _call(fake, items=[ITEM])["checksum"]
        out = _call(fake, items=[ITEM], validate_only=False, checksum=checksum)
        self.assertEqual(out["status"], "UNKNOWN")
        self.assertEqual(out["results"][0]["outcome"], "unknown")

    def test_a_refusal_at_apply_is_not_applied_with_the_reason(self):
        fake = FakeServices(raise_on_commit=_google_refusal(("Name already used.", 0, None, None)))
        checksum = _call(fake, items=[ITEM])["checksum"]
        out = _call(fake, items=[ITEM], validate_only=False, checksum=checksum)
        self.assertEqual(out["status"], "NOT_APPLIED")
        self.assertEqual(out["results"][0]["outcome"], "not_applied")
        self.assertIn("Name already used", out["results"][0]["reason"])


class MixingTests(unittest.TestCase):
    def test_a_custom_segment_is_never_sent_with_other_kinds_in_either_order(self):
        from google_ads_mcp.tools import _engine
        from google_ads_mcp.tools._engine import ItemChange

        label = ItemChange(resource="label", key=f"customers/{CID}/labels/-1", operation="CREATE", fields={"name": "Sale"})
        segment = ItemChange(resource="custom_audience", key=f"customers/{CID}/customAudiences/-2", operation="CREATE",
                             fields={"name": "Runners", "members": []}, write_only=["members"])
        for items in ([label, segment], [segment, label]):
            ads = FakeAds({})
            with self.subTest(first=items[0].resource), self.assertRaisesRegex(ValueError, "on their own"):
                _engine.run(_client(ads), CID, items, validate_only=True, checksum=None, currency="USD")
            self.assertEqual(ads.requests, [])


class RefusalTests(unittest.TestCase):
    def test_bad_items(self):
        member = {"kind": "KEYWORD", "value": "x"}
        for item, words in (
            ({**ITEM, "action": "REMOVE"}, "custom_segment_id"),
            ({**ITEM, "kind": "AUDIENCE"}, "CUSTOM_SEGMENT"),
            ({**ITEM, "name": " "}, "name"),
            ({**ITEM, "members": []}, "member"),
            ({**ITEM, "type": "INTEREST"}, "AUTO"),
            ({**ITEM, "members": [{"kind": "EMAIL", "value": "x"}]}, "KEYWORD"),
            ({**ITEM, "members": [{"kind": "KEYWORD", "value": "one two three four five six seven eight nine ten eleven"}]}, "10 words"),
            ({**ITEM, "members": [{"kind": "URL", "value": "runner.example"}]}, "http"),
            ({**ITEM, "members": [{"kind": "PLACE_CATEGORY", "value": "shops"}]}, "digits"),
            ({**ITEM, "members": [member, {"kind": "KEYWORD", "value": ""}]}, "value"),
        ):
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, words):
                _call(FakeServices(), items=[item])


SEGMENT = f"customers/{CID}/customAudiences/321"


class CustomSegmentEditTests(unittest.TestCase):
    def test_custom_segment_update_members(self):
        fake = FakeServices(existing=[(321, "Trail runners")])
        fake.values[SEGMENT] = {"members": [{"member_type": "KEYWORD", "keyword": "running shoes"}]}
        item = {"kind": "CUSTOM_SEGMENT", "action": "UPDATE", "custom_segment_id": "321",
                "members": [{"kind": "KEYWORD", "value": "trail running shoes"}, {"kind": "URL", "value": "https://runner.example"}]}
        out = _call(fake, items=[item])
        self.assertEqual(out["status"], "PROPOSED")
        op = fake.requests[0]["operations"][0]
        self.assertEqual(op["update_mask"], {"paths": ["members"]})
        self.assertEqual(op["update"]["members"], [{"member_type": "KEYWORD", "keyword": "trail running shoes"},
                                                   {"member_type": "URL", "url": "https://runner.example"}])
        line, = out["change_items"]
        self.assertEqual((line["entity_readable"], line["primary_key_readable"]), ("Custom segment", "Trail runners"))
        self.assertEqual(line["original_value_readable"], "keyword: running shoes")
        self.assertEqual(line["value_readable"], "keyword: trail running shoes, website: https://runner.example")
        applied = _call(fake, items=[item], validate_only=False, checksum=out["checksum"])
        self.assertEqual((applied["status"], applied["results"][0]["outcome"]), ("APPLIED", "applied"))

    def test_rename_type_and_description(self):
        fake = FakeServices(existing=[(321, "Trail runners")])
        fake.values[SEGMENT] = {"type_": "INTEREST"}  # an old segment's type reads in words
        out = _call(fake, items=[{"kind": "CUSTOM_SEGMENT", "action": "UPDATE", "custom_segment_id": "321",
                                  "name": "Trail fans", "type": "SEARCH", "description": "From the blog"}])
        op = fake.requests[0]["operations"][0]
        self.assertEqual(sorted(op["update_mask"]["paths"]), ["description", "name", "type_"])
        self.assertEqual({line["field_readable"]: line["value_readable"] for line in out["change_items"]},
                         {"name": "Trail fans", "type": "People who searched these terms", "description": "From the blog"})
        self.assertEqual({line["field_readable"]: line["original_value_readable"] for line in out["change_items"]}["type"],
                         "People with these interests")

    def test_remove_is_permanent(self):
        fake = FakeServices(existing=[(321, "Trail runners")])
        out = _call(fake, items=[{"kind": "CUSTOM_SEGMENT", "action": "REMOVE", "custom_segment_id": "321"}])
        self.assertEqual(fake.requests[0]["operations"], [{"remove": SEGMENT}])
        self.assertTrue(out["change_items"][0]["permanent"])
        applied = _call(fake, items=[{"kind": "CUSTOM_SEGMENT", "action": "REMOVE", "custom_segment_id": "321"}],
                        validate_only=False, checksum=out["checksum"])
        self.assertEqual(applied["results"][0]["outcome"], "applied")

    def test_an_update_with_nothing_to_change_is_refused(self):
        with self.assertRaisesRegex(ValueError, "name, type, description or members"):
            _call(FakeServices(existing=[(321, "Trail runners")]),
                  items=[{"kind": "CUSTOM_SEGMENT", "action": "UPDATE", "custom_segment_id": "321"}])


LIST = f"customers/{CID}/userLists/77"


def _lists(**extra):
    """A GoogleAdsService fake holding three user lists and ``extra`` (resource name -> fields)."""
    state = {f"customers/{CID}/userLists/{i}": ("user_list", {"name": n}) for i, n in
             ((1, "Past buyers"), (2, "Newsletter"), (3, "Returns"))}
    state.update({rn: ("user_list", values) for rn, values in extra.items()})
    ads = FakeAds(state)
    queries = []
    search = ads.search
    ads.search = lambda customer_id, query: queries.append(query) or search(customer_id, query)
    return ads, queries


def _list_call(ads, **args):
    return json.loads(manage_audiences.call(_client(ads), {"customer_id": CID, **args})[0].text)


def _visits(*rules, days=30):
    return {"rule": {"rule_item_groups": [
        {"rule_items": [{"name": "url__", "string_rule_item": {"operator": op, "value": value}}]} for op, value in rules]},
        "lookback_window_days": days}


class RemarketingListTests(unittest.TestCase):
    def test_remarketing_list_from_url_rule(self):
        ads, _ = _lists()
        out = _list_call(ads, items=[{"kind": "REMARKETING_LIST", "action": "ADD", "name": "Shoe page visitors",
                                      "urls": [{"value": "/shoes"}, {"operator": "STARTS_WITH", "value": "https://shop.example/boots"}],
                                      "exclude_urls": [{"value": "/thank-you"}], "membership_days": 60,
                                      "include_past_visitors": True}])
        self.assertEqual(out["status"], "PROPOSED")
        create = ads.requests[0]["mutate_operations"][0]["user_list_operation"]["create"]
        self.assertEqual(create, {
            "name": "Shoe page visitors", "membership_status": "OPEN",
            "rule_based_user_list": {
                "prepopulation_status": "REQUESTED",
                "flexible_rule_user_list": {
                    "inclusive_rule_operator": "OR",
                    # One operand per page: Google refuses several pages in one operand ("Too many", live).
                    "inclusive_operands": [_visits(("CONTAINS", "/shoes"), days=60),
                                           _visits(("STARTS_WITH", "https://shop.example/boots"), days=60)],
                    "exclusive_operands": [_visits(("CONTAINS", "/thank-you"), days=60)]}}})
        lines = {line["field_readable"]: line["value_readable"] for line in out["change_items"]}
        self.assertEqual(lines["visitors"], "Visited a page whose URL contains /shoes in the last 60 days or a page whose "
                         "URL starts with https://shop.example/boots in the last 60 days")
        self.assertEqual(lines["left out"], "Not those who visited a page whose URL contains /thank-you in the last 60 days")
        self.assertNotIn("inclusive rule operator", lines)
        self.assertEqual(lines["past visitors"], "Add people who visited in the last 30 days")
        self.assertEqual(out["change_items"][0]["entity_readable"], "Website visitor list")

    def test_membership_days_alone_keep_the_rules(self):
        from google.ads.googleads.v26.resources.types.user_list import UserList

        rules = {"inclusive_rule_operator": "OR", "inclusive_operands": [_visits(("CONTAINS", "/shoes"), days=30)]}
        ads, _ = _lists()
        read = ads.search  # a real message, as Google returns it (its JSON writes the 64-bit days as text)
        stored = UserList(resource_name=LIST, name="Shoe page visitors", rule_based_user_list={"flexible_rule_user_list": rules})
        ads.search = lambda customer_id, query: [SimpleNamespace(user_list=stored)] if LIST in query else read(customer_id, query)
        out = _list_call(ads, items=[{"kind": "REMARKETING_LIST", "action": "UPDATE", "user_list_id": "77",
                                      "membership_days": 90}])
        op = ads.requests[0]["mutate_operations"][0]["user_list_operation"]
        # Google selects only the rule's parts (inclusive_operands...), not flexible_rule_user_list whole (v26, live)
        self.assertEqual(op["update_mask"], {"paths": ["rule_based_user_list.flexible_rule_user_list.inclusive_operands"]})
        sent = op["update"]["rule_based_user_list"]["flexible_rule_user_list"]
        self.assertEqual(sent["inclusive_operands"], [_visits(("CONTAINS", "/shoes"), days=90)])
        line, = out["change_items"]
        self.assertEqual(line["primary_key_readable"], "Shoe page visitors")
        self.assertTrue(line["original_value_readable"].endswith("in the last 30 days"))
        self.assertTrue(line["value_readable"].endswith("in the last 90 days"))

    def test_new_pages_keep_the_lists_days_and_exclusions_can_be_cleared(self):
        from google.ads.googleads.v26.resources.types.user_list import UserList

        rules = {"inclusive_operands": [_visits(("CONTAINS", "/shoes"), days=45)],
                 "exclusive_operands": [_visits(("CONTAINS", "/thank-you"), days=45)]}
        ads, _ = _lists()
        stored = UserList(resource_name=LIST, name="Shoe page visitors", rule_based_user_list={"flexible_rule_user_list": rules})
        ads.search = lambda customer_id, query: [SimpleNamespace(user_list=stored)]
        out = _list_call(ads, items=[{"kind": "REMARKETING_LIST", "action": "UPDATE", "user_list_id": "77",
                                      "urls": [{"value": "/boots"}], "exclude_urls": []}])
        sent = ads.requests[0]["mutate_operations"][0]["user_list_operation"]["update"]["rule_based_user_list"]
        self.assertEqual(sent["flexible_rule_user_list"]["inclusive_operands"], [_visits(("CONTAINS", "/boots"), days=45)])
        self.assertEqual(sent["flexible_rule_user_list"]["exclusive_operands"], [])
        lines = {line["field_readable"]: (line["original_value_readable"], line["value_readable"]) for line in out["change_items"]}
        self.assertEqual(lines["left out"], ("Not those who visited a page whose URL contains /thank-you in the last 45 days",
                                             "no one"))

    def test_remarketing_list_of_people_who_bought(self):
        action = f"customers/{CID}/conversionActions/"
        ads, _ = _lists()
        ads.state.update({action + "41": ("conversion_action", {"name": "Purchase"}),
                          action + "42": ("conversion_action", {"name": "Add to cart"})})
        out = _list_call(ads, items=[{"kind": "REMARKETING_LIST", "action": "ADD", "name": "Bought in 30 days",
                                      "conversion_action_ids": ["41", "42"], "membership_days": 30}])
        create = ads.requests[0]["mutate_operations"][0]["user_list_operation"]["create"]
        self.assertEqual(create, {"name": "Bought in 30 days", "membership_status": "OPEN", "membership_life_span": 30,
                                  "basic_user_list": {"actions": [{"conversion_action": action + "41"},
                                                                  {"conversion_action": action + "42"}]}})
        lines = {line["field_readable"]: line["value_readable"] for line in out["change_items"]}
        self.assertEqual(lines["people who completed"], '"Purchase", "Add to cart"')
        self.assertEqual(lines["membership days"], "30")

    def test_a_conversion_list_takes_new_days_and_no_pages(self):
        ads, _ = _lists(**{LIST: {"name": "Bought", "type_": "REMARKETING", "membership_life_span": 30}})
        out = _list_call(ads, items=[{"kind": "REMARKETING_LIST", "action": "UPDATE", "user_list_id": "77",
                                      "membership_days": 60}])
        op = ads.requests[0]["mutate_operations"][0]["user_list_operation"]
        self.assertEqual((op["update_mask"], op["update"]["membership_life_span"]), ({"paths": ["membership_life_span"]}, 60))
        self.assertEqual(out["change_items"][0]["original_value_readable"], "30")
        with self.assertRaisesRegex(ValueError, "conversion_action_ids"):
            _list_call(ads, items=[{"kind": "REMARKETING_LIST", "action": "UPDATE", "user_list_id": "77",
                                    "urls": [{"value": "/shoes"}]}])
        with self.assertRaisesRegex(ValueError, "not both"):
            _list_call(ads, items=[{"kind": "REMARKETING_LIST", "action": "ADD", "name": "X", "urls": [{"value": "/a"}],
                                    "conversion_action_ids": ["41"]}])

    def test_past_visitors_added_count_as_asked(self):
        from google_ads_mcp.tools._engine import _same_field

        path = "rule_based_user_list.prepopulation_status"
        self.assertTrue(_same_field(path, "REQUESTED", "FINISHED"))
        self.assertFalse(_same_field(path, "REQUESTED", "FAILED"))

    def test_close_rename_and_search(self):
        ads, _ = _lists(**{LIST: {"name": "Shoe page visitors", "membership_status": "OPEN"}})
        out = _list_call(ads, items=[{"kind": "REMARKETING_LIST", "action": "UPDATE", "user_list_id": "77",
                                      "name": "Shoe visitors", "membership_status": "CLOSED", "eligible_for_search": True}])
        op = ads.requests[0]["mutate_operations"][0]["user_list_operation"]
        self.assertEqual(sorted(op["update_mask"]["paths"]), ["eligible_for_search", "membership_status", "name"])
        lines = {line["field_readable"]: (line["original_value_readable"], line["value_readable"]) for line in out["change_items"]}
        self.assertEqual(lines["membership"], ("Open (adds new people)", "Closed (adds no one new)"))

    def test_remove_reads_no_status(self):
        ads, queries = _lists(**{LIST: {"name": "Shoe page visitors"}})
        out = _list_call(ads, items=[{"kind": "REMARKETING_LIST", "action": "REMOVE", "user_list_id": "77"}])
        self.assertEqual(ads.requests[0]["mutate_operations"], [{"user_list_operation": {"remove": LIST}}])
        self.assertTrue(out["change_items"][0]["permanent"])
        self.assertFalse([q for q in queries if "user_list.status" in q])  # a user list has no status field

    def test_bad_lists(self):
        base = {"kind": "REMARKETING_LIST", "action": "ADD", "name": "Visitors", "urls": [{"value": "/shoes"}]}
        for item, words in (
            ({**base, "urls": []}, "urls"),
            ({**base, "membership_days": 541}, "1 to 540"),
            ({**base, "urls": [{"operator": "LIKE", "value": "/x"}]}, "CONTAINS"),
            ({**base, "urls": [{"value": "/shoes (new)"}]}, "parentheses"),
            ({**base, "name": ""}, "name"),
        ):
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, words):
                _list_call(_lists()[0], items=[item])


class CombinedAudienceTests(unittest.TestCase):
    def test_combined_audience_from_existing_lists_named(self):
        ads, _ = _lists()
        out = _list_call(ads, items=[{"kind": "COMBINED_AUDIENCE", "action": "ADD", "name": "Buyers not returners",
                                      "any_of": ["1", "2"], "none_of": ["3"]}])
        create = ads.requests[0]["mutate_operations"][0]["user_list_operation"]["create"]
        rn = f"customers/{CID}/userLists/"
        self.assertEqual(create["logical_user_list"], {"rules": [
            {"operator": "ANY", "rule_operands": [{"user_list": rn + "1"}, {"user_list": rn + "2"}]},
            {"operator": "NONE", "rule_operands": [{"user_list": rn + "3"}]}]})
        lines = {line["field_readable"]: line["value_readable"] for line in out["change_items"]}
        self.assertEqual(lines["lists"], 'Any of: "Past buyers", "Newsletter"; none of: "Returns"')

    def test_a_new_combination_names_the_lists_before_and_after(self):
        rn = f"customers/{CID}/userLists/"
        ads, _ = _lists(**{LIST: {"name": "Buyers", "logical_user_list.rules": [
            {"operator": "ANY", "rule_operands": [{"user_list": rn + "1"}]}]}})
        out = _list_call(ads, items=[{"kind": "COMBINED_AUDIENCE", "action": "UPDATE", "user_list_id": "77",
                                      "all_of": ["2"], "none_of": ["3"]}])
        line, = out["change_items"]
        self.assertEqual((line["primary_key_readable"], line["original_value_readable"], line["value_readable"]),
                         ("Buyers", 'Any of: "Past buyers"', 'All of: "Newsletter"; none of: "Returns"'))

    def test_only_excluded_lists_are_refused(self):
        with self.assertRaisesRegex(ValueError, "all_of or any_of"):
            _list_call(_lists()[0], items=[{"kind": "COMBINED_AUDIENCE", "action": "ADD", "name": "X", "none_of": ["3"]}])


class LookalikeTests(unittest.TestCase):
    def test_lookalike_after_launch(self):
        from google_ads_mcp.launch.assets import Launch

        entry = {"name": "Buyers lookalike", "seed_user_list_ids": ["1", "2"], "expansion_level": "BALANCED",
                 "country_codes": ["us", "CA"]}
        ads, _ = _lists()
        out = _list_call(ads, items=[{"kind": "LOOKALIKE", "action": "ADD", **entry}])
        create = ads.requests[0]["mutate_operations"][0]["user_list_operation"]["create"]
        from google_ads_mcp.tools._engine import _nested

        self.assertEqual(create, _nested(Launch(CID).lookalike(entry, "x").fields))  # one definition with the launch
        lines = {line["field_readable"]: line["value_readable"] for line in out["change_items"]}
        self.assertEqual(lines["seed lists"], '"Past buyers", "Newsletter"')
        self.assertEqual(out["change_items"][0]["entity_readable"], "Lookalike audience")


class CustomerListTests(unittest.TestCase):
    def test_customer_list_create_empty(self):
        ads, _ = _lists()
        out = _list_call(ads, items=[{"kind": "CUSTOMER_LIST", "action": "ADD", "name": "VIP customers",
                                      "description": "From the store", "membership_days": 540}])
        create = ads.requests[0]["mutate_operations"][0]["user_list_operation"]["create"]
        self.assertEqual(create, {"name": "VIP customers", "description": "From the store", "membership_life_span": 540,
                                  "crm_based_user_list": {"upload_key_type": "CONTACT_INFO", "data_source_type": "FIRST_PARTY"}})
        self.assertEqual(out["change_items"][0]["entity_readable"], "Customer list")

    def test_customer_list_matched_on_crm_ids(self):
        ads, _ = _lists()
        _list_call(ads, items=[{"kind": "CUSTOMER_LIST", "action": "ADD", "name": "VIP", "key_type": "CRM_ID"}])
        create = ads.requests[0]["mutate_operations"][0]["user_list_operation"]["create"]
        self.assertEqual(create["crm_based_user_list"]["upload_key_type"], "CRM_ID")

    def test_customer_list_remove(self):
        ads, _ = _lists(**{LIST: {"name": "VIP customers"}})
        out = _list_call(ads, items=[{"kind": "CUSTOMER_LIST", "action": "REMOVE", "user_list_id": "77"}])
        self.assertEqual(out["change_items"][0]["primary_key_readable"], "VIP customers")

    def test_members_go_on_customer_lists_only_in_a_call_of_their_own(self):
        with self.assertRaisesRegex(ValueError, "CUSTOMER_LIST only"):
            _list_call(_lists()[0], items=[{"kind": "REMARKETING_LIST", "action": "ADD_MEMBERS", "user_list_id": "77"}])
        with self.assertRaisesRegex(ValueError, "call of their own"):
            _list_call(_lists()[0], items=[{"kind": "CUSTOMER_LIST", "action": "ADD_MEMBERS", "user_list_id": "77"},
                                           {"kind": "CUSTOMER_LIST", "action": "ADD", "name": "VIP"}])


class ListAds(FakeAds):
    """FakeAds that applies user list creates and removes as Google does: a new list is readable under its new id, a
    removed one is gone."""

    def mutate(self, request):
        if request.get("validate_only"):
            return super().mutate(request)
        self.requests.append(request)
        responses = []
        for op in request["mutate_operations"]:
            body = op["user_list_operation"]
            if "remove" in body:
                rn = body["remove"]
                self.state.pop(rn, None)
            else:
                rn = f"customers/{CID}/userLists/500"
                values = {}

                def flat(node, prefix=""):
                    for key, value in node.items():
                        if isinstance(value, dict):
                            flat(value, f"{prefix}{key}.")
                        else:
                            values[f"{prefix}{key}"] = value

                flat(body["create"])
                self.state[rn] = ("user_list", values)
            responses.append(SimpleNamespace(resource_name=rn))
        return SimpleNamespace(mutate_operation_responses=responses, partial_failure_error=None)


class ListApplyTests(unittest.TestCase):
    def _apply(self, ads, item):
        proposal = _list_call(ads, items=[item])
        return _list_call(ads, items=[item], validate_only=False, checksum=proposal["checksum"])

    def test_a_new_customer_list_is_read_back(self):
        done = self._apply(ListAds({}), {"kind": "CUSTOMER_LIST", "action": "ADD", "name": "VIP", "membership_days": 30})
        self.assertEqual((done["status"], done["results"][0]["outcome"]), ("APPLIED", "applied"))

    def test_a_removed_list_is_gone_and_one_still_there_is_not_applied(self):
        item = {"kind": "CUSTOMER_LIST", "action": "REMOVE", "user_list_id": "77"}
        done = self._apply(ListAds({LIST: ("user_list", {"name": "VIP"})}), item)
        self.assertEqual((done["status"], done["results"][0]["outcome"]), ("APPLIED", "applied"))
        kept = FakeAds({LIST: ("user_list", {"name": "VIP"})})  # Google answered, but the list is still there
        done = self._apply(kept, item)
        self.assertEqual((done["results"][0]["outcome"], done["results"][0]["reason"]), ("not_applied", "Still there in Google Ads."))


class ListKindTests(unittest.TestCase):
    def test_an_update_whose_kind_is_not_the_lists_is_refused(self):
        ads, _ = _lists(**{LIST: {"name": "Shoe page visitors", "type_": "RULE_BASED"}})
        with self.assertRaisesRegex(ValueError, '"Shoe page visitors" is a website visitor list, not a customer list; give '
                                                "kind REMARKETING_LIST"):
            _list_call(ads, items=[{"kind": "CUSTOMER_LIST", "action": "UPDATE", "user_list_id": "77", "membership_days": 30}])
        ads, _ = _lists(**{LIST: {"name": "Google's own", "type_": "SIMILAR"}})
        with self.assertRaisesRegex(ValueError, "made another way"):
            _list_call(ads, items=[{"kind": "CUSTOMER_LIST", "action": "UPDATE", "user_list_id": "77", "name": "X"}])
        with self.assertRaisesRegex(ValueError, "list 78 was not found"):
            _list_call(_lists()[0], items=[{"kind": "CUSTOMER_LIST", "action": "UPDATE", "user_list_id": "78", "name": "X"}])

    def test_a_new_lookalike_refuses_keys_it_does_not_take(self):
        entry = {"kind": "LOOKALIKE", "action": "ADD", "name": "Buyers lookalike", "seed_user_list_ids": ["1"],
                 "expansion_level": "BALANCED", "country_codes": ["US"]}
        with self.assertRaisesRegex(ValueError, "not membership_days"):
            _list_call(_lists()[0], items=[{**entry, "membership_days": 30}])
        with self.assertRaisesRegex(ValueError, "not urls"):
            _list_call(_lists()[0], items=[{**entry, "urls": [{"value": "/a"}]}])
        ads, _ = _lists()
        _list_call(ads, items=[{**entry, "description": "From buyers"}])
        self.assertEqual(ads.requests[0]["mutate_operations"][0]["user_list_operation"]["create"]["description"], "From buyers")


class KindMixingTests(unittest.TestCase):
    def test_custom_segments_go_in_a_call_of_their_own(self):
        with self.assertRaisesRegex(ValueError, "call of their own"):
            _call(FakeServices(), items=[ITEM, {"kind": "CUSTOMER_LIST", "action": "ADD", "name": "VIP"}])


class RegisteredTests(unittest.TestCase):
    def test_the_server_lists_it(self):
        from google_ads_mcp.server import TOOL_MODULES

        self.assertIn("manage_audiences", [m.TOOL.name for m in TOOL_MODULES])


if __name__ == "__main__":
    unittest.main()


class RuleReadBackTests(unittest.TestCase):
    """Live 2026-12-14: a website list Google created read back as not applied, because the ask named OR_OF_ANDS
    (Google's default) and Google stores the default as unset."""

    def test_a_rule_as_google_stores_it_reads_as_asked(self):
        from google.ads.googleads.v26.resources.types.user_list import UserList

        from google_ads_mcp.tools import _engine

        asked = manage_audiences._url_rule([{"value": "gotrellis.com/pricing"}], 30, "item 1")
        # As Google stores it: the default rule type unset.
        as_stored = {**asked, "rule": {k: v for k, v in asked["rule"].items() if k != "rule_type"}}
        stored = UserList(rule_based_user_list={"flexible_rule_user_list": {"inclusive_operands": [as_stored]}})
        read = _engine._get(stored, "rule_based_user_list.flexible_rule_user_list.inclusive_operands")
        self.assertTrue(_engine._same_field(manage_audiences.RULES + "inclusive_operands", [asked], read))


class UnorderedReadBackTests(unittest.TestCase):
    """Live 2026-12-14: a list of people who converted read back as not applied, its actions in Google's order."""

    def test_conversion_actions_in_another_order_read_as_asked(self):
        from google_ads_mcp.tools import _engine

        a, b = {"conversion_action": f"customers/{CID}/conversionActions/1"}, {"conversion_action": f"customers/{CID}/conversionActions/2"}
        self.assertTrue(_engine._same_field("basic_user_list.actions", [a, b], [b, a]))
        self.assertFalse(_engine._same_field("basic_user_list.actions", [a, b], [a]))
