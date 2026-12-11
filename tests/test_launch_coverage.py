"""No Google option missed: every field Google lets you set on what a launch creates is asked in the steps file,
or excluded with a reason. A new Google version that adds a field fails here until it is placed.

Run with: ``uv run python -m unittest tests.test_launch_coverage``
"""

from __future__ import annotations

import unittest

from google_ads_mcp.launch import coverage


class SettablePathsTests(unittest.TestCase):
    def test_output_only_fields_are_left_out(self):
        from google.ads.googleads.v26.resources.types.campaign import Campaign

        paths = coverage.settable_paths(Campaign)
        self.assertIn("name", paths)
        self.assertIn("network_settings.target_search_network", paths)
        self.assertNotIn("id", paths)
        self.assertNotIn("serving_status", paths)


class CoverageTests(unittest.TestCase):
    def _check(self, family, kinds):
        missing = coverage.uncovered(family, kinds)
        self.assertEqual(missing, {}, "fields neither asked nor excluded: " + "; ".join(
            f"{resource}: {', '.join(sorted(paths))}" for resource, paths in missing.items()))
        asked = coverage.asked_paths(kinds)
        for resource, paths in coverage.exclusions(family).items():
            for path, reason in paths.items():
                self.assertTrue(str(reason or "").strip(), f"{resource}.{path} has no reason")
                self.assertNotIn(f"{coverage.prefix(resource)}.{path}", asked, f"{resource}.{path} is asked and excluded")

    def test_search(self):
        self._check("search", ("search_campaign", "search_ad_group"))

    def test_performance_max(self):
        self._check("performance_max", ("pmax_campaign", "pmax_asset_group"))

    def test_shopping(self):
        self._check("shopping", ("shopping_campaign", "shopping_ad_group"))

    def test_demand_gen(self):
        self._check("demand_gen", ("demand_gen_campaign", "demand_gen_ad_group", "demand_gen_ad"))

if __name__ == "__main__":
    unittest.main()
