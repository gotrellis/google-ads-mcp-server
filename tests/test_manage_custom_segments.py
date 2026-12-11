"""manage_custom_segments: a new custom segment (not part of the launch request), or the one of that name.

Run with: ``uv run python -m unittest tests.test_manage_custom_segments``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from google_ads_mcp.tools import manage_custom_segments, manage_labels
from tests.test_engine import CID, FakeAds, _client, _google_refusal, _row

ITEM = {"action": "ADD", "name": "Trail runners", "members": [
    {"kind": "KEYWORD", "value": "trail running shoes"}, {"kind": "URL", "value": "https://runner.example/blog"},
    {"kind": "APP", "value": "com.strava"}, {"kind": "PLACE_CATEGORY", "value": "1020"}]}


class FakeServices:
    """GoogleAdsService.search (the name read, and the read-back of what was made) and CustomAudienceService."""

    def __init__(self, existing=(), raise_on_commit=None, raise_on_validate=None):
        self.existing = {f"customers/{CID}/customAudiences/{i}": n for i, n in existing}
        self.requests, self.queries = [], []
        self.raise_on_commit, self.raise_on_validate = raise_on_commit, raise_on_validate

    def get_service(self, name):
        return self

    def search(self, customer_id, query):
        self.queries.append(query)
        if "custom_audience.name IN" in query:  # the read of existing names, honouring the ENABLED filter
            return [SimpleNamespace(custom_audience=SimpleNamespace(id=rn.rsplit("/", 1)[-1], name=n))
                    for rn, n in self.existing.items() if "status = 'ENABLED'" in query]
        return [_row("custom_audience", rn, {"name": n, "type_": "AUTO"}) for rn, n in self.existing.items() if rn in query]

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
            rn = f"customers/{CID}/customAudiences/{500 + i}"
            self.existing[rn] = op["create"]["name"]
            results.append(SimpleNamespace(resource_name=rn))
        return SimpleNamespace(results=results, partial_failure_error=None)


def _call(fake, **args):
    return json.loads(manage_custom_segments.call(fake, {"customer_id": CID, **args})[0].text)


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
            ({**ITEM, "action": "REMOVE"}, "ADD"),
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


class RegisteredTests(unittest.TestCase):
    def test_the_server_lists_it(self):
        from google_ads_mcp.server import TOOL_MODULES

        self.assertIn("manage_custom_segments", [m.TOOL.name for m in TOOL_MODULES])


if __name__ == "__main__":
    unittest.main()
