"""Product-group trees: Shopping listing groups, Performance Max filters, and the "matches no product" check.

Run with: ``uv run python -m unittest tests.test_listing_groups``
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from google_ads_mcp.launch import listing_groups as lg
from google_ads_mcp.launch.tree import _Ids

CID = "6584437513"
AG = f"customers/{CID}/adGroups/-1"
ASSET_GROUP = f"customers/{CID}/assetGroups/-2"


def _tree() -> dict:
    return {"dimension": "brand", "children": [
        {"value": "Acme", "bid": None, "excluded": False, "dimension": "brand", "children": [
            {"value": "NEW", "bid": 2.0, "excluded": False, "dimension": "condition"},
            {"value": None, "bid": None, "excluded": True, "dimension": "condition"},
        ]},
        {"value": None, "bid": 0.8, "excluded": False},
    ]}


def _leaf(value, **kw) -> dict:
    return {"value": value, "bid": None, "excluded": False, **kw}


class FakeClient:
    """``rows`` are the shopping products on file; every query is recorded and the rows come back as a lazy stream."""

    def __init__(self, rows: list[dict]):
        self.rows, self.queries, self.served = rows, [], 0

    def get_service(self, name):
        assert name == "GoogleAdsService"
        return self

    def search(self, customer_id, query):
        self.queries.append(query)
        for row in self.rows:
            self.served += 1
            yield SimpleNamespace(shopping_product=SimpleNamespace(**{
                k: SimpleNamespace(name=v) if k in ("condition", "channel") else v for k, v in row.items()}))


class AdGroupItemsTests(unittest.TestCase):
    def test_root_only_is_one_positive_unit_on_the_default_bid(self):
        items = lg.ad_group_items(CID, _Ids(), AG, None, manual_cpc=True, default_bid_micros=700_000)
        self.assertEqual([i.fields for i in items], [{"ad_group": AG, "status": "ENABLED", "listing_group.type": "UNIT",
                                                      "cpc_bid_micros": 700_000}])

    def test_two_level_tree_parents_before_children_with_temp_ids(self):
        items = lg.ad_group_items(CID, _Ids(), AG, _tree(), manual_cpc=True)
        self.assertEqual([i.key for i in items], [f"customers/{CID}/adGroupCriteria/-1~-{n}" for n in range(1, 6)])
        self.assertEqual([i.fields["listing_group.type"] for i in items],
                         ["SUBDIVISION", "SUBDIVISION", "UNIT", "UNIT", "UNIT"])
        root, acme, new, others_cond, others = items
        self.assertNotIn("listing_group.parent_ad_group_criterion", root.fields)
        self.assertTrue(root.temp_id and acme.temp_id)
        self.assertEqual(acme.fields["listing_group.parent_ad_group_criterion"], root.key)
        self.assertEqual(acme.fields["listing_group.case_value.product_brand.value"], "Acme")
        self.assertEqual(new.fields["listing_group.parent_ad_group_criterion"], acme.key)
        self.assertEqual(new.fields["listing_group.case_value.product_condition.condition"], "NEW")
        self.assertEqual(new.fields["cpc_bid_micros"], 2_000_000)
        self.assertEqual(others_cond.fields["listing_group.case_value.product_condition"], {})
        self.assertIs(others_cond.fields["negative"], True)
        self.assertNotIn("cpc_bid_micros", others_cond.fields)
        self.assertEqual(others.fields["listing_group.case_value.product_brand"], {})
        self.assertEqual(others.fields["cpc_bid_micros"], 800_000)

    def test_same_tree_same_request(self):
        a = lg.ad_group_items(CID, _Ids(), AG, _tree(), manual_cpc=True)
        b = lg.ad_group_items(CID, _Ids(), AG, _tree(), manual_cpc=True)
        self.assertEqual([(i.key, i.fields) for i in a], [(i.key, i.fields) for i in b])

    def test_leaf_without_a_bid_takes_the_default_or_is_refused_by_name(self):
        tree = {"dimension": "brand", "children": [_leaf("Acme"), _leaf(None)]}
        items = lg.ad_group_items(CID, _Ids(), AG, tree, manual_cpc=True, default_bid_micros=500_000)
        self.assertEqual([i.fields["cpc_bid_micros"] for i in items[1:]], [500_000, 500_000])
        with self.assertRaisesRegex(ValueError, "brand 'Acme' needs a bid"):
            lg.ad_group_items(CID, _Ids(), AG, tree, manual_cpc=True)

    def test_no_bids_sent_when_not_manual_cpc(self):
        tree = {"dimension": "brand", "children": [_leaf("Acme"), _leaf(None)]}
        items = lg.ad_group_items(CID, _Ids(), AG, tree, manual_cpc=False)
        self.assertTrue(all("cpc_bid_micros" not in i.fields for i in items))

    def test_category_and_custom_label_carry_level_and_index(self):
        tree = {"dimension": "category", "children": [_leaf("1604"), _leaf(None)]}
        items = lg.ad_group_items(CID, _Ids(), AG, tree, manual_cpc=False)
        self.assertEqual(items[1].fields["listing_group.case_value.product_category.category_id"], 1604)
        self.assertEqual(items[1].fields["listing_group.case_value.product_category.level"], "LEVEL1")
        self.assertEqual(items[2].fields["listing_group.case_value.product_category.level"], "LEVEL1")
        tree = {"dimension": "custom_label", "children": [_leaf("sale", index="INDEX2"), _leaf(None, index="INDEX2")]}
        items = lg.ad_group_items(CID, _Ids(), AG, tree, manual_cpc=False)
        self.assertEqual(items[1].fields["listing_group.case_value.product_custom_attribute.index"], "INDEX2")


class AssetGroupItemsTests(unittest.TestCase):
    def test_filters_use_included_excluded_and_subdivision_types(self):
        items = lg.asset_group_items(CID, _Ids(), ASSET_GROUP, _clean(_tree()))
        self.assertEqual([i.fields["type"] for i in items],
                         ["SUBDIVISION", "SUBDIVISION", "UNIT_INCLUDED", "UNIT_EXCLUDED", "UNIT_INCLUDED"])
        self.assertTrue(all(i.resource == "asset_group_listing_group_filter" and i.fields["listing_source"] == "SHOPPING"
                            and i.fields["asset_group"] == ASSET_GROUP for i in items))
        self.assertEqual(items[1].fields["parent_listing_group_filter"], items[0].key)
        self.assertEqual(items[1].fields["case_value.product_brand.value"], "Acme")
        self.assertIn("assetGroupListingGroupFilters/-2~", items[0].key)

    def test_no_tree_is_one_included_unit(self):
        items = lg.asset_group_items(CID, _Ids(), ASSET_GROUP, None)
        self.assertEqual([i.fields["type"] for i in items], ["UNIT_INCLUDED"])

    def test_a_bid_is_refused(self):
        with self.assertRaisesRegex(ValueError, "brand 'Acme' > condition 'NEW' has a bid"):
            lg.asset_group_items(CID, _Ids(), ASSET_GROUP, _tree())


def _clean(tree: dict) -> dict:
    def strip(n):
        n = {**n, "bid": None}
        if "children" in n:
            n["children"] = [strip(c) for c in n["children"]]
        return n
    return strip(tree)


class ValidateTests(unittest.TestCase):
    def test_valid_tree_passes_and_none_passes(self):
        lg.validate(_tree(), manual_cpc=True)
        lg.validate(None, manual_cpc=False)

    def test_split_without_an_everything_else_child(self):
        tree = {"dimension": "brand", "children": [_leaf("Acme"), _leaf("Zed")]}
        with self.assertRaisesRegex(ValueError, "all products.*Everything else"):
            lg.validate(tree, manual_cpc=False)

    def test_two_everything_else_children(self):
        tree = {"dimension": "brand", "children": [_leaf(None), _leaf(None)]}
        with self.assertRaisesRegex(ValueError, "exactly one"):
            lg.validate(tree, manual_cpc=False)

    def test_siblings_must_share_one_dimension(self):
        tree = {"dimension": "brand", "children": [_leaf("Acme", dimension="brand"), _leaf("NEW", dimension="condition"),
                                                   _leaf(None, dimension="brand")]}
        with self.assertRaisesRegex(ValueError, "brand.*condition|condition.*brand"):
            lg.validate(tree, manual_cpc=False)

    @staticmethod
    def _splits(n: int) -> dict:
        deep = {"dimension": "brand", "children": [_leaf(None)]}
        for i in range(n - 1):
            deep = {"dimension": "brand", "children": [{**_leaf(f"v{i}"), "children": deep["children"]}, _leaf(None)]}
        return deep

    def test_six_splits_pass_and_seven_are_refused(self):
        lg.validate(self._splits(6), manual_cpc=False)
        with self.assertRaisesRegex(ValueError, "8 levels deep"):
            lg.validate(self._splits(7), manual_cpc=False)

    def test_an_everything_else_node_of_a_leveled_dimension(self):
        def tree(inner_dim):
            return {"dimension": "category", "children": [_leaf("1"), {**_leaf(None), "children": [
                _leaf("x", dimension=inner_dim, **({"level": "LEVEL1"} if inner_dim == "product_type" else {})),
                _leaf(None, dimension=inner_dim)]}]}
        with self.assertRaisesRegex(ValueError, "category \\(everything else\\) cannot be split further"):
            lg.validate(tree("category"), manual_cpc=False)
        lg.validate(tree("brand"), manual_cpc=False)

    def test_bid_under_non_manual_bidding_refused(self):
        with self.assertRaisesRegex(ValueError, "brand 'Acme' > condition 'NEW'.*Manual CPC"):
            lg.validate(_tree(), manual_cpc=False)

    def test_bid_on_a_split_refused(self):
        tree = {"dimension": "brand", "children": [{**_leaf("Acme"), "bid": 1.0, "children": [_leaf(None)]}, _leaf(None)]}
        with self.assertRaisesRegex(ValueError, "brand 'Acme'.*only on the last"):
            lg.validate(tree, manual_cpc=True)

    def test_excluded_leaf_with_a_bid_refused(self):
        tree = {"dimension": "brand", "children": [{**_leaf("Acme"), "excluded": True, "bid": 1.0}, _leaf(None)]}
        with self.assertRaisesRegex(ValueError, "brand 'Acme'.*excluded"):
            lg.validate(tree, manual_cpc=True)

    def test_category_levels_in_order_from_level_one(self):
        skip = {"dimension": "category", "children": [_leaf("1", level="LEVEL2"), _leaf(None, level="LEVEL2")]}
        with self.assertRaisesRegex(ValueError, "LEVEL1"):
            lg.validate(skip, manual_cpc=False)
        ok = {"dimension": "category", "children": [
            {**_leaf("1"), "dimension": "category", "children": [
                {**_leaf("2"), "dimension": "category", "level": "LEVEL2"}, _leaf(None, dimension="category", level="LEVEL2")]},
            _leaf(None)]}
        lg.validate(ok, manual_cpc=False)

    def test_error_names_the_node_by_path(self):
        tree = {"dimension": "brand", "children": [
            {**_leaf("Acme"), "children": [{**_leaf("BROKEN"), "dimension": "condition"},
                                           _leaf(None, dimension="condition")]}, _leaf(None)]}
        with self.assertRaisesRegex(ValueError, "brand 'Acme' > condition 'BROKEN'"):
            lg.validate(tree, manual_cpc=False)


class UnmatchedTests(unittest.TestCase):
    TREE = {"dimension": "brand", "children": [_leaf("Acme"), _leaf("Ghost"), _leaf(None)]}

    def _call(self, client, cache=None, **kw):
        return lg.unmatched_values(client, CID, self.TREE, merchant_id="123", feed_label=kw.get("feed_label"),
                                   cache={} if cache is None else cache)

    def test_the_one_missing_brand_and_one_query_per_dimension(self):
        client = FakeClient([{"brand": "Acme"}, {"brand": "Other"}])
        self.assertEqual(self._call(client), {"brand": ["Ghost"]})
        self.assertEqual(len(client.queries), 1)
        self.assertIn("shopping_product.brand", client.queries[0])
        self.assertIn("shopping_product.merchant_center_id = 123", client.queries[0])
        self.assertNotIn("feed_label", client.queries[0])

    def test_feed_label_filters_too(self):
        client = FakeClient([])
        self._call(client, feed_label="US")
        self.assertIn("shopping_product.feed_label = 'US'", client.queries[0])

    def test_query_carries_the_in_merchant_and_feed_label_filters(self):
        client = FakeClient([])
        self._call(client, feed_label="US")
        query = client.queries[0]
        self.assertIn("shopping_product.brand IN ('Acme', 'Ghost')", query)
        self.assertIn("shopping_product.merchant_center_id = 123", query)
        self.assertIn("shopping_product.feed_label = 'US'", query)

    def test_stops_paging_once_every_value_is_seen(self):
        client = FakeClient([{"brand": "Acme"}, {"brand": "Ghost"}] + [{"brand": "x"}] * 50)
        self.assertEqual(self._call(client), {})
        self.assertEqual(client.served, 2)

    def test_a_feed_with_no_products_leaves_every_value_unmatched(self):
        self.assertEqual(self._call(FakeClient([])), {"brand": ["Acme", "Ghost"]})

    def test_second_call_with_the_same_cache_makes_no_query(self):
        client, cache = FakeClient([{"brand": "Acme"}]), {}
        first = self._call(client, cache)
        second = self._call(client, cache)
        self.assertEqual(first, second)
        self.assertEqual(len(client.queries), 1)

    def test_condition_is_compared_by_name_and_category_ids_are_skipped(self):
        tree = {"dimension": "condition", "children": [_leaf("NEW"), _leaf("USED"), _leaf(None)]}
        client = FakeClient([{"condition": "NEW"}])
        out = lg.unmatched_values(client, CID, tree, merchant_id="1", feed_label=None, cache={})
        self.assertEqual(out, {"condition": ["USED"]})
        tree = {"dimension": "category", "children": [_leaf("1604"), _leaf(None)]}
        client = FakeClient([])
        self.assertEqual(lg.unmatched_values(client, CID, tree, merchant_id="1", feed_label=None, cache={}), {})
        self.assertEqual(client.queries, [])

    def test_enum_columns_are_asked_in_capitals_only(self):
        tree = {"dimension": "condition", "children": [_leaf("new"), _leaf(None)]}
        client = FakeClient([])
        lg.unmatched_values(client, CID, tree, merchant_id="1", feed_label=None, cache={})
        self.assertIn("IN ('NEW')", client.queries[0])

    def test_values_are_chunked_and_compared_exactly(self):
        tree = {"dimension": "brand", "children": [_leaf(f"b{i}") for i in range(450)] + [_leaf(None)]}
        client = FakeClient([{"brand": "B7"}, {"brand": "b8"}])
        out = lg.unmatched_values(client, CID, tree, merchant_id="1", feed_label=None, cache={})
        self.assertEqual(len(client.queries), 3)
        self.assertNotIn("b8", out["brand"])
        self.assertIn("b7", out["brand"])
        self.assertEqual(len(out["brand"]), 449)

    def test_same_value_under_two_label_indexes_is_answered_per_index(self):
        tree = {"dimension": "custom_label", "children": [_leaf("sale", index="INDEX0"), _leaf("sale", index="INDEX2"),
                                                          _leaf(None, index="INDEX0")]}

        class ByColumn(FakeClient):
            def search(self, customer_id, query):
                self.queries.append(query)
                if "custom_attribute0" in query.split(" FROM")[0]:
                    yield SimpleNamespace(shopping_product=SimpleNamespace(custom_attribute0="sale"))

        out = lg.unmatched_values(ByColumn([]), CID, tree, merchant_id="1", feed_label=None, cache={})
        self.assertEqual(out, {"custom_attribute2": ["sale"]})

    def test_same_value_at_two_product_type_levels_is_answered_per_level(self):
        tree = {"dimension": "product_type", "children": [
            {**_leaf("Shoes"), "children": [_leaf("Shoes", dimension="product_type"),
                                            _leaf(None, dimension="product_type")]}, _leaf(None)]}

        class ByColumn(FakeClient):
            def search(self, customer_id, query):
                self.queries.append(query)
                if "product_type_level1" in query.split(" FROM")[0]:
                    yield SimpleNamespace(shopping_product=SimpleNamespace(product_type_level1="Shoes"))

        out = lg.unmatched_values(ByColumn([]), CID, tree, merchant_id="1", feed_label=None, cache={})
        self.assertEqual(out, {"product_type_level2": ["Shoes"]})

    def test_no_tree_has_nothing_to_check(self):
        self.assertEqual(lg.unmatched_values(FakeClient([]), CID, None, merchant_id="1", feed_label=None, cache={}), {})


class ReadTreeTests(unittest.TestCase):
    def test_performance_max_filters_are_read_from_the_shopping_source_only(self):
        client = FakeClient([])
        self.assertIsNone(lg.read_tree(client, CID, f"customers/{CID}/assetGroups/5"))
        self.assertIn("asset_group_listing_group_filter.listing_source = 'SHOPPING'", client.queries[0])


if __name__ == "__main__":
    unittest.main()
