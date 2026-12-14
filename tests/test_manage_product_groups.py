"""manage_product_groups: bids as before, and SPLIT / EXCLUDE / INCLUDE on Shopping product groups and Performance Max
product filters (read the tree, then remove and recreate in one request).

Run with: ``uv run python -m unittest tests.test_manage_product_groups``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace as NS

from google.ads.googleads.v26.resources.types.ad_group_criterion import AdGroupCriterion
from google.ads.googleads.v26.resources.types.asset_group_listing_group_filter import AssetGroupListingGroupFilter

from google_ads_mcp.tools import manage_product_groups
from tests.test_engine import CID, FakeAds, _client

AG = f"customers/{CID}/adGroups/7"
CAMPAIGN = f"customers/{CID}/campaigns/11"
GROUP = f"customers/{CID}/assetGroups/5"


def _crit(n: int) -> str:
    return f"customers/{CID}/adGroupCriteria/7~{n}"


def _filter(n: int) -> str:
    return f"customers/{CID}/assetGroupListingGroupFilters/5~{n}"


def _shopping_node(n, kind, parent=None, case=None, bid=0, negative=False, **extra):
    return AdGroupCriterion(resource_name=_crit(n), criterion_id=n, negative=negative, cpc_bid_micros=bid, **extra,
                            listing_group={"type_": kind, "parent_ad_group_criterion": _crit(parent) if parent else "",
                                           **({"case_value": case} if case is not None else {})})


def _pmax_node(n, kind, parent=None, case=None):
    return AssetGroupListingGroupFilter(resource_name=_filter(n), id=n, type_=kind, listing_source="SHOPPING",
                                        parent_listing_group_filter=_filter(parent) if parent else "",
                                        **({"case_value": case} if case is not None else {}))


def _brand_tree():
    """All products split by brand: Acme (bid 0.50) and everything else (bid 0.30)."""
    return [
        _shopping_node(1, "SUBDIVISION"),
        _shopping_node(2, "UNIT", 1, {"product_brand": {"value": "Acme"}}, bid=500_000),
        _shopping_node(3, "UNIT", 1, {"product_brand": {}}, bid=300_000),
    ]


class _TreeAds(FakeAds):
    """FakeAds that also answers the tree read: the ad group's listing groups, the asset group's filters."""

    def __init__(self, nodes=(), filters=(), strategy="MANUAL_CPC", pages=()):
        state = {
            AG: ("ad_group", {"campaign": CAMPAIGN, "name": "Rugs"}),
            CAMPAIGN: ("campaign", {"bidding_strategy_type": strategy}),
            **{n.resource_name: ("ad_group_criterion", {"status": "ENABLED", "negative": n.negative,
                                                        "display_name": "x"}) for n in nodes},
            **{f.resource_name: ("asset_group_listing_group_filter", {}) for f in filters},
        }
        super().__init__(state)
        self.nodes, self.filters, self.pages, self.tree_reads = list(nodes), list(filters), list(pages), 0

    def search(self, customer_id, query):
        if "ad_group_criterion.ad_group =" in query:
            self.tree_reads += 1
            return [NS(ad_group_criterion=n) for n in self.nodes]
        if "listing_source = 'WEBPAGE'" in query:
            return [NS(asset_group_listing_group_filter=f) for f in self.pages]
        if "asset_group_listing_group_filter.asset_group =" in query:
            self.tree_reads += 1
            return [NS(asset_group_listing_group_filter=f) for f in self.filters]
        return super().search(customer_id, query)


def _call(ads, **args):
    return json.loads(manage_product_groups.call(_client(ads), {"customer_id": CID, "_account_currency": "USD", **args})[0].text)


def _ops(ads):
    return ads.requests[0]["mutate_operations"]


class BidTests(unittest.TestCase):
    """Old bid-only calls behave exactly as before."""

    def test_old_bid_call_is_one_update_without_reading_the_tree(self):
        ads = _TreeAds(_brand_tree())
        out = _call(ads, items=[{"ad_group_id": "7", "criterion_id": "2", "cpc_bid": 0.6}])
        self.assertEqual(_ops(ads), [{"ad_group_criterion_operation": {
            "update": {"resource_name": _crit(2), "cpc_bid_micros": 600_000}, "update_mask": {"paths": ["cpc_bid_micros"]}}}])
        self.assertEqual(out["status"], "PROPOSED")
        self.assertEqual(ads.tree_reads, 0)

    def test_action_bid_is_the_same_call(self):
        ads = _TreeAds(_brand_tree())
        _call(ads, items=[{"ad_group_id": "7", "criterion_id": "2", "action": "BID", "cpc_bid": 0.6}])
        self.assertEqual(_ops(ads)[0]["ad_group_criterion_operation"]["update"]["cpc_bid_micros"], 600_000)

    def test_old_bid_call_applies_with_partial_failure_as_before(self):
        ads = _TreeAds(_brand_tree())
        args = {"items": [{"ad_group_id": "7", "criterion_id": "2", "cpc_bid": 0.6}]}
        proposal = _call(ads, **args)
        _call(ads, **args, validate_only=False, checksum=proposal["checksum"])
        self.assertTrue(ads.requests[-1]["partial_failure"])

    def test_a_bid_needs_cpc_bid(self):
        with self.assertRaisesRegex(ValueError, "cpc_bid"):
            _call(_TreeAds(_brand_tree()), items=[{"ad_group_id": "7", "criterion_id": "2"}])


class ShoppingStructureTests(unittest.TestCase):
    def test_split_builds_remove_subdivision_children_and_others_in_one_request(self):
        ads = _TreeAds(_brand_tree())
        out = _call(ads, items=[{"ad_group_id": "7", "criterion_id": "2", "action": "SPLIT",
                                 "split": {"dimension": "condition", "children": [{"value": "NEW", "bid": 0.9}]}}])
        self.assertEqual(out["status"], "PROPOSED")
        self.assertEqual(len(ads.requests), 1)
        ops = [op["ad_group_criterion_operation"] for op in _ops(ads)]
        self.assertEqual(ops[0], {"remove": _crit(2)})
        sub, new, others = (op["create"] for op in ops[1:])
        self.assertEqual(sub["listing_group"]["type"], "SUBDIVISION")
        self.assertEqual(sub["listing_group"]["parent_ad_group_criterion"], _crit(1))
        self.assertEqual(sub["listing_group"]["case_value"], {"product_brand": {"value": "Acme"}})
        self.assertTrue(sub["resource_name"].startswith(f"customers/{CID}/adGroupCriteria/7~-"))
        self.assertNotIn("cpc_bid_micros", sub)
        self.assertEqual(new["listing_group"]["parent_ad_group_criterion"], sub["resource_name"])
        self.assertEqual(new["listing_group"]["case_value"], {"product_condition": {"condition": "NEW"}})
        self.assertEqual(new["cpc_bid_micros"], 900_000)
        self.assertEqual(others["listing_group"]["case_value"], {"product_condition": {}})
        self.assertEqual(others["cpc_bid_micros"], 500_000)  # the split group's own bid

    def test_a_given_id_never_passes_a_new_group_off_as_an_existing_one(self):
        ads = _TreeAds(_brand_tree())
        _call(ads, items=[{"ad_group_id": "7", "criterion_id": "2", "action": "SPLIT",
                           "split": {"dimension": "condition", "children": [{"value": "NEW", "id": _crit(3)}]}}])
        self.assertEqual(len(_ops(ads)), 4)  # remove, subdivision, NEW, everything else

    def test_split_of_the_root_unit(self):
        ads = _TreeAds([_shopping_node(1, "UNIT", bid=400_000)])
        _call(ads, items=[{"ad_group_id": "7", "criterion_id": "1", "action": "SPLIT",
                           "split": {"dimension": "brand", "children": [{"value": "Acme"}]}}])
        ops = [op["ad_group_criterion_operation"] for op in _ops(ads)]
        self.assertEqual(ops[0], {"remove": _crit(1)})
        root = ops[1]["create"]
        self.assertEqual(root["listing_group"], {"type": "SUBDIVISION"})
        self.assertEqual([op["create"]["cpc_bid_micros"] for op in ops[2:]], [400_000, 400_000])

    def test_apply_is_all_or_nothing(self):
        ads = _TreeAds(_brand_tree())
        args = {"items": [{"ad_group_id": "7", "criterion_id": "3", "action": "EXCLUDE"}]}
        proposal = _call(ads, **args)
        _call(ads, **args, validate_only=False, checksum=proposal["checksum"])
        self.assertFalse(ads.requests[-1]["partial_failure"])

    def test_exclude_a_positive_unit_is_remove_plus_negative_create(self):
        ads = _TreeAds(_brand_tree())
        _call(ads, items=[{"ad_group_id": "7", "criterion_id": "3", "action": "EXCLUDE"}])
        ops = [op["ad_group_criterion_operation"] for op in _ops(ads)]
        self.assertEqual(ops[0], {"remove": _crit(3)})
        self.assertEqual(ops[1]["create"], {
            "ad_group": AG, "status": "ENABLED", "negative": True,
            "listing_group": {"type": "UNIT", "parent_ad_group_criterion": _crit(1), "case_value": {"product_brand": {}}}})
        self.assertEqual(len(ops), 2)

    def test_include_takes_a_bid_under_manual_cpc(self):
        nodes = _brand_tree()
        nodes[2] = _shopping_node(3, "UNIT", 1, {"product_brand": {}}, negative=True)
        ads = _TreeAds(nodes)
        _call(ads, items=[{"ad_group_id": "7", "criterion_id": "3", "action": "INCLUDE", "cpc_bid": 0.4}])
        ops = [op["ad_group_criterion_operation"] for op in _ops(ads)]
        self.assertEqual(ops[0], {"remove": _crit(3)})
        self.assertEqual(ops[1]["create"]["cpc_bid_micros"], 400_000)
        self.assertNotIn("negative", ops[1]["create"])

    def test_include_without_a_bid_under_manual_cpc_is_refused(self):
        nodes = _brand_tree()
        nodes[2] = _shopping_node(3, "UNIT", 1, {"product_brand": {}}, negative=True)
        with self.assertRaisesRegex(ValueError, r"Brand \(everything else\).*cpc_bid"):
            _call(_TreeAds(nodes), items=[{"ad_group_id": "7", "criterion_id": "3", "action": "INCLUDE"}])

    def test_refusals_name_the_node_by_its_path(self):
        cases = [
            ({"criterion_id": "1", "action": "EXCLUDE"}, "All products is split"),
            ({"criterion_id": "1", "action": "SPLIT", "split": {"dimension": "condition", "children": [{"value": "NEW"}]}},
             "All products is split"),
            ({"criterion_id": "2", "action": "INCLUDE", "cpc_bid": 0.4}, "Brand 'Acme' isn't excluded"),
        ]
        for extra, message in cases:
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, message):
                _call(_TreeAds(_brand_tree()), items=[{"ad_group_id": "7", **extra}])

    def test_excluding_the_root_is_refused(self):
        with self.assertRaisesRegex(ValueError, "All products can't be excluded"):
            _call(_TreeAds([_shopping_node(1, "UNIT", bid=400_000)]),
                  items=[{"ad_group_id": "7", "criterion_id": "1", "action": "EXCLUDE"}])

    def test_a_node_not_in_the_tree_is_named_by_its_id(self):
        with self.assertRaisesRegex(ValueError, "Product group 99 was not found in ad group 7"):
            _call(_TreeAds(_brand_tree()), items=[{"ad_group_id": "7", "criterion_id": "99", "action": "EXCLUDE"}])

    def test_split_bids_under_automated_bidding_are_refused(self):
        with self.assertRaisesRegex(ValueError, "Manual CPC"):
            _call(_TreeAds(_brand_tree(), strategy="MAXIMIZE_CONVERSION_VALUE"), items=[
                {"ad_group_id": "7", "criterion_id": "2", "action": "SPLIT",
                 "split": {"dimension": "condition", "children": [{"value": "NEW", "bid": 0.9}]}}])

    def test_split_under_automated_bidding_sends_no_bids(self):
        ads = _TreeAds(_brand_tree(), strategy="MAXIMIZE_CONVERSION_VALUE")
        _call(ads, items=[{"ad_group_id": "7", "criterion_id": "2", "action": "SPLIT",
                           "split": {"dimension": "condition", "children": [{"value": "NEW"}]}}])
        self.assertFalse(any("cpc_bid_micros" in op["ad_group_criterion_operation"].get("create", {}) for op in _ops(ads)))

    def test_the_same_node_twice_is_refused(self):
        with self.assertRaisesRegex(ValueError, "twice"):
            _call(_TreeAds(_brand_tree()), items=[{"ad_group_id": "7", "criterion_id": "3", "action": "EXCLUDE"},
                                                  {"ad_group_id": "7", "criterion_id": "3", "action": "BID", "cpc_bid": 1}])

    def test_more_than_two_ad_groups_restructured_is_refused(self):
        items = [{"ad_group_id": str(g), "criterion_id": "3", "action": "EXCLUDE"} for g in (7, 8, 9)]
        with self.assertRaisesRegex(ValueError, "at most 2 ad groups"):
            _call(_TreeAds(_brand_tree()), items=items)


URL_OPTIONS = {"final_url_suffix": "src=shop", "tracking_url_template": "{lpurl}?t=1",
               "url_custom_parameters": [{"key": "team", "value": "rugs"}]}


class CarryOverTests(unittest.TestCase):
    """A recreated group keeps what Google allows it: its status, and on a positive last group its URL options."""

    def _paused(self):
        nodes = _brand_tree()
        nodes[1] = _shopping_node(2, "UNIT", 1, {"product_brand": {"value": "Acme"}}, bid=500_000, status="PAUSED",
                                  **URL_OPTIONS)
        return nodes

    def test_split_of_a_paused_unit_with_url_options(self):
        ads = _TreeAds(self._paused())
        out = _call(ads, items=[{"ad_group_id": "7", "criterion_id": "2", "action": "SPLIT",
                                 "split": {"dimension": "condition", "children": [{"value": "NEW"}]}}])
        sub, new, others = (op["ad_group_criterion_operation"]["create"] for op in _ops(ads)[1:])
        self.assertEqual(sub["status"], "PAUSED")
        self.assertNotIn("final_url_suffix", sub)  # URL options serve on last groups
        for child in (new, others):
            self.assertEqual(child["status"], "PAUSED")
            self.assertEqual({k: child[k] for k in URL_OPTIONS}, URL_OPTIONS)
        lines = {(c["primary_key_readable"], c["field_readable"]): c["value_readable"] for c in out["change_items"]}
        self.assertEqual(lines[("product group brand 'Acme' > condition 'NEW'", "status")], "Paused")
        self.assertEqual(lines[("product group brand 'Acme' > condition 'NEW'", "final url suffix")], "src=shop")

    def test_a_child_keeps_what_the_person_set_on_it(self):
        ads = _TreeAds(self._paused())
        _call(ads, items=[{"ad_group_id": "7", "criterion_id": "2", "action": "SPLIT", "split": {
            "dimension": "condition", "children": [{"value": "NEW", "status": "ENABLED", "final_url_suffix": "src=new",
                                                 "custom_parameters": [{"key": "team", "value": "new"}]}]}}])
        new = _ops(ads)[2]["ad_group_criterion_operation"]["create"]
        self.assertEqual((new["status"], new["final_url_suffix"], new["tracking_url_template"], new["url_custom_parameters"]),
                         ("ENABLED", "src=new", "{lpurl}?t=1", [{"key": "team", "value": "new"}]))

    def test_old_url_keys_on_a_child_are_refused_naming_the_new_ones(self):
        for key in ("tracking_url_template", "url_custom_parameters"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, f"{key} are now tracking_template and "
                                                                           "custom_parameters"):
                _call(_TreeAds(_brand_tree()), items=[{"ad_group_id": "7", "criterion_id": "2", "action": "SPLIT", "split": {
                    "dimension": "condition", "children": [{"value": "NEW", key: "x"}]}}])

    def test_exclude_keeps_the_status_only(self):
        ads = _TreeAds(self._paused())
        _call(ads, items=[{"ad_group_id": "7", "criterion_id": "2", "action": "EXCLUDE"}])
        created = _ops(ads)[1]["ad_group_criterion_operation"]["create"]
        self.assertEqual(created["status"], "PAUSED")
        self.assertNotIn("final_url_suffix", created)


def _split_acme():
    """Brand tree with Acme split by condition: NEW (bid 0.90) and everything else (bid 0.50)."""
    return [
        _shopping_node(1, "SUBDIVISION"),
        _shopping_node(2, "SUBDIVISION", 1, {"product_brand": {"value": "Acme"}}),
        _shopping_node(3, "UNIT", 1, {"product_brand": {}}, bid=300_000),
        _shopping_node(4, "UNIT", 2, {"product_condition": {"condition": "NEW"}}, bid=900_000),
        _shopping_node(5, "UNIT", 2, {"product_condition": {}}, bid=500_000),
    ]


class UnsplitAndReplaceTests(unittest.TestCase):
    def test_unsplit(self):
        ads = _TreeAds(_split_acme())
        out = _call(ads, items=[{"ad_group_id": "7", "criterion_id": "2", "action": "UNSPLIT", "cpc_bid": 0.7}])
        self.assertEqual(len(ads.requests), 1)
        ops = [op["ad_group_criterion_operation"] for op in _ops(ads)]
        self.assertEqual([op.get("remove") for op in ops[:3]], [_crit(4), _crit(5), _crit(2)])  # children first
        self.assertEqual(len(ops), 4)
        unit = ops[3]["create"]
        self.assertEqual(unit["listing_group"], {"type": "UNIT", "parent_ad_group_criterion": _crit(1),
                                                 "case_value": {"product_brand": {"value": "Acme"}}})
        self.assertEqual(unit["cpc_bid_micros"], 700_000)
        self.assertEqual(out["status"], "PROPOSED")

    def test_unsplit_refusals(self):
        cases = [({"criterion_id": "4", "action": "UNSPLIT", "cpc_bid": 0.7}, "isn't split"),
                 ({"criterion_id": "2", "action": "UNSPLIT"}, "needs its bid; give cpc_bid")]
        for extra, message in cases:
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, message):
                _call(_TreeAds(_split_acme()), items=[{"ad_group_id": "7", **extra}])

    def test_unsplit_the_root_is_all_products(self):
        ads = _TreeAds(_brand_tree(), strategy="MAXIMIZE_CONVERSION_VALUE")
        _call(ads, items=[{"ad_group_id": "7", "criterion_id": "1", "action": "UNSPLIT"}])
        ops = [op["ad_group_criterion_operation"] for op in _ops(ads)]
        self.assertEqual([op.get("remove") for op in ops[:3]], [_crit(2), _crit(3), _crit(1)])
        self.assertEqual(ops[3]["create"], {"ad_group": AG, "status": "ENABLED", "listing_group": {"type": "UNIT"}})
        manual = _TreeAds(_brand_tree())  # Manual CPC: All products takes the bid given
        _call(manual, items=[{"ad_group_id": "7", "criterion_id": "1", "action": "UNSPLIT", "cpc_bid": 0.5}])
        self.assertEqual(_ops(manual)[3]["ad_group_criterion_operation"]["create"]["cpc_bid_micros"], 500_000)

    def test_replace_tree_one_request(self):
        ads = _TreeAds(_split_acme())
        out = _call(ads, items=[{"ad_group_id": "7", "action": "REPLACE_TREE", "tree": {
            "dimension": "condition", "children": [{"value": "NEW", "bid": 0.8, "final_url_suffix": "src=new"},
                                                   {"value": None, "bid": 0.4}]}}])
        self.assertEqual(len(ads.requests), 1)
        ops = [op["ad_group_criterion_operation"] for op in _ops(ads)]
        removes = [op["remove"] for op in ops if "remove" in op]
        self.assertEqual(removes, [_crit(4), _crit(5), _crit(2), _crit(3), _crit(1)])  # every child before its parent
        root, new, others = (op["create"] for op in ops[5:])
        self.assertEqual(root["listing_group"], {"type": "SUBDIVISION"})
        self.assertEqual((new["listing_group"]["case_value"], new["cpc_bid_micros"], new["final_url_suffix"]),
                         ({"product_condition": {"condition": "NEW"}}, 800_000, "src=new"))
        self.assertEqual(others["listing_group"]["parent_ad_group_criterion"], root["resource_name"])
        self.assertEqual(out["status"], "PROPOSED")
        apply = {"items": [{"ad_group_id": "7", "action": "REPLACE_TREE", "tree": None}]}
        ads = _TreeAds(_brand_tree(), strategy="MAXIMIZE_CONVERSION_VALUE")
        proposal = _call(ads, **apply)
        _call(ads, **apply, validate_only=False, checksum=proposal["checksum"])
        self.assertFalse(ads.requests[-1]["partial_failure"])  # all or nothing

    def test_replace_tree_of_a_performance_max_group(self):
        filters = [_pmax_node(1, "SUBDIVISION"), _pmax_node(2, "UNIT_INCLUDED", 1, {"product_brand": {"value": "Acme"}}),
                   _pmax_node(3, "UNIT_INCLUDED", 1, {"product_brand": {}})]
        ads = _TreeAds(filters=filters)
        _call(ads, items=[{"asset_group_id": "5", "action": "REPLACE_TREE", "tree": {
            "dimension": "brand", "children": [{"value": "Zed", "excluded": True}, {"value": None}]}}])
        ops = [op["asset_group_listing_group_filter_operation"] for op in _ops(ads)]
        self.assertEqual([op.get("remove") for op in ops[:3]], [_filter(2), _filter(3), _filter(1)])
        self.assertEqual([op["create"]["type"] for op in ops[3:]], ["SUBDIVISION", "UNIT_EXCLUDED", "UNIT_INCLUDED"])

    def test_page_filters_replace_in_one_request_with_lines_in_words(self):
        old = AssetGroupListingGroupFilter(resource_name=_filter(9), id=9, type_="UNIT_INCLUDED", listing_source="WEBPAGE",
                                           case_value={"webpage": {"conditions": [{"url_contains": "/old"}]}})
        ads = _TreeAds(pages=[old])
        ads.state[_filter(9)] = ("asset_group_listing_group_filter", {})
        out = _call(ads, items=[{"asset_group_id": "5", "action": "REPLACE_TREE",
                                 "tree": {"pages": [{"url_contains": ["/sale", "summer"]}]}}])
        ops = [op["asset_group_listing_group_filter_operation"] for op in _ops(ads)]
        self.assertEqual(ops[0], {"remove": _filter(9)})
        self.assertEqual(ops[1]["create"], {
            "asset_group": GROUP, "type": "UNIT_INCLUDED", "listing_source": "WEBPAGE",
            "case_value": {"webpage": {"conditions": [{"url_contains": "/sale"}, {"url_contains": "summer"}]}}})
        lines = [(c["operation"], c["primary_key_readable"], c["value_readable"]) for c in out["change_items"]]
        self.assertIn(("REMOVE", 'Page filter: pages whose URL contains "/old"', "removed"), lines)
        self.assertIn(("CREATE", 'Page filter: pages whose URL contains "/sale" and "summer"',
                       'pages whose URL contains "/sale" and "summer"'), lines)
        with self.assertRaisesRegex(ValueError, "one kind"):
            _call(_TreeAds(), items=[{"asset_group_id": "5", "action": "REPLACE_TREE",
                                      "tree": {"pages": [{"url_contains": "/sale"}, {"labels": ["summer"]}]}}])

    def test_replace_tree_goes_alone_and_is_checked_as_at_launch(self):
        with self.assertRaisesRegex(ValueError, "alone"):
            _call(_TreeAds(_brand_tree()), items=[{"ad_group_id": "7", "action": "REPLACE_TREE", "tree": None},
                                                  {"ad_group_id": "7", "criterion_id": "3", "action": "EXCLUDE"}])
        with self.assertRaisesRegex(ValueError, "Everything else"):
            _call(_TreeAds(_brand_tree()), items=[{"ad_group_id": "7", "action": "REPLACE_TREE", "tree": {
                "dimension": "brand", "children": [{"value": "Acme", "bid": 1}]}}])


class SameBranchTests(unittest.TestCase):
    """Two changes on one branch in a call are refused in words (an UNSPLIT removes what is under it)."""

    def test_unsplit_of_a_group_and_of_its_ancestor_is_refused(self):
        ads = _TreeAds(_split_acme())
        with self.assertRaisesRegex(ValueError, r"'Acme' > condition 'NEW' is under brand 'Acme', which this call also "
                                                r"changes"):
            _call(ads, items=[{"ad_group_id": "7", "criterion_id": "4", "action": "EXCLUDE"},
                              {"ad_group_id": "7", "criterion_id": "2", "action": "UNSPLIT", "cpc_bid": 0.7}])
        with self.assertRaisesRegex(ValueError, r"Brand 'Acme' is under all products, which this call also changes"):
            _call(ads, items=[{"ad_group_id": "7", "criterion_id": "2", "action": "UNSPLIT", "cpc_bid": 0.7},
                              {"ad_group_id": "7", "criterion_id": "1", "action": "UNSPLIT", "cpc_bid": 0.7}])
        self.assertEqual(ads.requests, [])

    def test_split_of_a_child_then_unsplit_of_its_parent_is_refused_not_a_crash(self):
        with self.assertRaisesRegex(ValueError, "under brand 'Acme'"):
            _call(_TreeAds(_split_acme()), items=[
                {"ad_group_id": "7", "criterion_id": "4", "action": "SPLIT",
                 "split": {"dimension": "brand", "children": [{"value": "Zed"}]}},
                {"ad_group_id": "7", "criterion_id": "2", "action": "UNSPLIT", "cpc_bid": 0.7}])

    def test_a_bid_under_a_group_being_rebuilt_is_refused(self):
        with self.assertRaisesRegex(ValueError, "under brand 'Acme'"):
            _call(_TreeAds(_split_acme()), items=[
                {"ad_group_id": "7", "criterion_id": "4", "cpc_bid": 0.4},
                {"ad_group_id": "7", "criterion_id": "2", "action": "UNSPLIT", "cpc_bid": 0.7}])
        with self.assertRaisesRegex(ValueError, "replaces the whole tree"):
            _call(_TreeAds(_split_acme()), items=[
                {"ad_group_id": "7", "criterion_id": "4", "cpc_bid": 0.4},
                {"ad_group_id": "7", "action": "REPLACE_TREE", "tree": None}])

    def test_changes_on_separate_branches_go_together(self):
        ads = _TreeAds(_split_acme())
        _call(ads, items=[{"ad_group_id": "7", "criterion_id": "4", "action": "EXCLUDE"},
                          {"ad_group_id": "7", "criterion_id": "3", "action": "EXCLUDE"}])
        self.assertEqual(len(ads.requests), 1)


class StaleTests(unittest.TestCase):
    def test_a_tree_changed_between_preview_and_confirm_is_stale(self):
        args = {"items": [{"ad_group_id": "7", "criterion_id": "2", "action": "SPLIT",
                           "split": {"dimension": "condition", "children": [{"value": "NEW"}]}}]}
        for changed in (
            [_shopping_node(1, "SUBDIVISION"), _shopping_node(3, "UNIT", 1, {"product_brand": {}}, bid=300_000)],  # removed
            [*_brand_tree(), _shopping_node(4, "UNIT", 2, {"product_condition": {"condition": "NEW"}}),  # split since
             _shopping_node(5, "UNIT", 2, {"product_condition": {}})],
        ):
            with self.subTest(nodes=len(changed)):
                ads = _TreeAds(_brand_tree())
                proposal = _call(ads, **args)
                ads.nodes = changed
                if len(changed) > 3:
                    ads.nodes[1] = _shopping_node(2, "SUBDIVISION", 1, {"product_brand": {"value": "Acme"}})
                out = _call(ads, **args, validate_only=False, checksum=proposal["checksum"])
                self.assertEqual(out["status"], "STALE")
                self.assertEqual(len(ads.requests), 1)  # only the preview reached Google

    def test_stale_on_confirm_says_why(self):
        args = {"items": [{"ad_group_id": "7", "criterion_id": "2", "action": "EXCLUDE"}]}
        ads = _TreeAds(_brand_tree())
        proposal = _call(ads, **args)
        ads.nodes = [_shopping_node(1, "SUBDIVISION"), _shopping_node(3, "UNIT", 1, {"product_brand": {}}, bid=300_000)]
        out = _call(ads, **args, validate_only=False, checksum=proposal["checksum"])
        self.assertEqual(out["status"], "STALE")
        self.assertRegex(out["message"], r"^The items changed in Google Ads since the preview .*: .*2 was not found")

    def test_a_bad_preview_still_raises(self):
        with self.assertRaisesRegex(ValueError, "was not found"):
            _call(_TreeAds(_brand_tree()), items=[{"ad_group_id": "7", "criterion_id": "99", "action": "EXCLUDE"}])


class RefusalTests(unittest.TestCase):
    def test_a_bid_google_would_ignore_is_refused(self):
        cases = [
            (_TreeAds(_brand_tree()), {"criterion_id": "3", "action": "EXCLUDE", "cpc_bid": 0.4}, "takes no bid"),
            (_TreeAds(_brand_tree(), strategy="MAXIMIZE_CONVERSION_VALUE"),
             {"criterion_id": "2", "action": "SPLIT", "cpc_bid": 0.4,
              "split": {"dimension": "condition", "children": [{"value": "NEW"}]}}, "Manual CPC"),
        ]
        for ads, extra, message in cases:
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, message):
                _call(ads, items=[{"ad_group_id": "7", **extra}])

    def test_both_an_ad_group_and_an_asset_group_is_refused(self):
        with self.assertRaisesRegex(ValueError, "not both"):
            _call(_TreeAds(_brand_tree()), items=[{"ad_group_id": "7", "asset_group_id": "5", "criterion_id": "3",
                                                   "action": "EXCLUDE"}])


class PerformanceMaxTests(unittest.TestCase):
    def _filters(self):
        return [_pmax_node(1, "SUBDIVISION"),
                _pmax_node(2, "UNIT_INCLUDED", 1, {"product_brand": {"value": "Acme"}}),
                _pmax_node(3, "UNIT_INCLUDED", 1, {"product_brand": {}})]

    def test_exclude_on_a_filter_builds_the_filter_equivalent(self):
        ads = _TreeAds(filters=self._filters())
        _call(ads, items=[{"asset_group_id": "5", "filter_id": "2", "action": "EXCLUDE"}])
        ops = [op["asset_group_listing_group_filter_operation"] for op in _ops(ads)]
        self.assertEqual(ops[0], {"remove": _filter(2)})
        self.assertEqual(ops[1]["create"], {"asset_group": GROUP, "type": "UNIT_EXCLUDED", "listing_source": "SHOPPING",
                                            "parent_listing_group_filter": _filter(1),
                                            "case_value": {"product_brand": {"value": "Acme"}}})

    def test_split_a_filter(self):
        ads = _TreeAds(filters=self._filters())
        _call(ads, items=[{"asset_group_id": "5", "filter_id": "3", "action": "SPLIT",
                           "split": {"dimension": "condition", "children": [{"value": "USED", "excluded": True}]}}])
        ops = [op["asset_group_listing_group_filter_operation"] for op in _ops(ads)]
        self.assertEqual(ops[0], {"remove": _filter(3)})
        self.assertEqual([op["create"]["type"] for op in ops[1:]], ["SUBDIVISION", "UNIT_EXCLUDED", "UNIT_INCLUDED"])
        self.assertEqual(ops[1]["create"]["case_value"], {"product_brand": {}})

    def test_replace_tree_refuses_an_item_bid(self):
        with self.assertRaisesRegex(ValueError, "take no bids"):
            _call(_TreeAds(filters=self._filters()), items=[{"asset_group_id": "5", "action": "REPLACE_TREE",
                                                             "tree": None, "cpc_bid": 0.5}])
        with self.assertRaisesRegex(ValueError, "bids on the groups of tree"):
            _call(_TreeAds(_brand_tree()), items=[{"ad_group_id": "7", "action": "REPLACE_TREE", "tree": None,
                                                   "cpc_bid": 0.5}])
        with self.assertRaisesRegex(ValueError, "alone"):  # the same tree twice
            _call(_TreeAds(_brand_tree()), items=[{"ad_group_id": "7", "action": "REPLACE_TREE", "tree": None}] * 2)

    def test_a_non_retail_group_takes_page_filters_not_a_product_tree(self):
        old = AssetGroupListingGroupFilter(resource_name=_filter(9), id=9, type_="UNIT_INCLUDED", listing_source="WEBPAGE",
                                           case_value={"webpage": {"conditions": [{"url_contains": "/old"}]}})
        brand = {"dimension": "brand", "children": [{"value": "Acme"}, {"value": None}]}
        for pages, merchant in (([old], 0), ([], 0)):
            for tree in (None, brand):
                ads = _TreeAds(pages=pages)
                ads.state[GROUP] = ("asset_group", {"campaign": CAMPAIGN})
                ads.state[CAMPAIGN] = ("campaign", {"shopping_setting.merchant_id": merchant})
                with self.subTest(pages=len(pages), tree=tree), self.assertRaisesRegex(ValueError, "filters pages"):
                    _call(ads, items=[{"asset_group_id": "5", "action": "REPLACE_TREE", "tree": tree}])
        ads = _TreeAds()
        ads.state[GROUP] = ("asset_group", {"campaign": CAMPAIGN})
        ads.state[CAMPAIGN] = ("campaign", {"shopping_setting.merchant_id": 123})  # retail: a new tree is fine
        _call(ads, items=[{"asset_group_id": "5", "action": "REPLACE_TREE", "tree": None}])
        self.assertEqual(len(ads.requests), 1)

    def test_a_filter_status_or_url_option_is_refused(self):
        for node in ({"status": "PAUSED"}, {"final_url_suffix": "a=b"}):
            with self.subTest(node=node), self.assertRaisesRegex(ValueError, "have neither"):
                _call(_TreeAds(filters=self._filters()), items=[{"asset_group_id": "5", "action": "REPLACE_TREE", "tree": {
                    "dimension": "brand", "children": [{"value": "Acme", **node}, {"value": None}]}}])
            with self.subTest(split=node), self.assertRaisesRegex(ValueError, "have neither"):
                _call(_TreeAds(filters=self._filters()), items=[{"asset_group_id": "5", "filter_id": "3", "action": "SPLIT",
                                                                 "split": {"dimension": "condition",
                                                                           "children": [{"value": "NEW", **node}]}}])

    def test_bids_on_filters_are_refused(self):
        for item in ({"filter_id": "2", "cpc_bid": 0.5}, {"filter_id": "2", "action": "BID", "cpc_bid": 0.5},
                     {"filter_id": "3", "action": "SPLIT", "split": {"dimension": "condition",
                                                                     "children": [{"value": "NEW", "bid": 1}]}}):
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, "take no bids"):
                _call(_TreeAds(filters=self._filters()), items=[{"asset_group_id": "5", **item}])


if __name__ == "__main__":
    unittest.main()
