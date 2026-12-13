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
    def test_unknown_type_refused(self):
        with self.assertRaises(ValueError) as caught:
            _call(LaunchAds(), campaign_type="VIDEO", tree=_tree())
        for name in ("SEARCH", "PERFORMANCE_MAX", "SHOPPING", "DEMAND_GEN"):
            self.assertIn(name, str(caught.exception))

    def test_missing_type_refused(self):
        ads = LaunchAds()
        args = {"customer_id": CID, "_account_currency": "USD", "tree": _tree()}
        with self.assertRaises(ValueError):
            tool.call(_client(ads), args)
        self.assertEqual(ads.requests, [])

    def test_type_without_builder_refused_plainly(self):
        from unittest import mock

        from google_ads_mcp.launch import steps

        with mock.patch.dict(steps.KINDS, {"NEW_TYPE": ("new_campaign", "new_ad_group")}):
            with self.assertRaises(ValueError) as caught:
                _call(LaunchAds(), campaign_type="NEW_TYPE", tree={"campaign": {}})
        self.assertIn("not available yet", str(caught.exception))

    def test_demand_gen_previews(self):
        from tests.test_launch_demand_gen import _tree as demand_gen_tree

        ads = LaunchAds()
        out = _call(ads, campaign_type="DEMAND_GEN", tree=demand_gen_tree())
        self.assertEqual(out["status"], "PROPOSED")
        self.assertEqual(len(ads.requests), 1)

    def test_demand_gen_asks_each_ad_after_its_ad_group(self):
        from tests.test_launch_demand_gen import _group
        from tests.test_launch_demand_gen import _tree as demand_gen_tree

        group = _group()
        group["ads"] = [{}]
        out = _call(LaunchAds(), campaign_type="DEMAND_GEN", tree=demand_gen_tree(None, group))
        self.assertEqual(out["status"], "NEEDS_ANSWERS")
        self.assertEqual((out["for"], out["kind"]), ("ad_groups[0].ads[0]", "demand_gen_ad"))
        self.assertEqual(out["next_questions"][0]["key"], "kind")

    def test_wrong_child_key_is_named_before_any_question(self):
        with self.assertRaises(ValueError) as caught:
            _call(LaunchAds(), campaign_type="PERFORMANCE_MAX", tree={"campaign": {}, "ad_groups": [{}]})
        self.assertIn("asset_groups", str(caught.exception))

    def test_performance_max_previews(self):
        from tests.test_launch_performance_max import _tree as pmax_tree

        ads = LaunchAds()
        out = _call(ads, campaign_type="PERFORMANCE_MAX", tree=pmax_tree())
        self.assertEqual(out["status"], "PROPOSED")
        self.assertEqual(len(ads.requests), 1)

    def test_shopping_previews(self):
        from tests.test_launch_shopping import _tree as shopping_tree

        ads = LaunchAds()
        out = _call(ads, campaign_type="SHOPPING", tree=shopping_tree())
        self.assertEqual(out["status"], "PROPOSED")
        self.assertEqual(len(ads.requests), 1)

    def test_shopping_ad_group_cap_comes_before_any_question(self):
        ads = LaunchAds()
        with self.assertRaises(ValueError) as caught:
            _call(ads, campaign_type="SHOPPING", tree={"campaign": {}, "ad_groups": [{}, {}, {}]})
        self.assertIn("at most 2 ad groups in one request (3 given)", str(caught.exception))
        self.assertEqual(ads.requests, [])

    def test_performance_max_asset_group_cap_comes_before_any_question(self):
        ads = LaunchAds()
        with self.assertRaises(ValueError) as caught:
            _call(ads, campaign_type="PERFORMANCE_MAX", tree={"campaign": {}, "asset_groups": [{}, {}]})
        self.assertIn("A new Performance Max campaign takes exactly one asset group (2 given)", str(caught.exception))
        self.assertEqual(ads.requests, [])

    def test_preview_change_lines_carry_their_part_of_the_tree(self):
        out = _call(LaunchAds(), tree=_tree())
        refs = {line.get("ref") for line in out["change_items"]}
        self.assertIn("campaign", refs)
        self.assertIn("ad_groups[0]", refs)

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
        from google.ads.googleads.v26.errors.types.errors import (
            ErrorDetails,
            PolicyViolationDetails,
        )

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

    def test_an_exemption_can_name_its_item_by_its_place_in_the_tree(self):
        """A temporary key shifts when anything before it leaves the tree; the place (``ref``) is the caller's own."""
        tree = _tree()
        tree["ad_groups"][0]["keywords"].append({"text": "trail shoes", "match_type": "EXACT"})
        ads = LaunchAds()
        exempt = [{"ref": "ad_groups[0].keywords[1]", "policy_name": "TRADEMARKS", "violating_text": "trail"}]
        _call(ads, tree=tree, exempt_policy_keys=exempt)
        exempted = [body for op in ads.requests[0]["mutate_operations"] for body in op.values()
                    if body.get("exempt_policy_violation_keys")]
        self.assertEqual([body["create"]["keyword"]["text"] for body in exempted], ["trail shoes"])
        tree["ad_groups"][0]["negative_keywords"] = [{"text": "cheap", "match_type": "BROAD"},
                                                     {"text": "free", "match_type": "BROAD"}]  # both on the group's ref
        for ref, words in (("ad_groups[0]", "names 2 or more"), ("ad_groups[3].keywords[0]", "names no ad or keyword")):
            with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, words):
                _call(LaunchAds(), tree=tree, exempt_policy_keys=[{"ref": ref, "policy_name": "X"}])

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


class FeedAds(LaunchAds):
    """A feed whose columns hold ``feed`` (column -> values; brand Acme only by default); ``fail`` makes reading it raise."""

    def __init__(self, fail=False, feed=None, **kw):
        super().__init__(**kw)
        self.fail, self.feed = fail, feed or {"brand": ["Acme"]}

    def search(self, customer_id, query):
        if "shopping_product" not in query:
            return super().search(customer_id, query)
        self.queries.append(query)
        if self.fail:
            raise RuntimeError("feed read refused")
        column = query.split("SELECT shopping_product.")[1].split(" FROM")[0]
        return [SimpleNamespace(shopping_product=SimpleNamespace(**{column: v})) for v in self.feed.get(column, [])]


class NoMatchWarningTests(unittest.TestCase):
    NO_MATCH = "matches no product in the feed (check its spelling and capitals)"

    def _shopping(self, ads, **kw):
        from tests.test_launch_shopping import BRANDS, _group, _tree as shopping_tree

        return _call(ads, campaign_type="SHOPPING", tree=shopping_tree(None, _group(product_groups=BRANDS)), **kw)

    def _flagged(self, out):
        # a warning rides on every change line of its item: one entry per item
        return {i["primary_key_readable"]: i["warnings"] for i in out["change_items"]
                if self.NO_MATCH in " ".join(i["warnings"])}

    def test_an_unknown_brand_is_warned_on_its_own_item_and_the_launch_stays_proposed(self):
        out = self._shopping(FeedAds())
        self.assertEqual(out["status"], "PROPOSED")
        flagged = self._flagged(out)
        self.assertEqual(list(flagged), ["product group brand 'Zeta'"])

    def test_a_feed_with_every_value_is_not_warned(self):
        from tests.test_launch_shopping import _group, _tree as shopping_tree

        tree = shopping_tree(None, _group(product_groups={"dimension": "brand", "children": [{"value": "Acme", "bid": 1.5},
                                                                                           {"value": None}]}))
        out = _call(FeedAds(), campaign_type="SHOPPING", tree=tree)
        self.assertEqual(self._flagged(out), {})

    def test_the_check_runs_once_per_preview_and_not_on_apply(self):
        ads = FeedAds()
        preview = self._shopping(ads)
        def feed_reads():
            return len([q for q in ads.queries if "shopping_product" in q])

        self.assertEqual(feed_reads(), 1)
        applied = self._shopping(ads, validate_only=False, checksum=preview["checksum"])
        self.assertEqual(feed_reads(), 1)
        self.assertNotEqual(applied["status"], "STALE")

    def test_an_unreadable_feed_is_one_warning_on_the_tree_never_a_refusal(self):
        out = self._shopping(FeedAds(fail=True))
        self.assertEqual(out["status"], "PROPOSED")
        flagged = {i["item_key"] for i in out["change_items"] if any("couldn't be checked" in w for w in i["warnings"])}
        self.assertEqual(len(flagged), 1)

    def test_performance_max_retail_filters_are_checked(self):
        from tests.test_launch_performance_max import _campaign, _group, _tree as pmax_tree

        tree = pmax_tree(_campaign(retail=True, merchant_id="123456"),
                         _group(listing_filters={"dimension": "brand", "children": [{"value": "Acme"}, {"value": "Ghost"}, {"value": None}]}))
        out = _call(FeedAds(), campaign_type="PERFORMANCE_MAX", tree=tree)
        self.assertEqual(list(self._flagged(out)), ["product filter brand 'Ghost'"])

    def test_a_label_value_present_under_one_index_is_warned_only_under_the_other(self):
        from tests.test_launch_shopping import _group, _tree as shopping_tree

        labels = {"dimension": "custom_label", "children": [
            {"value": "sale", "index": "INDEX0"}, {"value": "sale", "index": "INDEX2"}, {"value": None, "index": "INDEX0"}]}
        out = _call(FeedAds(feed={"custom_attribute0": ["sale"]}), campaign_type="SHOPPING",
                    tree=shopping_tree(None, _group(product_groups=labels)))
        self.assertEqual(len(self._flagged(out)), 1)

    def test_demand_gen_trees_are_checked_only_with_a_product_feed(self):
        from tests.test_launch_demand_gen import _campaign, _group, _tree as dg_tree

        groups = {"dimension": "brand", "children": [{"value": "Acme"}, {"value": "Ghost"}, {"value": None}]}
        with_feed = dg_tree(_campaign(product_feed=True, merchant_id="123456"), _group(product_groups=groups))
        out = _call(FeedAds(), campaign_type="DEMAND_GEN", tree=with_feed)
        self.assertEqual(list(self._flagged(out)), ["product group brand 'Ghost'"])
        ads = FeedAds()
        out = _call(ads, campaign_type="DEMAND_GEN", tree=dg_tree(_campaign(product_feed=False), _group()))
        self.assertEqual(self._flagged(out), {})
        self.assertFalse([q for q in ads.queries if "shopping_product" in q])


class EmptyFeedWarningTests(unittest.TestCase):
    """A tree that is absent or All products is checked once per launch for any product in the feed (and label)."""

    EMPTY = "the feed has no products under this label, so nothing will serve"

    def _warned(self, out, text=None):
        return [i for i in out["change_items"] if (text or self.EMPTY) in " ".join(i["warnings"])]

    def _shopping(self, ads, *groups):
        from tests.test_launch_shopping import _campaign, _group, _tree as shopping_tree

        return _call(ads, campaign_type="SHOPPING",
                     tree=shopping_tree(_campaign(feed_label="US"), *(groups or [_group(product_groups=None)])))

    def test_shopping_all_products_on_an_empty_feed_is_warned_on_the_tree_root(self):
        ads = FeedAds(feed={})
        out = self._shopping(ads)
        self.assertEqual(out["status"], "PROPOSED")
        warned = self._warned(out)
        self.assertEqual({i["primary_key_readable"] for i in warned}, {"product group all products"})
        query = next(q for q in ads.queries if "shopping_product" in q)
        self.assertIn("SELECT shopping_product.item_id FROM shopping_product", query)
        self.assertIn("shopping_product.merchant_center_id = 123456", query)
        self.assertIn("shopping_product.feed_label = 'US'", query)
        self.assertIn("LIMIT 1", query)

    def test_a_feed_with_products_is_not_warned_and_is_read_once_per_launch(self):
        from tests.test_launch_shopping import _group

        ads = FeedAds(feed={"item_id": ["sku-1"]})
        out = self._shopping(ads, _group(product_groups=None), _group(name="Two", product_groups=None))
        self.assertEqual(self._warned(out), [])
        self.assertEqual(len([q for q in ads.queries if "shopping_product" in q]), 1)

    def test_an_unreadable_feed_is_the_couldnt_be_checked_warning(self):
        out = self._shopping(FeedAds(fail=True))
        self.assertEqual(out["status"], "PROPOSED")
        self.assertTrue(self._warned(out, "couldn't be checked"))
        self.assertEqual(self._warned(out), [])

    def test_performance_max_feed_only_asset_group_on_an_empty_feed(self):
        from tests.test_launch_performance_max import _campaign
        from tests.test_launch_tree import _skipping_the_rest

        campaign = _campaign(retail=True, merchant_id="123456", feed_label="US", business_name=None, logos=None)
        group = _skipping_the_rest("pmax_asset_group", {"name": "Feed", "more_settings_seen": True})
        out = _call(FeedAds(feed={}), campaign_type="PERFORMANCE_MAX", tree={"campaign": campaign, "asset_groups": [group]})
        self.assertEqual(out["status"], "PROPOSED")
        warned = self._warned(out)
        self.assertEqual(len({i["item_key"] for i in warned}), 1)
        self.assertTrue(all(i["entity_readable"] != "Asset group" for i in warned))

    def test_demand_gen_product_ad_without_a_tree_on_an_empty_feed(self):
        from tests.test_launch_demand_gen import _ad, _campaign, _group, _tree as dg_tree

        product = _ad(kind="PRODUCT", headline="Running shoes", description="All sizes in stock.", final_urls=None,
                      headlines=None, descriptions=None, landscape_images=None)
        tree = dg_tree(_campaign(product_feed=True, merchant_id="123456", feed_label="US"), _group(product))
        out = _call(FeedAds(feed={}), campaign_type="DEMAND_GEN", tree=tree)
        self.assertEqual(out["status"], "PROPOSED")
        self.assertEqual(len({i["item_key"] for i in self._warned(out)}), 1)

    def test_a_tree_with_values_is_left_to_the_value_check(self):
        from tests.test_launch_shopping import BRANDS, _group

        ads = FeedAds(feed={"brand": ["Acme"]})
        self._shopping(ads, _group(product_groups=BRANDS))
        self.assertFalse([q for q in ads.queries if "shopping_product.item_id" in q])


class ExistingCampaignFeedTests(unittest.TestCase):
    """Adding to a campaign that exists checks the feed in that campaign's own Shopping setting."""

    def _ads(self, ads_cls=FeedAds, **kw):
        ads = ads_cls(**kw)
        ads.state[f"customers/{CID}/campaigns/111"] = ("campaign", {
            "status": "ENABLED", "shopping_setting.merchant_id": 123456, "shopping_setting.feed_label": "US"})
        return ads

    def test_adding_to_existing_shopping_campaign_warns_on_no_match(self):
        from tests.test_launch_shopping import BRANDS, _group

        ads = self._ads()
        out = _call(ads, campaign_type="SHOPPING", tree={"campaign_id": "111", "ad_groups": [_group(product_groups=BRANDS)]})
        self.assertEqual(out["status"], "PROPOSED")
        flagged = sorted({i["primary_key_readable"] for i in out["change_items"] if NoMatchWarningTests.NO_MATCH in " ".join(i["warnings"])})
        self.assertEqual(flagged, ["product group brand 'Zeta'"])
        self.assertIn("shopping_product.feed_label = 'US'", next(q for q in ads.queries if "shopping_product" in q))

    def test_adding_to_existing_pmax_retail_warns_on_empty_feed(self):
        from tests.test_launch_performance_max import _group

        group = _group(listing_filters={"dimension": "brand", "children": [{"value": None}]})
        out = _call(self._ads(feed={}), campaign_type="PERFORMANCE_MAX", tree={"campaign_id": "111", "asset_groups": [group]})
        self.assertEqual(out["status"], "PROPOSED")
        self.assertTrue([i for i in out["change_items"] if EmptyFeedWarningTests.EMPTY in " ".join(i["warnings"])])

    def test_failed_feed_read_warns_not_refuses(self):
        from tests.test_launch_shopping import BRANDS, _group

        class FailingSetting(FeedAds):
            def search(self, customer_id, query):
                if "shopping_setting" in query:
                    raise RuntimeError("read refused")
                return super().search(customer_id, query)

        out = _call(self._ads(FailingSetting), campaign_type="SHOPPING",
                    tree={"campaign_id": "111", "ad_groups": [_group(product_groups=BRANDS)]})
        self.assertEqual(out["status"], "PROPOSED")
        warnings = [w for i in out["change_items"] for w in i["warnings"]]
        self.assertIn("Couldn't check the campaign's products.", warnings)

    def test_existing_shopping_campaign_without_a_merchant_id_warns(self):
        from tests.test_launch_shopping import _group

        ads = FeedAds()
        ads.state[f"customers/{CID}/campaigns/111"] = ("campaign", {"status": "ENABLED"})
        out = _call(ads, campaign_type="SHOPPING", tree={"campaign_id": "111", "ad_groups": [_group()]})
        self.assertEqual(out["status"], "PROPOSED")
        self.assertIn("Couldn't check the campaign's products.", [w for i in out["change_items"] for w in i["warnings"]])

    def test_preview_reads_the_existing_campaign_once(self):
        from tests.test_launch_shopping import _group

        ads = self._ads()
        _call(ads, campaign_type="SHOPPING", tree={"campaign_id": "111", "ad_groups": [_group()]})
        self.assertEqual(len([q for q in ads.queries if "shopping_setting" in q]), 1)

    def _warnings(self, out):
        return [w for i in out["change_items"] for w in i["warnings"]]

    def test_search_into_an_existing_campaign_is_never_warned_about_products(self):
        class Failing(FeedAds):
            def search(self, customer_id, query):
                if "shopping_setting" in query:
                    raise RuntimeError("read refused")
                return super().search(customer_id, query)

        for ads in (self._ads(), self._ads(Failing)):
            ads.state[f"customers/{CID}/campaigns/111"][1].pop("shopping_setting.merchant_id", None)
            out = _call(ads, tree={"campaign_id": "111", "ad_groups": _tree()["ad_groups"]})
            self.assertNotIn("Couldn't check the campaign's products.", self._warnings(out))

    def test_existing_pmax_campaign_without_a_merchant_id_warns(self):
        from tests.test_launch_performance_max import _group

        ads = FeedAds()
        ads.state[f"customers/{CID}/campaigns/111"] = ("campaign", {"status": "ENABLED"})
        out = _call(ads, campaign_type="PERFORMANCE_MAX", tree={"campaign_id": "111", "asset_groups": [_group()]})
        self.assertIn("Couldn't check the campaign's products.", self._warnings(out))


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
            _call(LaunchAds(), tree=_tree(budget_amount=_limits.max_amount_micros("USD") / 1_000_000 + 1))


class PartRefusalTests(unittest.TestCase):
    """A part of the tree that breaks a rule comes back as a REFUSED item with its place in the tree (the shape of
    Google's own preview refusals), and the other parts are still checked; nothing is sent to Google."""

    def _refs(self, out):
        self.assertEqual(out["status"], "REFUSED")
        return {r["ref"]: r["reason"] for r in out["refusals"]}

    def test_performance_max_asset_group_short_of_a_headline(self):
        from tests.test_launch_performance_max import _group

        ads = LaunchAds()
        ads.state[f"customers/{CID}/campaigns/111"] = ("campaign", {"status": "PAUSED"})
        tree = {"campaign_id": "111", "asset_groups": [_group(), _group(name="Two", headlines=["One", "Two"])]}
        refs = self._refs(_call(ads, campaign_type="PERFORMANCE_MAX", tree=tree))
        self.assertEqual(list(refs), ["asset_groups[1]"])
        self.assertIn("headlines: 2 of at least 3", refs["asset_groups[1]"])
        self.assertEqual(ads.requests, [])

    def test_every_refused_part_is_named(self):
        from tests.test_launch_performance_max import _group

        ads = LaunchAds()
        ads.state[f"customers/{CID}/campaigns/111"] = ("campaign", {"status": "PAUSED"})
        tree = {"campaign_id": "111", "asset_groups": [_group(headlines=["One"]), _group(), _group(path2="x")]}
        refs = self._refs(_call(ads, campaign_type="PERFORMANCE_MAX", tree=tree))
        self.assertEqual(list(refs), ["asset_groups[0]", "asset_groups[2]"])
        self.assertIn("path 2 needs path 1", refs["asset_groups[2]"])

    def test_demand_gen_ad_short_of_an_image(self):
        from tests.test_launch_demand_gen import _ad, _group
        from tests.test_launch_demand_gen import _tree as demand_gen_tree

        ads = LaunchAds()
        tree = demand_gen_tree(None, _group(_ad(), _ad(landscape_images=None)))
        refs = self._refs(_call(ads, campaign_type="DEMAND_GEN", tree=tree))
        self.assertEqual(list(refs), ["ad_groups[0].ads[1]"])
        self.assertIn("an image ad needs a landscape or square image", refs["ad_groups[0].ads[1]"])
        self.assertEqual(ads.requests, [])

    def test_shopping_product_groups_without_everything_else(self):
        from tests.test_launch_shopping import _group
        from tests.test_launch_shopping import _tree as shopping_tree

        groups = {"dimension": "brand", "children": [{"value": "Acme", "bid": 1.5}]}
        ads = LaunchAds()
        refs = self._refs(_call(ads, campaign_type="SHOPPING", tree=shopping_tree(None, _group(product_groups=groups))))
        self.assertEqual(list(refs), ["ad_groups[0].product_groups"])
        self.assertIn("'Everything else'", refs["ad_groups[0].product_groups"])
        self.assertEqual(ads.requests, [])

    def test_a_campaign_refusal_refuses_the_launch(self):
        from tests.test_launch_shopping import _campaign
        from tests.test_launch_shopping import _tree as shopping_tree

        ads = LaunchAds()
        refs = self._refs(_call(ads, campaign_type="SHOPPING", tree=shopping_tree(_campaign(campaign_priority="7"))))
        self.assertEqual(refs, {"campaign": "Campaign priority is 0 (Low), 1 (Medium) or 2 (High)."})
        self.assertEqual(ads.requests, [])

    def test_search_ad_group_refused_on_its_own(self):
        tree = _tree()
        tree["ad_groups"].append({**tree["ad_groups"][0], "name": "Two", "keywords": [{"text": "x", "match_type": "NONE"}]})
        refs = self._refs(_call(LaunchAds(), tree=tree))
        self.assertEqual(list(refs), ["ad_groups[1]"])

    def test_the_answer_has_googles_refusal_shape(self):
        from tests.test_launch_demand_gen import _ad, _group
        from tests.test_launch_demand_gen import _tree as demand_gen_tree

        out = _call(LaunchAds(), campaign_type="DEMAND_GEN", tree=demand_gen_tree(None, _group(_ad(landscape_images=None))))
        self.assertEqual(set(out), {"status", "customer_id", "refusals", "message"})
        self.assertEqual(set(out["refusals"][0]), {"index", "item_key", "name", "reason", "policy", "ref", "source"})
        self.assertEqual(out["refusals"][0]["source"], "connector")

    def test_a_group_that_is_not_an_object_is_refused_in_words(self):
        from tests import test_launch_demand_gen, test_launch_performance_max, test_launch_shopping

        ads = LaunchAds()
        ads.state[f"customers/{CID}/campaigns/111"] = ("campaign", {"status": "PAUSED"})
        cases = {
            "SEARCH": ("ad_groups", _tree()["ad_groups"][0], "Ad group"),
            "SHOPPING": ("ad_groups", test_launch_shopping._group(), "Ad group"),
            "DEMAND_GEN": ("ad_groups", test_launch_demand_gen._group(), "Ad group"),
            "PERFORMANCE_MAX": ("asset_groups", test_launch_performance_max._group(), "Asset group"),
        }
        for campaign_type, (key, good, word) in cases.items():
            with self.subTest(campaign_type):
                out = _call(ads, campaign_type=campaign_type, tree={"campaign_id": "111", key: [good, "Runners"]})
                self.assertEqual(self._refs(out), {f"{key}[1]": f"{word} 2 must be an object holding its answers."})
        self.assertEqual(ads.requests, [])

    def test_a_new_performance_max_campaign_with_a_group_that_is_not_an_object(self):
        from tests import test_launch_performance_max as pmax

        out = _call(LaunchAds(), campaign_type="PERFORMANCE_MAX", tree={**pmax._tree(), "asset_groups": ["Sale"]})
        self.assertEqual(self._refs(out), {"asset_groups[0]": "Asset group 1 must be an object holding its answers."})

    def test_campaign_answers_that_are_not_an_object_are_refused_in_words(self):
        with self.assertRaisesRegex(ValueError, "^Give the campaign's answers"):
            _call(LaunchAds(), tree={**_tree(), "campaign": "Summer sale"})

    def test_googles_preview_refusals_carry_no_source(self):
        out = _call(LaunchAds(refuse=_google_refusal(("Too long.", 5, None, None))), tree=_tree())
        self.assertEqual(out["status"], "REFUSED")
        self.assertEqual(out["refusals"][0]["reason"], "Too long.")
        self.assertNotIn("source", out["refusals"][0])

    def test_an_apply_of_a_tree_that_breaks_a_rule_sends_nothing(self):
        from tests.test_launch_demand_gen import _ad, _group
        from tests.test_launch_demand_gen import _tree as demand_gen_tree

        ads = LaunchAds()
        tree = demand_gen_tree(None, _group(_ad(landscape_images=None)))
        out = _call(ads, campaign_type="DEMAND_GEN", tree=tree, validate_only=False, checksum="abc123")
        self.assertEqual(out["status"], "REFUSED")
        self.assertEqual([r["ref"] for r in out["refusals"]], ["ad_groups[0].ads[0]"])
        self.assertEqual(ads.requests, [])


class ToolSchemaTests(unittest.TestCase):
    def test_tool_schema_describes_the_tree(self):
        self.assertEqual(tool.TOOL.input_schema["properties"]["tree"]["type"], "object")
        self.assertNotIn("properties", tool.TOOL.input_schema["properties"]["tree"])
        self.assertEqual(tool.TOOL.input_schema["properties"]["campaign_type"]["enum"],
                         ["SEARCH", "PERFORMANCE_MAX", "SHOPPING", "DEMAND_GEN"])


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


class FailureModeTests(unittest.TestCase):
    """From the security and failure-mode review: what happens after the launch is sent must never lose its answer."""

    def _apply(self, ads, tree=None):
        tree = tree or _tree()
        preview = _call(ads, tree=tree)
        return _call(ads, tree=tree, validate_only=False, checksum=preview["checksum"])

    def test_a_failed_pause_check_read_keeps_the_launch_answer(self):
        from unittest import mock

        ads = LaunchAds()
        preview = _call(ads, tree=_tree())
        with mock.patch.object(tool._area, "current", side_effect=RuntimeError("UNAVAILABLE")):
            out = _call(ads, tree=_tree(), validate_only=False, checksum=preview["checksum"])
        self.assertEqual(out["status"], "APPLIED", out)
        campaign = next(r for r in out["results"] if "/campaigns/" in r["item_key"] and "~" not in r["item_key"])
        self.assertTrue(campaign["id"])
        self.assertIn("could not confirm", campaign["pause_check"])

    def test_a_failed_re_pause_says_the_campaign_may_be_live(self):
        ads = LaunchAds(campaign_status="ENABLED")
        original = ads.mutate

        def mutate(request):
            ops = request.get("mutate_operations") or []
            if len(ops) == 1 and "update" in ops[0].get("campaign_operation", {}):
                raise RuntimeError("UNAVAILABLE")
            return original(request)

        ads.mutate = mutate
        out = self._apply(ads)
        campaign = next(r for r in out["results"] if "/campaigns/" in r["item_key"] and "~" not in r["item_key"])
        self.assertEqual(campaign["outcome"], "unknown")
        self.assertIn("pause it in Google Ads", campaign["reason"])
        self.assertEqual(out["status"], "UNKNOWN")

    def test_a_re_paused_campaign_reads_as_created(self):
        out = self._apply(LaunchAds(campaign_status="ENABLED"))
        campaign = next(r for r in out["results"] if "/campaigns/" in r["item_key"] and "~" not in r["item_key"])
        self.assertEqual(campaign["outcome"], "applied")
        self.assertTrue(campaign["status_corrected"])

    def test_a_refused_launch_runs_no_pause_checks(self):
        from unittest import mock

        refusal = _google_refusal(("Too long.", 5, None, None))
        ads = LaunchAds(raise_on_commit=refusal)
        preview = _call(ads, tree=_tree())
        with mock.patch.object(tool._area, "current", wraps=tool._area.current) as current:
            out = _call(ads, tree=_tree(), validate_only=False, checksum=preview["checksum"])
        self.assertEqual(out["status"], "NOT_APPLIED", out)
        self.assertEqual(current.call_count, 0)

    def test_a_transient_google_error_at_apply_is_unknown_not_refused(self):
        from google.ads.googleads.v26.errors.types.errors import ErrorCode
        from google.ads.googleads.v26.errors.types.internal_error import (
            InternalErrorEnum,
        )

        code = ErrorCode(internal_error=InternalErrorEnum.InternalError.TRANSIENT_ERROR)
        out = self._apply(LaunchAds(raise_on_commit=_google_refusal(("Try again.", None, code, None))))
        self.assertEqual(out["status"], "UNKNOWN", out)

    def test_a_duplicate_name_after_unknown_says_to_look_first(self):
        from google_ads_mcp.tools import _errors

        self.assertIn("unknown", _errors.FIXES["DUPLICATE_CAMPAIGN_NAME"])

    def test_a_total_budget_is_not_compared_with_daily_budgets(self):
        ads = BudgetSanityTests()._ads(100_000_000)
        out = _call(ads, tree=_tree(budget_type="TOTAL", total_start_date="2099-01-01", total_end_date="2099-01-31",
                                    budget_amount=3000))
        self.assertEqual(out["status"], "PROPOSED", out)


class ServingKeyTests(unittest.TestCase):
    def test_a_name_shaped_like_an_id_is_never_read_as_one(self):
        from google_ads_mcp.tools import _engine

        self.assertIsNone(_engine._serving("customers/1/campaigns/1') AND campaign.id > 0 AND ('"))
        self.assertEqual(_engine._serving("customers/1/campaigns/12"), "campaign")
