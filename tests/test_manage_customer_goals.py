"""manage_customer_goals: customer acquisition and retention on a campaign that exists, through CampaignGoalConfigService.

Run with: ``uv run python -m unittest tests.test_manage_customer_goals``
"""

from __future__ import annotations

import json
import re
import unittest
from types import SimpleNamespace

from google_ads_mcp.tools import manage_customer_goals
from tests.test_engine import CID, _row

CAMP = f"customers/{CID}/campaigns/11"
NCA_GOAL = f"customers/{CID}/goals/41"
RET_GOAL = f"customers/{CID}/goals/42"
NCA_CONFIG = f"customers/{CID}/campaignGoalConfigs/11~41"
RET_CONFIG = f"customers/{CID}/campaignGoalConfigs/11~42"
NCA = "campaign_new_customer_acquisition_settings.target_option"
RET = "campaign_retention_settings.target_option"


class FakeServices:
    """GoogleAdsService.search (goals, configs, the campaign's name) and CampaignGoalConfigService."""

    def __init__(self, goals=(("NEW_CUSTOMER_ACQUISITION", NCA_GOAL), ("CUSTOMER_RETENTION", RET_GOAL)), configs=None):
        self.goals = goals
        self.state = {CAMP: ("campaign", {"name": "Spring PMax"}), **(configs or {})}
        self.requests, self.queries = [], []

    def get_service(self, name):
        return self

    def search(self, customer_id, query):
        self.queries.append(query)
        if "FROM goal " in query or query.rstrip().endswith("FROM goal"):
            return [SimpleNamespace(goal=SimpleNamespace(resource_name=rn, goal_type=SimpleNamespace(name=kind)))
                    for kind, rn in self.goals]
        names = re.findall(r"'([^']+)'", query)
        return [_row(res, rn, values) for rn, (res, values) in self.state.items() if rn in names]

    def mutate_campaign_goal_configs(self, request):
        self.requests.append(request)
        if request.get("validate_only"):
            return SimpleNamespace(results=[], partial_failure_error=None)
        results = []
        for op in request["operations"]:
            if "create" in op:
                body = op["create"]
                rn = f"customers/{CID}/campaignGoalConfigs/11~{body['goal'].rsplit('/', 1)[-1]}"
                values = {"campaign": body["campaign"], "goal": body["goal"]}
                for setting in ("campaign_new_customer_acquisition_settings", "campaign_retention_settings"):
                    if setting in body:
                        values[f"{setting}.target_option"] = body[setting].get("target_option", "TARGET_ALL")
                self.state[rn] = ("campaign_goal_config", values)
            else:
                rn = op["update"]["resource_name"]
                for path in op["update_mask"]["paths"]:
                    setting, leaf = path.split(".")
                    self.state[rn][1][path] = op["update"][setting][leaf]
            results.append(SimpleNamespace(resource_name=rn))
        return SimpleNamespace(results=results, partial_failure_error=None)


def _call(fake, **args):
    return json.loads(manage_customer_goals.call(fake, {"customer_id": CID, **args})[0].text)


class CustomerGoalTests(unittest.TestCase):
    def test_new_customers_only_links_the_campaign_to_the_accounts_goal(self):
        fake = FakeServices()
        out = _call(fake, items=[{"campaign_id": "11", "customer_acquisition": "TARGET_SPECIFIC"}])
        self.assertEqual(out["status"], "PROPOSED")
        request = fake.requests[0]
        self.assertTrue(request["validate_only"])
        self.assertEqual(request["operations"], [{"create": {
            "campaign": CAMP, "goal": NCA_GOAL, "campaign_new_customer_acquisition_settings": {"target_option": "TARGET_SPECIFIC"}}}])
        line = out["change_items"][0]
        self.assertEqual(line["primary_key_readable"], 'New customers, campaign "Spring PMax"')
        self.assertIn("new customers only", " ".join(line["warnings"]))

    def test_an_existing_link_is_updated_and_read_back(self):
        fake = FakeServices(configs={NCA_CONFIG: ("campaign_goal_config", {NCA: "TARGET_SPECIFIC"})})
        preview = _call(fake, items=[{"campaign_id": "11", "customer_acquisition": "TARGET_ALL"}])
        self.assertEqual(fake.requests[0]["operations"][0]["update_mask"], {"paths": [NCA]})
        applied = _call(fake, items=[{"campaign_id": "11", "customer_acquisition": "TARGET_ALL"}], validate_only=False,
                        checksum=preview["checksum"])
        self.assertEqual((applied["status"], applied["results"][0]["outcome"]), ("APPLIED", "applied"))
        self.assertNotIn("partial_failure", fake.requests[-1])

    def test_retention_links_without_target_option_which_google_allowlists(self):
        fake = FakeServices()
        preview = _call(fake, items=[{"campaign_id": "11", "retention": "TARGET_ALL"}])
        self.assertEqual(fake.requests[0]["operations"], [{"create": {
            "campaign": CAMP, "goal": RET_GOAL, "campaign_retention_settings": {}}}])
        self.assertEqual([(line["primary_key_readable"], line["value_readable"]) for line in preview["change_items"]],
                         [('Retention, campaign "Spring PMax"', "added")])
        applied = _call(fake, items=[{"campaign_id": "11", "retention": "TARGET_ALL"}], validate_only=False,
                        checksum=preview["checksum"])
        self.assertEqual(applied["results"][0]["outcome"], "applied")
        self.assertEqual(applied["results"][0]["item_key"], RET_CONFIG)

    def test_a_link_made_between_preview_and_confirm_is_stale(self):
        fake = FakeServices()
        preview = _call(fake, items=[{"campaign_id": "11", "customer_acquisition": "TARGET_SPECIFIC"}])
        fake.state[NCA_CONFIG] = ("campaign_goal_config", {NCA: "TARGET_ALL"})  # someone linked it in Google Ads
        out = _call(fake, items=[{"campaign_id": "11", "customer_acquisition": "TARGET_SPECIFIC"}], validate_only=False,
                    checksum=preview["checksum"])
        self.assertEqual(out["status"], "STALE")
        self.assertEqual(len(fake.requests), 1)  # only the preview reached Google

    def test_retention_already_linked_is_unchanged(self):
        fake = FakeServices(configs={RET_CONFIG: ("campaign_goal_config", {RET: "TARGET_ALL"})})
        out = _call(fake, items=[{"campaign_id": "11", "retention": "TARGET_ALL"}])
        self.assertEqual(out["status"], "NOTHING_TO_DO")
        self.assertEqual(out["unchanged"], [{"item_key": RET_CONFIG, "campaign_id": "11", "reason": "already linked to the goal"}])
        self.assertEqual(fake.requests, [])

    def test_returning_customers_only_sets_target_option(self):
        fake = FakeServices()
        out = _call(fake, items=[{"campaign_id": "11", "retention": "TARGET_SPECIFIC"}])
        self.assertEqual(fake.requests[0]["operations"][0]["create"]["campaign_retention_settings"],
                         {"target_option": "TARGET_SPECIFIC"})
        self.assertIn("allowlisted", out["change_items"][0]["warnings"][0])
        fake = FakeServices(configs={RET_CONFIG: ("campaign_goal_config", {RET: "TARGET_SPECIFIC"})})
        _call(fake, items=[{"campaign_id": "11", "retention": "TARGET_ALL"}])  # back from returning-only
        self.assertEqual(fake.requests[0]["operations"][0]["update_mask"], {"paths": [RET]})

    def test_customer_acquisition_always_sends_target_option(self):
        fake = FakeServices()
        _call(fake, items=[{"campaign_id": "11", "customer_acquisition": "TARGET_ALL"}])
        self.assertEqual(fake.requests[0]["operations"][0]["create"]["campaign_new_customer_acquisition_settings"],
                         {"target_option": "TARGET_ALL"})

    def test_a_failed_goal_read_is_refused_in_words(self):
        fake = FakeServices()

        def broken(customer_id, query):
            raise RuntimeError("The caller does not have permission.")

        fake.search = broken
        with self.assertRaisesRegex(ValueError, "Couldn't read the account's customer goals, so nothing was sent: The caller"):
            _call(fake, items=[{"campaign_id": "11", "customer_acquisition": "TARGET_SPECIFIC"}])

    def test_without_the_accounts_goal_it_is_refused_in_words(self):
        with self.assertRaisesRegex(ValueError, "new customer acquisition goal first"):
            _call(FakeServices(goals=()), items=[{"campaign_id": "11", "customer_acquisition": "TARGET_SPECIFIC"}])

    def test_bad_answers_refused(self):
        with self.assertRaisesRegex(ValueError, "TARGET_ALL or TARGET_SPECIFIC"):
            _call(FakeServices(), items=[{"campaign_id": "11", "retention": "SOME"}])
        with self.assertRaisesRegex(ValueError, "nothing to change"):
            _call(FakeServices(), items=[{"campaign_id": "11"}])
