"""Google Ads facts about one tool live in that tool's description (moved from Qore's prompt files).

Run with: ``uv run python -m unittest tests.test_tool_descriptions``
"""

from __future__ import annotations

import importlib
import unittest

from google_ads_mcp.tools import _area

MOVED = [
    ("search", "finite range"),
    ("search", "three hours behind"),
    ("search", "37 months"),
    ("search", "segments.keyword"),
    ("search", "check_fields"),
    ("search", "metrics.search_impression_share"),
    ("search", "metrics.search_rank_lost_impression_share"),
    ("search", "metrics.search_top_impression_share"),
    ("search", "metrics.search_absolute_top_impression_share"),
    ("search", "metrics.search_budget_lost_impression_share"),
    ("check_fields", "names the incompatible field"),
    ("keyword_ideas", "Settle the country and language first"),
    ("keyword_ideas", "settings line"),
    ("keyword_ideas", "search partners only when asked"),
    ("keyword_ideas", "up to 20 seeds in one call"),
    ("keyword_ideas", "brand terms apart"),
    ("keyword_ideas", "another company's brand"),
    ("keyword_volumes", "Settle the country and language first"),
    ("keyword_volumes", "settings line"),
    ("keyword_volumes", "search partners only when asked"),
    ("keyword_volumes", "whole list in one call"),
    ("manage_ads", "keeps its history"),
    ("manage_targeting", "EU political ads declaration"),
    ("manage_campaigns", "EU political ads declaration"),
    ("manage_budgets", "campaign_budget_id"),
    ("manage_budgets", "between daily and total"),
    ("manage_campaigns", "start date"),
    ("manage_campaigns", "portfolio"),
    ("manage_campaigns", "manage_bid_strategies"),
    ("manage_bid_strategies", "ask whether they mean all of them"),
    ("manage_bid_strategies", "14 days"),
    ("search", "date window to any metrics query"),
    ("keyword_ideas", "rounded average"),
    ("keyword_ideas", "not a price"),
    ("keyword_ideas", "not ranking difficulty"),
    ("keyword_volumes", "rounded average"),
    ("find_locations", "type and country fit"),
    ("manage_budgets", "ask whether they mean all of them"),
    ("manage_budgets", "CREATE with shared false"),
    ("manage_shared_negative_lists", "CREATE type BRAND with brands"),
    ("manage_shared_negative_lists", "ADD_BRANDS / REMOVE_BRANDS"),
]


class StaleWordsTests(unittest.TestCase):
    def test_brand_lists_are_not_said_to_be_impossible(self):
        from google_ads_mcp.tools import manage_shared_negative_lists

        self.assertNotIn("can't be created", manage_shared_negative_lists.TOOL.description)


class MovedFactsTests(unittest.TestCase):
    def test_each_moved_fact_is_in_its_tool(self):
        for module, phrase in MOVED:
            description = importlib.import_module(f"google_ads_mcp.tools.{module}").TOOL.description
            self.assertIn(phrase, description, f"{module}: {phrase}")

    def test_shared_notes_carry_the_answer_rules(self):
        for phrase in ("until its item says applied", "results[i].id", "preview again before retrying", "STALE"):
            self.assertIn(phrase, _area.PREVIEW_NOTE, phrase)
        self.assertIn("ask the person first", _area.COMMON_PROPERTIES["allow_large_change"]["description"])


if __name__ == "__main__":
    unittest.main()
