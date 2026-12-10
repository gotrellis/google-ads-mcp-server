"""create_campaign_structure: a whole Search launch, previewed by Google and sent all-or-nothing.

Run with: ``uv run python -m unittest tests.test_create_campaign_structure``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from google_ads_mcp.tools import create_campaign_structure as tool
from tests.test_engine import CID, FakeAds, _client, _google_refusal
from tests.test_launch_tree import _tree


class LaunchAds(FakeAds):
    """Google for a launch: previews pass (or refuse with ``refuse``), a send creates every item with a real id and
    keeps it readable; ``campaign_status`` is what a read of the new campaign shows."""

    def __init__(self, *, refuse=None, campaign_status="PAUSED", raise_on_commit=None):
        super().__init__({})
        self.refuse, self.campaign_status, self.raise_on_commit = refuse, campaign_status, raise_on_commit
        self.queries: list[str] = []
        self.next_id = 100

    def search(self, customer_id, query):
        self.queries.append(query)
        return super().search(customer_id, query)

    def mutate(self, request):
        self.requests.append(request)
        if request.get("validate_only"):
            if self.refuse:
                raise self.refuse
            return SimpleNamespace(mutate_operation_responses=[], partial_failure_error=None)
        if self.raise_on_commit:
            raise self.raise_on_commit
        responses, real = [], {}
        for op in request["mutate_operations"]:
            (kind, body), = op.items()
            resource = kind.removesuffix("_operation")
            if "update" in body:
                rn = body["update"]["resource_name"]
                for temp, made in real.items():
                    rn = rn.replace(temp, made)
                if resource == "campaign" and rn in self.state:
                    self.state[rn][1]["status"] = body["update"]["status"]
                responses.append(SimpleNamespace(resource_name=rn))
                continue
            create = body["create"]
            temp = create.get("resource_name", "")
            segment = temp.rsplit("/", 2)[-2] if temp else f"{resource}s"
            rn = f"customers/{CID}/{segment}/{self.next_id}"
            self.next_id += 1
            if temp:
                real[temp.rsplit("/", 1)[-1]] = str(self.next_id - 1)
            values = _flat(create)
            if resource == "campaign":
                values["status"] = self.campaign_status
            for key, value in list(values.items()):
                if isinstance(value, str):
                    for t, made in real.items():
                        value = value.replace(f"/{t}", f"/{made}")
                    values[key] = value
            self.state[rn] = (resource, values)
            responses.append(SimpleNamespace(resource_name=rn))
        return SimpleNamespace(mutate_operation_responses=responses, partial_failure_error=None)


def _flat(node, prefix=""):
    out = {}
    for key, value in node.items():
        if key == "resource_name":
            continue
        if isinstance(value, dict) and value:
            out.update(_flat(value, f"{prefix}{key}."))
        else:
            out[f"{prefix}{key}"] = value
    return out


def _call(ads, **arguments):
    args = {"customer_id": CID, "campaign_type": "SEARCH", "_account_currency": "USD", **arguments}
    return json.loads(tool.call(_client(ads), args)[0].text)


class CreateCampaignStructureTests(unittest.TestCase):
    def test_incomplete_tree_returns_next_questions_without_calling_google(self):
        ads = LaunchAds()
        out = _call(ads, tree={"campaign": {}})
        self.assertEqual(out["status"], "NEEDS_ANSWERS")
        self.assertEqual(out["for"], "campaign")
        self.assertEqual(out["next_questions"][0]["key"], "goal")
        self.assertEqual(ads.requests, [])

    def test_a_new_campaign_without_ad_groups_asks_for_the_first_one(self):
        tree = _tree()
        tree["ad_groups"] = []
        out = _call(LaunchAds(), tree=tree)
        self.assertEqual(out["status"], "NEEDS_ANSWERS")
        self.assertEqual(out["for"], "ad_groups[0]")

    def test_preview_sends_one_validate_only_mutate(self):
        ads = LaunchAds()
        out = _call(ads, tree=_tree())
        self.assertEqual(out["status"], "PROPOSED")
        self.assertEqual(len(ads.requests), 1)
        self.assertTrue(ads.requests[0]["validate_only"])
        self.assertEqual(out["operation_count"], len(ads.requests[0]["mutate_operations"]))

    def test_apply_is_atomic_and_reads_back(self):
        ads = LaunchAds()
        preview = _call(ads, tree=_tree())
        out = _call(ads, tree=_tree(), validate_only=False, checksum=preview["checksum"])
        self.assertFalse(ads.requests[-1]["partial_failure"])
        self.assertEqual({r["outcome"] for r in out["results"]}, {"applied"}, out["results"])

    def test_campaign_found_enabled_after_apply_is_paused_again(self):
        ads = LaunchAds(campaign_status="ENABLED")
        preview = _call(ads, tree=_tree())
        out = _call(ads, tree=_tree(), validate_only=False, checksum=preview["checksum"])
        campaign = next(r for r in out["results"] if r["item_key"].startswith(f"customers/{CID}/campaigns/"))
        self.assertTrue(campaign["status_corrected"])
        self.assertEqual(ads.state[campaign["item_key"]][1]["status"], "PAUSED")

    def test_exemptible_policy_needs_the_exact_keys(self):
        from google.ads.googleads.v26.common.types.policy import PolicyViolationKey
        from google.ads.googleads.v26.errors.types.errors import ErrorDetails, PolicyViolationDetails

        details = ErrorDetails(policy_violation_details=PolicyViolationDetails(
            is_exemptible=True, key=PolicyViolationKey(policy_name="TRADEMARKS", violating_text="Acme")))
        refusal = _google_refusal(("Trademark.", 5, None, details))
        out = _call(LaunchAds(refuse=refusal), tree=_tree())
        self.assertEqual(out["status"], "REFUSED")
        finding = out["refusals"][0]
        self.assertTrue(finding["policy"]["exemptible"])

        ads = LaunchAds()
        exempt = [{"item_key": finding["item_key"], "policy_name": "TRADEMARKS", "violating_text": "Acme"}]
        _call(ads, tree=_tree(), exempt_policy_keys=exempt)
        op = ads.requests[0]["mutate_operations"][5]
        (kind, body), = op.items()
        keys = body.get("exempt_policy_violation_keys") or body.get("policy_validation_parameter", {}).get(
            "exempt_policy_violation_keys")
        self.assertEqual(keys, [{"policy_name": "TRADEMARKS", "violating_text": "Acme"}])

    def test_exemption_for_an_item_that_cannot_be_exempted_is_refused(self):
        exempt = [{"item_key": f"customers/{CID}/campaigns/-2", "policy_name": "X", "violating_text": "y"}]
        with self.assertRaisesRegex(ValueError, "only ads and keywords"):
            _call(LaunchAds(), tree=_tree(), exempt_policy_keys=exempt)

    def test_stale_checksum_writes_nothing(self):
        ads = LaunchAds()
        out = _call(ads, tree=_tree(), validate_only=False, checksum="0" * 64)
        self.assertEqual(out["status"], "STALE")
        self.assertFalse([r for r in ads.requests if not r.get("validate_only")])

    def test_sub_tree_reads_the_campaign_status(self):
        ads = LaunchAds()
        ads.state[f"customers/{CID}/campaigns/111"] = ("campaign", {"status": "ENABLED"})
        _call(ads, tree={"campaign_id": "111", "ad_groups": _tree()["ad_groups"]})
        group_op = next(op for op in ads.requests[0]["mutate_operations"] if "ad_group_operation" in op)
        self.assertEqual(group_op["ad_group_operation"]["create"]["status"], "PAUSED")


if __name__ == "__main__":
    unittest.main()


class CompactTests(unittest.TestCase):
    def test_compact_answers_leave_out_the_per_field_lines(self):
        ads = LaunchAds()
        preview = _call(ads, tree=_tree(), compact=True)
        self.assertNotIn("change_items", preview)
        self.assertNotIn("state", preview)
        out = _call(ads, tree=_tree(), validate_only=False, checksum=preview["checksum"], compact=True)
        self.assertNotIn("state", out)
        self.assertEqual(set(out["results"][0]) - {"status_corrected", "status_found"},
                         {"ref", "item_key", "id", "name", "outcome"})

    def test_compact_and_full_previews_share_the_checksum(self):
        ads = LaunchAds()
        self.assertEqual(_call(ads, tree=_tree(), compact=True)["checksum"], _call(ads, tree=_tree())["checksum"])


class BudgetSanityTests(unittest.TestCase):
    """A launch's budget far above every budget the account already runs is most likely a typo (25000 for 25.00)."""

    def _ads(self, largest):
        ads = LaunchAds()
        ads.state["customers/6584437513/campaignBudgets/1"] = ("campaign_budget", {"amount_micros": largest})
        original = ads.search

        def search(customer_id, query):
            if "FROM campaign_budget" in query and "ORDER BY" in query:
                return [SimpleNamespace(campaign_budget=SimpleNamespace(amount_micros=largest))]
            return original(customer_id, query)

        ads.search = search
        return ads

    def test_a_budget_far_above_the_account_is_refused(self):
        tree = _tree(budget_amount=25000)
        with self.assertRaisesRegex(ValueError, "allow_large_change"):
            _call(self._ads(30_000_000), tree=tree)

    def test_the_person_can_confirm_it(self):
        out = _call(self._ads(30_000_000), tree=_tree(budget_amount=25000), allow_large_change=True)
        self.assertEqual(out["status"], "PROPOSED")

    def test_an_ordinary_budget_passes(self):
        self.assertEqual(_call(self._ads(30_000_000), tree=_tree(budget_amount=60))["status"], "PROPOSED")

    def test_a_new_account_has_nothing_to_compare(self):
        self.assertEqual(_call(LaunchAds(), tree=_tree(budget_amount=25000))["status"], "PROPOSED")


class CeilingMessageTests(unittest.TestCase):
    def test_the_refusal_names_the_ceiling(self):
        from google_ads_mcp.tools import _limits

        with self.assertRaisesRegex(ValueError, "the most is"):
            _call(LaunchAds(), tree=_tree(budget_amount=_limits.max_amount_micros() / 1_000_000 + 1))


class ToolSchemaTests(unittest.TestCase):
    def test_tool_schema_describes_the_tree(self):
        from google_ads_mcp.launch import steps

        self.assertEqual(tool.TOOL.input_schema["properties"]["tree"], steps.tree_schema("SEARCH"))


def _required_only(**campaign_overrides) -> dict:
    """Only the required answers: what a skill that nobody answers questions for maps."""
    campaign = {
        "goal": "SALES", "conversion_goals": "ACCOUNT_DEFAULTS", "name": "Shoes - Search",
        "bidding_strategy": "MAXIMIZE_CONVERSIONS", "search_partners": True, "display_network": False,
        "locations": ["2840"], "eu_political_ads": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING", "ai_max": True,
        "budget_type": "DAILY", "budget_source": "NEW", "budget_amount": 25.0, **campaign_overrides,
    }
    group = {"name": "Shoes", "keywords": [{"text": "running shoes", "match_type": "PHRASE"}],
             "ads": [{"headlines": ["Running shoes", "Free delivery", "Shop the sale"],
                      "descriptions": ["All sizes in stock.", "Returns within 30 days."],
                      "final_urls": ["https://example.com/shoes"]}]}
    return {"campaign": {k: v for k, v in campaign.items() if v is not None}, "ad_groups": [group]}


class FillDefaultsTests(unittest.TestCase):
    """A skill can't be asked: with fill_defaults only a missing required answer stops the launch."""

    def test_fill_defaults_previews_with_only_required_answers(self):
        self.assertEqual(_call(LaunchAds(), tree=_required_only(), fill_defaults=True)["status"], "PROPOSED")

    def test_fill_defaults_still_names_a_missing_required_answer(self):
        answer = _call(LaunchAds(), tree=_required_only(name=None), fill_defaults=True)
        self.assertEqual(answer["status"], "NEEDS_ANSWERS")
        self.assertEqual([q["key"] for q in answer["next_questions"]], ["name"])

    def test_without_fill_defaults_optional_questions_are_asked(self):
        self.assertEqual(_call(LaunchAds(), tree=_required_only())["status"], "NEEDS_ANSWERS")

    def test_fill_defaults_is_in_the_schema(self):
        self.assertEqual(tool.TOOL.input_schema["properties"]["fill_defaults"]["type"], "boolean")


class GoogleAdjustsOnCreate(LaunchAds):
    """Google as it really answers a total-budget launch started today: a campaign's own budget takes the campaign's
    name, and a start already past (midnight today) begins now."""

    def mutate(self, request):
        answer = super().mutate(request)
        if not request.get("validate_only"):
            campaign = next((v for r, v in self.state.values() if r == "campaign"), {})
            for resource, values in self.state.values():
                if resource == "campaign_budget" and campaign.get("name"):
                    values["name"] = campaign["name"]
                if resource == "campaign" and str(values.get("start_date_time", "")).endswith("00:00:00"):
                    values["start_date_time"] = values["start_date_time"][:10] + " 13:57:59"
        return answer


class GoogleAdjustmentsAreNotRefusalsTests(unittest.TestCase):
    def test_a_total_budget_launch_started_today_reads_back_as_applied(self):
        import datetime

        today = datetime.date.today().isoformat()
        tree = _tree(budget_type="TOTAL", total_start_date=today, total_end_date="2099-01-05")
        ads = GoogleAdjustsOnCreate()
        preview = _call(ads, tree=tree)
        out = _call(ads, tree=tree, validate_only=False, checksum=preview["checksum"])
        self.assertEqual({r["outcome"] for r in out["results"]}, {"applied"}, out["results"])

    def test_a_start_moved_to_another_day_is_still_reported(self):
        from google_ads_mcp.tools import _engine

        self.assertTrue(_engine._same_field("start_date_time", "2026-12-10 00:00:00", "2026-12-10 13:57:59"))
        self.assertFalse(_engine._same_field("start_date_time", "2026-12-10 00:00:00", "2026-12-11 00:00:00"))
