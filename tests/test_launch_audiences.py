"""New audiences inside a launch: a lookalike list made in the same request, before what names it.

Run with: ``uv run python -m unittest tests.test_launch_audiences``
"""

from __future__ import annotations

import unittest

from tests import test_launch_demand_gen as dg
from tests import test_launch_performance_max as pmax

LOOKALIKE = {"name": "Buyers lookalike", "seed_user_list_ids": ["11", "12"], "expansion_level": "BALANCED",
             "country_codes": ["US", "CA"]}


class DemandGenLookalikeTests(unittest.TestCase):
    def _items(self, **overrides):
        return dg._build(dg._tree(None, dg._group(audiences=[{"lookalike": {**LOOKALIKE, **overrides}}])))

    def test_user_list_is_created_before_the_criterion_that_names_it(self):
        items = self._items()
        user_list = dg._by(items, "user_list")[0]
        criterion = next(i for i in dg._by(items, "ad_group_criterion") if "user_list.user_list" in i.fields)
        self.assertEqual(user_list.operation, "CREATE")
        self.assertTrue(user_list.temp_id)
        self.assertEqual(user_list.fields, {
            "name": "Buyers lookalike", "lookalike_user_list.seed_user_list_ids": [11, 12],
            "lookalike_user_list.expansion_level": "BALANCED", "lookalike_user_list.country_codes": ["US", "CA"]})
        self.assertEqual(criterion.fields["user_list.user_list"], user_list.key)
        self.assertLess(items.index(user_list), items.index(criterion))

    def test_existing_segments_still_work(self):
        items = dg._build(dg._tree(None, dg._group(audiences=[{"user_list": "77"}])))
        self.assertEqual(dg._by(items, "user_list"), [])

    def test_needs_a_name_seeds_country_and_level(self):
        for bad, words in (({"name": ""}, "name"), ({"seed_user_list_ids": []}, "seed"),
                           ({"seed_user_list_ids": ["x"]}, "digits"), ({"country_codes": []}, "country"),
                           ({"country_codes": ["USA"]}, "country"), ({"expansion_level": "HUGE"}, "NARROW")):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, words):
                self._items(**bad)

    def test_one_segment_per_entry(self):
        with self.assertRaisesRegex(ValueError, "lookalike"):
            dg._build(dg._tree(None, dg._group(audiences=[{"lookalike": LOOKALIKE, "user_list": "1"}])))


class PerformanceMaxLookalikeTests(unittest.TestCase):
    def test_a_lookalike_signal_is_refused_in_plain_words(self):
        with self.assertRaisesRegex(ValueError, "Demand Gen"):
            pmax._build(pmax._tree(group=pmax._group(audience_signals=[{"lookalike": LOOKALIKE}])))


if __name__ == "__main__":
    unittest.main()
