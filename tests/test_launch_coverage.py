"""No Google option missed: every field Google lets you set on what a Search launch creates is asked in the steps file,
or excluded with a reason. A new Google version that adds a field fails here until it is placed.

Run with: ``uv run python -m unittest tests.test_launch_coverage``
"""

from __future__ import annotations

import unittest

from google_ads_mcp.launch import coverage, steps

KINDS = ("search_campaign", "search_ad_group")


class SettablePathsTests(unittest.TestCase):
    def test_output_only_fields_are_left_out(self):
        from google.ads.googleads.v26.resources.types.campaign import Campaign

        paths = coverage.settable_paths(Campaign)
        self.assertIn("name", paths)
        self.assertIn("network_settings.target_search_network", paths)
        self.assertNotIn("id", paths)
        self.assertNotIn("serving_status", paths)


class SearchCoverageTests(unittest.TestCase):
    def test_every_settable_search_field_is_asked_or_excluded(self):
        missing = coverage.uncovered("search", KINDS)
        self.assertEqual(missing, {}, "fields neither asked nor excluded: " + "; ".join(
            f"{resource}: {', '.join(sorted(paths))}" for resource, paths in missing.items()))

    def test_every_exclusion_has_a_reason(self):
        for resource, paths in coverage.exclusions("search").items():
            for path, reason in paths.items():
                self.assertTrue(str(reason or "").strip(), f"{resource}.{path} has no reason")

    def test_no_exclusion_is_also_asked(self):
        asked = coverage.asked_paths(KINDS)
        for resource, paths in coverage.exclusions("search").items():
            for path in paths:
                self.assertNotIn(f"{coverage.prefix(resource)}.{path}", asked, f"{resource}.{path} is asked and excluded")


if __name__ == "__main__":
    unittest.main()
