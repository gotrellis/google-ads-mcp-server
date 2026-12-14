"""manage_account, manage_experiments (create, schedule, async errors) and labels on ads.

Run with: ``uv run python -m unittest tests.test_manage_account``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace as NS

from google_ads_mcp.tools import manage_account, manage_experiments, manage_label_associations
from tests.test_change_coverage import _excluded
from tests.test_engine import CID, FakeAds, _client

ACCOUNT = f"customers/{CID}"
CAMPAIGN = f"customers/{CID}/campaigns/11"


def _call(tool, ads, client=None, **args):
    return json.loads(tool.call(client or _client(ads), {"customer_id": CID, "_account_currency": "USD", **args})[0].text)


class CreatingFake(FakeAds):
    """FakeAds that also makes created items under real names, and a test copy for a treatment arm."""

    def mutate(self, request):
        if request.get("validate_only"):
            return super().mutate(request)
        self.requests.append(request)
        real, responses = {}, []
        for n, op in enumerate(request["mutate_operations"]):
            (kind, body), = op.items()
            if "update" in body:
                rn = body["update"]["resource_name"]
                for path in body["update_mask"]["paths"]:
                    self.state[rn][1][path] = body["update"][path]
                responses.append(NS(resource_name=rn))
                continue
            temp = body["create"]["resource_name"]
            rn = f"{temp.rsplit('/', 1)[0]}/50{n}"
            real[temp] = rn
            values = {k: real.get(v, v) if isinstance(v, str) else v for k, v in body["create"].items() if k != "resource_name"}
            self.state[rn] = (kind.removesuffix("_operation"), values)
            if kind == "experiment_arm_operation" and values.get("control") is False:
                copy = f"customers/{CID}/campaigns/77"
                values["in_design_campaigns"] = [copy]
                self.state[copy] = ("campaign", {"name": "Brand [experiment]", "advertising_channel_type": "SEARCH"})
            responses.append(NS(resource_name=rn))
        return NS(mutate_operation_responses=responses, partial_failure_error=None)


class AccountTests(unittest.TestCase):
    def test_turn_on_auto_tagging(self):
        ads = FakeAds({ACCOUNT: ("customer", {"descriptive_name": "Trellis", "auto_tagging_enabled": False})})
        proposal = _call(manage_account, ads, auto_tagging=True)
        self.assertEqual(proposal["change_items"][0]["original_value_readable"], "off")
        done = _call(manage_account, ads, auto_tagging=True, validate_only=False, checksum=proposal["checksum"])
        self.assertEqual(done["status"], "APPLIED")
        self.assertEqual(ads.requests[-1]["mutate_operations"][0]["customer_operation"]["update"],
                         {"resource_name": ACCOUNT, "auto_tagging_enabled": True})

    def test_tracking_and_suffix_use_the_shared_builder(self):
        ads = FakeAds({ACCOUNT: ("customer", {"tracking_url_template": "old", "final_url_suffix": "a=1"})})
        _call(manage_account, ads, tracking_template="{lpurl}?s=x", final_url_suffix="")
        op = ads.requests[0]["mutate_operations"][0]["customer_operation"]
        self.assertEqual(op["update"], {"resource_name": ACCOUNT, "tracking_url_template": "{lpurl}?s=x", "final_url_suffix": None})

    def test_recommendation_auto_apply_off(self):
        rn = f"{ACCOUNT}/recommendationSubscriptions/KEYWORD"
        ads = FakeAds({rn: ("recommendation_subscription", {"status": "ENABLED"})})
        sent = []

        def mutate(request):
            sent.append(request)
            if not request.get("validate_only"):
                ads.state[rn][1]["status"] = "PAUSED"
            return NS(results=[NS(resource_name=rn)], partial_failure_error=None)

        client = NS(get_service=lambda name: NS(mutate_recommendation_subscription=mutate) if name == "RecommendationSubscriptionService" else ads)
        proposal = _call(manage_account, ads, client, recommendation_auto_apply={"KEYWORD": False})
        self.assertEqual(proposal["change_items"][0]["value_readable"], "Paused")
        done = _call(manage_account, ads, client, recommendation_auto_apply={"KEYWORD": False}, validate_only=False,
                     checksum=proposal["checksum"])
        self.assertEqual(done["status"], "APPLIED")
        self.assertEqual(sent[-1]["operations"][0]["update"], {"resource_name": rn, "status": "PAUSED"})

    def test_auto_apply_is_sent_alone(self):
        with self.assertRaisesRegex(ValueError, "on its own"):
            _call(manage_account, FakeAds({}), auto_tagging=True, recommendation_auto_apply={"KEYWORD": True})

    def test_account_admin_fields_excluded(self):
        for path in ("descriptive_name", "conversion_tracking_setting.google_ads_conversion_customer",
                     "video_customer.third_party_integration_partners"):
            self.assertIn("D74", _excluded()["Customer"][path])
        with self.assertRaisesRegex(ValueError, "Nothing to change"):
            _call(manage_account, FakeAds({}), descriptive_name="New name")


class ExperimentTests(unittest.TestCase):
    def _item(self, **more):
        return {"name": "Broad test", "campaign_id": "11", "traffic_split_percent": 30, "start_date": "2027-01-10",
                "end_date": "2027-02-10", **more}

    def test_create_experiment_with_split(self):
        ads = CreatingFake({CAMPAIGN: ("campaign", {"name": "Brand", "advertising_channel_type": "SEARCH"})})
        args = dict(operation="CREATE", items=[self._item(changes={"final_url_suffix": "t=1"})])
        proposal = _call(manage_experiments, ads, **args)
        self.assertEqual(proposal["status"], "PROPOSED")
        self.assertIn("final url suffix t=1", proposal["change_items"][0]["warnings"][0])
        done = _call(manage_experiments, ads, **args, validate_only=False, checksum=proposal["checksum"])
        ops = ads.requests[-3]["mutate_operations"]
        arms = [o["experiment_arm_operation"]["create"] for o in ops[1:]]
        self.assertEqual([(a["control"], a["traffic_split"]) for a in arms], [(True, 70), (False, 30)])
        self.assertEqual(arms[0]["campaigns"], [CAMPAIGN])
        self.assertEqual(ops[0]["experiment_operation"]["create"]["type_"], "SEARCH_CUSTOM")
        self.assertEqual([r["outcome"] for r in done["results"]], ["applied"] * 4)
        self.assertEqual(ads.state[f"customers/{CID}/campaigns/77"][1]["final_url_suffix"], "t=1")

    def test_arm_changes_go_on_the_test_copy_once_google_made_it(self):
        arm, copy = f"customers/{CID}/experimentArms/3~2", f"customers/{CID}/campaigns/77"
        ads = CreatingFake({arm: ("experiment_arm", {"in_design_campaigns": [copy]}),
                            copy: ("campaign", {"name": "Brand [experiment]", "status": "ENABLED"})})
        results = manage_experiments._apply_changes(_client(ads), CID, arm, {"status": "PAUSED"}, "USD")
        self.assertEqual([(r["item_key"], r["outcome"]) for r in results], [(copy, "applied")])
        self.assertEqual(ads.requests[-1]["mutate_operations"][0]["campaign_operation"]["update"],
                         {"resource_name": copy, "status": "PAUSED"})
        ads = FakeAds({arm: ("experiment_arm", {"in_design_campaigns": []})})
        results = manage_experiments._apply_changes(_client(ads), CID, arm, {"status": "PAUSED"}, "USD")
        self.assertEqual(results[0]["outcome"], "unknown")
        self.assertEqual(ads.requests, [])  # nothing sent before Google has made the copy

    def test_a_split_outside_1_to_99_is_refused(self):
        ads = CreatingFake({CAMPAIGN: ("campaign", {"name": "Brand", "advertising_channel_type": "SEARCH"})})
        with self.assertRaisesRegex(ValueError, "1 to 99"):
            _call(manage_experiments, ads, operation="CREATE", items=[self._item(traffic_split_percent=100)])

    def test_schedule_reads_async_errors_back(self):
        key = f"customers/{CID}/experiments/3"
        ads = FakeAds({key: ("experiment", {"name": "Broad test", "status": "SETUP"})})
        calls = []
        service = NS(schedule_experiment=lambda **kw: NS(),
                     list_experiment_async_errors=lambda **kw: calls.append(1) or ([NS(message="The start date is in the past.")] if len(calls) > 1 else []))
        client = NS(get_service=lambda name: service if name == "ExperimentService" else ads)
        proposal = _call(manage_experiments, ads, client, operation="SCHEDULE", items=[{"experiment_id": "3"}])
        done = _call(manage_experiments, ads, client, operation="SCHEDULE", items=[{"experiment_id": "3"}], validate_only=False,
                     checksum=proposal["checksum"])
        self.assertEqual(done["results"][0]["outcome"], "not_applied")
        self.assertIn("start date is in the past", done["results"][0]["reason"])

    def test_an_error_from_an_earlier_attempt_is_not_this_sends(self):
        key = f"customers/{CID}/experiments/3"
        ads = FakeAds({key: ("experiment", {"name": "Broad test", "status": "SETUP"})})
        service = NS(schedule_experiment=lambda **kw: NS(), list_experiment_async_errors=lambda **kw: [NS(message="Old problem.")])
        client = NS(get_service=lambda name: service if name == "ExperimentService" else ads)
        items = [{"experiment_id": "3"}]
        proposal = _call(manage_experiments, ads, client, operation="SCHEDULE", items=items)
        done = _call(manage_experiments, ads, client, operation="SCHEDULE", items=items, validate_only=False, checksum=proposal["checksum"])
        self.assertEqual(done["results"][0]["outcome"], "unknown")

    def test_end_and_promote_do_not_read_async_errors(self):
        key = f"customers/{CID}/experiments/3"
        for operation in ("END", "PROMOTE"):
            ads = FakeAds({key: ("experiment", {"name": "Broad test", "status": "ENABLED"})})

            def boom(**kw):
                raise AssertionError("read errors")
            service = NS(end_experiment=lambda **kw: NS(), promote_experiment=lambda **kw: NS(), list_experiment_async_errors=boom)
            client = NS(get_service=lambda name: service if name == "ExperimentService" else ads)
            proposal = _call(manage_experiments, ads, client, operation=operation, items=[{"experiment_id": "3"}])
            done = _call(manage_experiments, ads, client, operation=operation, items=[{"experiment_id": "3"}], validate_only=False,
                         checksum=proposal["checksum"])
            self.assertEqual(done["results"][0]["outcome"], "unknown")

    def test_graduate_without_budgets_is_refused(self):
        with self.assertRaisesRegex(ValueError, r"GRADUATE needs budgets: \[\{campaign_id, budget_id\}\]"):
            _call(manage_experiments, FakeAds({}), operation="GRADUATE", items=[{"experiment_id": "3"}])

    def test_graduate_sends_the_budgets(self):
        key = f"customers/{CID}/experiments/3"
        ads = FakeAds({key: ("experiment", {"name": "Broad test", "status": "ENABLED"})})
        seen = []
        service = NS(graduate_experiment=lambda request: seen.append(request), list_experiment_async_errors=lambda **kw: [])
        client = NS(get_service=lambda name: service if name == "ExperimentService" else ads)
        items = [{"experiment_id": "3", "budgets": [{"campaign_id": "77", "budget_id": "5"}]}]
        proposal = _call(manage_experiments, ads, client, operation="GRADUATE", items=items)
        _call(manage_experiments, ads, client, operation="GRADUATE", items=items, validate_only=False, checksum=proposal["checksum"])
        self.assertEqual(seen[0], {"experiment": key, "campaign_budget_mappings": [
            {"experiment_campaign": f"customers/{CID}/campaigns/77", "campaign_budget": f"customers/{CID}/campaignBudgets/5"}]})


class ExperimentTypeTests(unittest.TestCase):
    """Each accepted type builds the data it needs; the rest are refused in words."""

    def _create(self, channel="SEARCH", confirm=True, **more):
        ads = CreatingFake({CAMPAIGN: ("campaign", {"name": "Brand", "advertising_channel_type": channel}),
                            f"customers/{CID}/campaigns/12": ("campaign", {"name": "Other"}),
                            f"customers/{CID}/assets/31": ("asset", {"text_asset.text": "Free returns"}),
                            f"customers/{CID}/assetGroups/5": ("asset_group", {"name": "Rugs"})})
        item = {"name": "T", "campaign_id": "11", "traffic_split_percent": 50, "start_date": "2027-01-10", "end_date": "2027-02-10", **more}
        proposal = _call(manage_experiments, ads, operation="CREATE", items=[item])
        if not confirm:
            return ads, proposal
        done = _call(manage_experiments, ads, operation="CREATE", items=[item], validate_only=False, checksum=proposal["checksum"])
        ops = ads.requests[-1]["mutate_operations"]
        return ads, proposal, done, ops[0]["experiment_operation"]["create"], [o["experiment_arm_operation"]["create"] for o in ops[1:]]

    def test_compare_campaigns_needs_the_other_campaign(self):
        with self.assertRaisesRegex(ValueError, "compare_campaign_id"):
            self._create(experiment_type="COMPARE_CAMPAIGNS")
        _, proposal, done, exp, arms = self._create(experiment_type="COMPARE_CAMPAIGNS", compare_campaign_id="12")
        self.assertEqual(exp["type_"], "COMPARE_CAMPAIGNS")
        self.assertEqual((arms[0]["campaigns"], arms[1]["campaigns"]), ([CAMPAIGN], [f"customers/{CID}/campaigns/12"]))
        self.assertEqual({r["outcome"] for r in done["results"]}, {"applied"})
        self.assertIn('\\"Other\\"', json.dumps(proposal["change_items"]))

    def test_pmax_replacement_of_a_shopping_campaign(self):
        with self.assertRaisesRegex(ValueError, "needs pmax"):
            self._create("SHOPPING", experiment_type="PMAX_REPLACEMENT_SHOPPING")
        with self.assertRaisesRegex(ValueError, "Shopping campaign"):
            self._create("SEARCH", experiment_type="PMAX_REPLACEMENT_SHOPPING", pmax={"budget": 50, "bidding_strategy_type": "MAXIMIZE_CONVERSIONS"})
        pmax = {"budget": 50, "bidding_strategy_type": "MAXIMIZE_CONVERSION_VALUE", "target_roas": 400}
        _, _, done, exp, arms = self._create("SHOPPING", experiment_type="PMAX_REPLACEMENT_SHOPPING", pmax=pmax)
        self.assertEqual(arms[1]["performance_max_experiment_arm_info"]["experimental_performance_max_campaign_settings"],
                         {"budget_amount_micros": 50_000_000, "bidding_strategy_type": "MAXIMIZE_CONVERSION_VALUE", "target_roas": 4.0})
        self.assertEqual(done["status"], "APPLIED")

    def test_optimize_assets_in_an_asset_group(self):
        with self.assertRaisesRegex(ValueError, "asset_group_id and assets"):
            self._create("PERFORMANCE_MAX", experiment_type="OPTIMIZE_ASSETS")
        assets = [{"asset_id": "31", "field_type": "HEADLINE"}]
        _, proposal, done, exp, arms = self._create("PERFORMANCE_MAX", experiment_type="OPTIMIZE_ASSETS", asset_group_id="5", assets=assets,
                                                    subtype="COMPARE_ASSETS")
        group = f"customers/{CID}/assetGroups/5"
        self.assertEqual(exp["optimize_assets_experiment"], {"optimize_assets_experiment_subtype": "COMPARE_ASSETS"})
        self.assertEqual(arms[0]["asset_groups"], [{"asset_group": group}])
        self.assertEqual(arms[1]["asset_groups"], [{"asset_group": group, "asset_group_assets": [
            {"asset": f"customers/{CID}/assets/31", "field_type": "HEADLINE"}]}])
        text = json.dumps(proposal["change_items"])
        self.assertIn('Free returns', text)
        self.assertIn('Rugs', text)
        self.assertEqual(done["status"], "APPLIED")

    def test_optimize_assets_on_ads(self):
        variations = [{"ad_group_id": "7", "ad_id": "88", "assets": [{"asset_id": "31", "field_type": "HEADLINE", "action": "ADD"}]}]
        _, _, _, _, arms = self._create("SEARCH", experiment_type="OPTIMIZE_ASSETS", ad_variations=variations)
        self.assertEqual(arms[1]["asset_testing_info"]["asset_variation_infos"], [{
            "base_ad_group": f"customers/{CID}/adGroups/7", "base_ad": f"customers/{CID}/adGroupAds/7~88",
            "asset_details": [{"asset": f"customers/{CID}/assets/31", "field_type": "HEADLINE", "asset_detail_operation": "ADD"}]}])
        variations[0]["assets"][0]["action"] = "SWAP"
        with self.assertRaisesRegex(ValueError, "ADD or REMOVE"):
            self._create("SEARCH", experiment_type="OPTIMIZE_ASSETS", ad_variations=variations)

    def test_types_google_sets_itself(self):
        for kind, channel in (("ADOPT_AI_MAX", "SEARCH"), ("ADOPT_BROAD_MATCH_KEYWORDS", "SEARCH"),
                              ("PMAX_TEXT_CUSTOMIZATION_FINAL_URL_EXPANSION", "PERFORMANCE_MAX")):
            with self.subTest(kind=kind):
                _, _, done, exp, arms = self._create(channel, experiment_type=kind)
                self.assertEqual(exp["type_"], kind)
                self.assertEqual(done["status"], "APPLIED")
                with self.assertRaisesRegex(ValueError, "Google sets what it tests"):
                    self._create(channel, experiment_type=kind, changes={"final_url_suffix": "a=1"})
                with self.assertRaisesRegex(ValueError, "campaign"):
                    self._create("SHOPPING", experiment_type=kind)

    def test_unsupported_and_unknown_types_are_refused_in_words(self):
        for kind in ("YOUTUBE_CUSTOM", "HOTEL_CUSTOM", "AD_VARIATION", "SMART_MATCHING", "SEARCH_AUTOMATED_BIDDING_STRATEGY"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "made in Google Ads. Here: SEARCH_CUSTOM"):
                self._create(experiment_type=kind)
        with self.assertRaisesRegex(ValueError, "not a Google experiment type"):
            self._create(experiment_type="FUNKY")


class LabelOnAdTests(unittest.TestCase):
    def test_label_an_ad(self):
        ads = FakeAds({})
        _call(manage_label_associations, ads, operation="CREATE", association_type="AD", resource_id="7~88", label_id="5")
        self.assertEqual(ads.requests[0]["mutate_operations"][0]["ad_group_ad_label_operation"]["create"],
                         {"ad_group_ad": f"customers/{CID}/adGroupAds/7~88", "label": f"customers/{CID}/labels/5"})

    def test_an_ad_needs_both_ids(self):
        with self.assertRaisesRegex(ValueError, "ad_group_id"):
            _call(manage_label_associations, FakeAds({}), operation="CREATE", association_type="AD", resource_id="88", label_id="5")


if __name__ == "__main__":
    unittest.main()
