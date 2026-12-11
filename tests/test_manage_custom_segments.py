"""manage_custom_segments: a new custom segment (not part of the launch request), or the one of that name.

Run with: ``uv run python -m unittest tests.test_manage_custom_segments``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from google_ads_mcp.tools import manage_custom_segments
from tests.test_engine import CID

ITEM = {"action": "ADD", "name": "Trail runners", "members": [
    {"kind": "KEYWORD", "value": "trail running shoes"}, {"kind": "URL", "value": "https://runner.example/blog"},
    {"kind": "APP", "value": "com.strava"}, {"kind": "PLACE_CATEGORY", "value": "1020"}]}


class FakeServices:
    def __init__(self, existing=()):
        self.existing, self.requests, self.queries = list(existing), [], []

    def get_service(self, name):
        return self

    def search(self, customer_id, query):
        self.queries.append(query)
        return [SimpleNamespace(custom_audience=SimpleNamespace(id=i, name=n)) for i, n in self.existing]

    def mutate_custom_audiences(self, request):
        self.requests.append(request)
        results = [SimpleNamespace(resource_name=f"customers/{CID}/customAudiences/{500 + i}")
                   for i, _ in enumerate(request["operations"])]
        return SimpleNamespace(results=results)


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
        create = request["operations"][0]["create"]
        self.assertEqual((create["name"], create["type_"]), ("Trail runners", "AUTO"))
        self.assertEqual(create["members"], [
            {"member_type": "KEYWORD", "keyword": "trail running shoes"},
            {"member_type": "URL", "url": "https://runner.example/blog"},
            {"member_type": "APP", "app": "com.strava"},
            {"member_type": "PLACE_CATEGORY", "place_category": 1020}])

    def test_existing_name_returns_its_id_and_sends_nothing(self):
        fake = FakeServices(existing=[(321, "Trail runners")])
        out = _call(fake, items=[ITEM], validate_only=False, checksum="whatever")
        self.assertEqual(fake.requests, [])
        self.assertEqual(out["results"], [{"name": "Trail runners", "id": "321", "reused": True}])
        self.assertIn("name IN ('Trail runners')", fake.queries[0])

    def test_the_name_match_is_case_sensitive(self):
        fake = FakeServices(existing=[(321, "trail runners")])
        out = _call(fake, items=[ITEM])
        self.assertEqual(out["status"], "PROPOSED")


class ApplyTests(unittest.TestCase):
    def test_apply_needs_the_checksum_and_returns_the_new_id(self):
        fake = FakeServices()
        checksum = _call(fake, items=[ITEM])["checksum"]
        with self.assertRaisesRegex(ValueError, "checksum"):
            _call(fake, items=[ITEM], validate_only=False)
        self.assertEqual(_call(fake, items=[ITEM], validate_only=False, checksum="0" * 16)["status"], "STALE")
        out = _call(fake, items=[ITEM], validate_only=False, checksum=checksum)
        self.assertEqual(out["status"], "APPLIED")
        self.assertEqual(out["results"], [{"name": "Trail runners", "id": "500", "reused": False}])
        self.assertFalse(fake.requests[-1]["validate_only"])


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
