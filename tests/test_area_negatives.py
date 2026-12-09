"""manage_negative_keywords (Google PR #153 inputs) and manage_shared_negative_lists on the shared engine.

Run with: ``uv run python -m unittest tests.test_area_negatives``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from google_ads_mcp.tools import manage_negative_keywords, manage_shared_negative_lists
from google_ads_mcp.tools.manage_negative_keywords import blocks
from tests.test_engine import CID, FakeAds, _client

CAMP = f"customers/{CID}/campaigns/11"
AG = f"customers/{CID}/adGroups/7"
SET = f"customers/{CID}/sharedSets/44"


class ScopeFake(FakeAds):
    """Answers the scope queries a negative-keyword preview makes, from ``rows`` keyed by a query fragment."""

    def __init__(self, state, rows):
        super().__init__(state)
        self.rows = rows

    def search(self, customer_id, query):
        for fragment, rows in self.rows.items():
            if fragment in query:
                return rows
        return super().search(customer_id, query)


def _ns(**kw):
    return SimpleNamespace(**kw)


def _kw(text, match="PHRASE", campaign="Custom Runners", ad_group="Runners"):
    """A positive keyword row from the scope query."""
    keyword = _ns(text=text, match_type=_ns(name=match))
    return _ns(ad_group_criterion=_ns(keyword=keyword), campaign=_ns(name=campaign), ad_group=_ns(name=ad_group))


def _negative(resource, text, match, resource_name=f"customers/{CID}/campaignCriteria/11~901"):
    return _ns(**{resource: _ns(resource_name=resource_name, keyword=_ns(text=text, match_type=_ns(name=match)))})


def _call(tool, ads, **args):
    out = tool.call(_client(ads), {"customer_id": CID, "_account_currency": "USD", **args})
    return json.loads(out[0].text)


class BlocksTests(unittest.TestCase):
    def test_exact_blocks_only_the_same_text(self):
        self.assertTrue(blocks("ikea rugs", "EXACT", "ikea rugs"))
        self.assertFalse(blocks("ikea rugs", "EXACT", "ikea rugs 8x10"))

    def test_phrase_blocks_the_words_in_order(self):
        self.assertTrue(blocks("ikea rugs", "PHRASE", "cheap ikea rugs"))
        self.assertFalse(blocks("ikea rugs", "PHRASE", "rugs like ikea"))

    def test_broad_blocks_all_the_words_in_any_order(self):
        self.assertTrue(blocks("ikea rugs", "BROAD", "rugs like ikea"))
        self.assertFalse(blocks("ikea rugs", "BROAD", "wool rugs"))


class NegativeKeywordTests(unittest.TestCase):
    def test_campaign_negatives_skip_existing_and_name_blocked_keywords(self):
        ads = ScopeFake({CAMP: ("campaign", {"name": "Custom Runners"})}, {
            "ad_group_criterion.negative = FALSE": [_kw("ikea rugs 8x10"), _kw("wool runners")],
            "campaign_criterion.negative = TRUE": [_negative("campaign_criterion", "cheap", "BROAD")],
        })
        out = _call(manage_negative_keywords, ads, operation="CREATE", level="CAMPAIGN", target_id="11",
                    keywords=[{"text": "ikea", "match_type": "BROAD"}, {"text": "cheap", "match_type": "BROAD"}])
        creates = [op["campaign_criterion_operation"]["create"] for op in ads.requests[0]["mutate_operations"]]
        self.assertEqual(creates, [{"campaign": CAMP, "negative": True, "keyword": {"text": "ikea", "match_type": "BROAD"}}])
        warnings = " ".join(out["change_items"][0]["warnings"])
        self.assertIn("one-word broad", warnings)
        self.assertIn("ikea rugs 8x10", warnings)
        self.assertEqual(out["skipped"][0]["text"], "cheap")
        self.assertEqual(out["skipped"][0]["criterion_id"], "901")  # which negative it is, to remove or keep

    def test_shared_list_names_the_campaigns_it_reaches(self):
        ads = ScopeFake({SET: ("shared_set", {"name": "Competitors", "type": "NEGATIVE_KEYWORDS"})}, {
            "FROM campaign_shared_set": [_ns(campaign=_ns(name="Brand", resource_name=CAMP))],
            "ad_group_criterion.negative = FALSE": [],
            "FROM shared_criterion": [],
        })
        out = _call(manage_negative_keywords, ads, operation="CREATE", level="SHARED_SET", target_id="44",
                    keywords=[{"text": "ruggable", "match_type": "PHRASE"}])
        op = ads.requests[0]["mutate_operations"][0]["shared_criterion_operation"]["create"]
        self.assertEqual(op, {"shared_set": SET, "keyword": {"text": "ruggable", "match_type": "PHRASE"}})
        self.assertIn("Brand", " ".join(out["change_items"][0]["warnings"]))

    def test_remove_refuses_a_positive_keyword(self):
        key = f"customers/{CID}/adGroupCriteria/7~555"
        ads = FakeAds({key: ("ad_group_criterion", {"negative": False, "type": "KEYWORD", "keyword.text": "wool rugs", "status": "ENABLED"})})
        with self.assertRaisesRegex(ValueError, "not a negative keyword"):
            _call(manage_negative_keywords, ads, operation="REMOVE", level="AD_GROUP", target_id="7", criterion_ids=["555"])

    def test_too_many_keywords_refused(self):
        with self.assertRaisesRegex(ValueError, "5,000"):
            _call(manage_negative_keywords, FakeAds({}), operation="CREATE", level="CAMPAIGN", target_id="11",
                  keywords=[{"text": f"k{i}", "match_type": "EXACT"} for i in range(5001)])


class SharedListTests(unittest.TestCase):
    def test_a_list_link_is_named_by_the_list_and_the_campaign(self):
        ads = FakeAds({SET: ("shared_set", {"name": "Competitors"}), f"customers/{CID}/campaigns/12": ("campaign", {"name": "Brand"})})
        out = _call(manage_shared_negative_lists, ads, operation="ATTACH", items=[{"shared_set_id": "44", "campaign_id": "12"}])
        self.assertEqual(out["change_items"][0]["primary_key_readable"], 'List "Competitors" on campaign "Brand"')

    def test_create_attach_detach(self):
        ads = FakeAds({f"customers/{CID}/campaignSharedSets/11~44": ("campaign_shared_set", {"status": "ENABLED"})})
        _call(manage_shared_negative_lists, ads, operation="CREATE", items=[{"name": "Competitors"}])
        self.assertEqual(ads.requests[-1]["mutate_operations"][0]["shared_set_operation"]["create"],
                         {"name": "Competitors", "type": "NEGATIVE_KEYWORDS"})
        _call(manage_shared_negative_lists, ads, operation="ATTACH", items=[{"shared_set_id": "44", "campaign_id": "12"}])
        self.assertEqual(ads.requests[-1]["mutate_operations"][0]["campaign_shared_set_operation"]["create"],
                         {"campaign": f"customers/{CID}/campaigns/12", "shared_set": SET})
        _call(manage_shared_negative_lists, ads, operation="DETACH", items=[{"shared_set_id": "44", "campaign_id": "11"}])
        self.assertEqual(ads.requests[-1]["mutate_operations"][0]["campaign_shared_set_operation"],
                         {"remove": f"customers/{CID}/campaignSharedSets/11~44"})


if __name__ == "__main__":
    unittest.main()

