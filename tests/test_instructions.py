"""The server's own instructions: the Google Ads facts that span several tools, sent once when a client connects.

Run with: ``uv run python -m unittest tests.test_instructions``
"""

from __future__ import annotations

import unittest

from google_ads_mcp import server
from google_ads_mcp.instructions import INSTRUCTIONS

TOOLS = ("search", "check_fields", "list_accessible_customers", "keyword_ideas", "keyword_volumes", "find_locations",
         "create_campaign_structure")
FACTS = ("_micros", "1,000,000", "ACOS", "manager account", "search_term_view", "search_impression_share",
         "quality_score", "all_conversions", "close variants", "Manual CPC", "primary_status", "NOT_ELIGIBLE", "currency")


class InstructionsTests(unittest.TestCase):
    def test_server_sends_instructions(self):
        self.assertEqual(server._build_server().instructions, INSTRUCTIONS)

    def test_instructions_name_the_tools(self):
        for tool in TOOLS:
            self.assertIn(tool, INSTRUCTIONS, tool)

    def test_instructions_keep_each_fact(self):
        for fact in FACTS:
            self.assertIn(fact, INSTRUCTIONS, fact)

    def test_instructions_fit(self):
        self.assertLess(len(INSTRUCTIONS), 3000)


if __name__ == "__main__":
    unittest.main()
