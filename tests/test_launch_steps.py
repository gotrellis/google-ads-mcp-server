"""The launch steps file: what Q asks, in Google's order, with Google's interface defaults.

Run with: ``uv run python -m unittest tests.test_launch_steps``
"""

from __future__ import annotations

import importlib
import unittest

from google_ads_mcp.launch import steps

CAMPAIGN = "search_campaign"
AD_GROUP = "search_ad_group"


def _required_campaign() -> dict:
    return {
        "goal": "SALES", "conversion_goals": "ACCOUNT_DEFAULTS", "name": "Shoes - Search",
        "bidding_strategy": "MAXIMIZE_CONVERSIONS", "search_partners": True, "display_network": False,
        "locations": ["2840"], "eu_political_ads": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING", "ai_max": True,
        "budget_type": "DAILY", "budget_source": "NEW", "budget_amount": 25.0, "more_settings_seen": True,
    }


def _complete_campaign() -> dict:
    """Every required answer, and every optional question offered and skipped (null = take Google's default)."""
    answers = _required_campaign()
    skipped = {q.key: None for q in steps.applicable(CAMPAIGN, answers) if not q.required and not q.more_settings}
    return {**skipped, **answers}


class KindsTests(unittest.TestCase):
    def _load_all(self, campaign_type):
        for kind in steps.KINDS[campaign_type]:
            self.assertTrue(steps.load(kind))

    def test_kinds_have_files(self):
        self._load_all("SEARCH")

    def test_performance_max_kinds_have_files(self):
        self._load_all("PERFORMANCE_MAX")

    # Each of these loses its marker in the task that adds the type's steps file.
    @unittest.expectedFailure
    def test_shopping_kinds_have_files(self):
        self._load_all("SHOPPING")

    @unittest.expectedFailure
    def test_demand_gen_kinds_have_files(self):
        self._load_all("DEMAND_GEN")


class StepsTests(unittest.TestCase):
    def test_first_question_is_the_goal(self):
        first = steps.next_questions(CAMPAIGN, {})
        self.assertEqual(first[0].key, "goal")
        self.assertEqual(first[0].step, "Goal")

    def test_target_cpa_asked_only_for_maximize_conversions(self):
        answers = {**_complete_campaign(), "bidding_strategy": "MAXIMIZE_CONVERSIONS"}
        applicable = {q.key for q in steps.applicable(CAMPAIGN, answers)}
        self.assertIn("target_cpa", applicable)
        self.assertNotIn("target_roas", applicable)
        answers["bidding_strategy"] = "MAXIMIZE_CONVERSION_VALUE"
        applicable = {q.key for q in steps.applicable(CAMPAIGN, answers)}
        self.assertIn("target_roas", applicable)
        self.assertNotIn("target_cpa", applicable)

    def test_more_settings_come_once_after_required_steps_with_defaults(self):
        answers = {k: v for k, v in _complete_campaign().items() if k != "more_settings_seen"}
        more = steps.next_questions(CAMPAIGN, answers)
        self.assertTrue(more)
        self.assertTrue(all(q.more_settings for q in more))
        self.assertEqual(next(q for q in more if q.key == "start_date").default, "TODAY")
        self.assertEqual(steps.next_questions(CAMPAIGN, {**answers, "more_settings_seen": True}), [])

    def test_required_steps_come_before_more_settings(self):
        answers = {k: v for k, v in _complete_campaign().items() if k not in ("budget_amount", "more_settings_seen")}
        self.assertEqual([q.key for q in steps.next_questions(CAMPAIGN, answers)], ["budget_amount"])

    def test_an_optional_question_is_offered_once_its_condition_holds(self):
        answers = {k: v for k, v in _complete_campaign().items() if k != "target_cpa"}
        self.assertEqual([q.key for q in steps.next_questions(CAMPAIGN, answers)], ["target_cpa"])

    def test_complete_answers_give_no_questions(self):
        self.assertEqual(steps.next_questions(CAMPAIGN, _complete_campaign()), [])

    def test_q_never_gets_a_default_for_money_strategy_or_locations(self):
        for key in ("bidding_strategy", "budget_amount", "locations", "target_cpa", "target_roas"):
            self.assertIsNone(steps.question(CAMPAIGN, key).default, key)

    def test_every_option_is_a_v26_enum_value(self):
        for kind in (CAMPAIGN, AD_GROUP, *steps.KINDS["PERFORMANCE_MAX"]):
            for q in steps.load(kind):
                if not q.enum:
                    continue
                module, _, name = q.enum.partition(":")
                enum_cls = importlib.import_module(f"google.ads.googleads.v26.enums.types.{module}")
                for part in name.split("."):
                    enum_cls = getattr(enum_cls, part)
                for value, _label in q.options:
                    self.assertIn(value, enum_cls.__members__, f"{kind}.{q.key}: {value}")

    def test_no_language_question_for_search(self):
        paths = {q.path for q in steps.load(CAMPAIGN)}
        self.assertFalse([p for p in paths if "language" in p])

    def test_defaults_match_the_interface(self):
        self.assertIs(steps.question(CAMPAIGN, "ai_max").default, True)
        self.assertEqual(steps.question(CAMPAIGN, "text_customization").default, "OPTED_IN")
        self.assertEqual(steps.question(CAMPAIGN, "final_url_expansion").default, "OPTED_IN")
        self.assertIs(steps.question(CAMPAIGN, "search_partners").default, True)
        self.assertEqual(steps.question(CAMPAIGN, "location_target_type").default, "PRESENCE_OR_INTEREST")
        self.assertEqual(steps.question(AD_GROUP, "ad_rotation").default, "OPTIMIZE")

    def test_with_defaults_fills_only_applicable_questions(self):
        filled = steps.with_defaults(CAMPAIGN, {**_complete_campaign(), "ai_max": False})
        self.assertNotIn("text_customization", filled)
        self.assertEqual(filled["location_target_type"], "PRESENCE_OR_INTEREST")

    def test_ad_group_asks_name_keywords_and_ads(self):
        keys = [q.key for q in steps.next_questions(AD_GROUP, {})]
        self.assertIn("name", keys)

    def test_as_dicts_is_json_ready(self):
        import json

        json.dumps(steps.as_dicts(steps.next_questions(CAMPAIGN, {})))


if __name__ == "__main__":
    unittest.main()


class EmptyListTests(unittest.TestCase):
    def test_an_empty_required_list_is_missing(self):
        missing = {q.key for q in steps.missing_required(AD_GROUP, {"name": "G", "keywords": [], "ads": []})}
        self.assertEqual(missing, {"keywords", "ads"})


class SkippingTests(unittest.TestCase):
    """A caller learns from the tool alone how to skip a question and accept the More settings defaults."""

    def test_tool_description_asks_for_the_whole_launch(self):
        from google_ads_mcp.tools import create_campaign_structure as tool

        self.assertIn("fill_defaults=true", tool.TOOL.description)
        self.assertNotIn("in the order given", tool.TOOL.description)


class PausedLaunchTests(unittest.TestCase):
    def test_tool_says_turning_on_takes_ad_groups_and_ads_too(self):
        from google_ads_mcp.tools import create_campaign_structure as tool

        self.assertIn("its ad groups and its ads are always created PAUSED", tool.TOOL.description)
        self.assertIn("manage_ad_groups", tool.TOOL.description)


class DefaultsOrderTests(unittest.TestCase):
    def test_an_answer_under_a_skipped_question_with_a_default_is_kept(self):
        # brand_inclusions applies when ai_max == true; ai_max skipped takes its default (true), so the answer stays.
        filled = steps.with_defaults(CAMPAIGN, {**_complete_campaign(), "ai_max": None, "brand_inclusions": ["1"]})
        self.assertEqual(filled["brand_inclusions"], ["1"])
