"""manage_asset_groups: pause/enable as before; text assets and signals added to or removed from an existing Performance
Max asset group, with Google's minimums and limits kept.

Run with: ``uv run python -m unittest tests.test_manage_asset_groups``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace as NS

from google_ads_mcp.tools import manage_asset_groups
from tests.test_engine import CID, FakeAds, _client

GROUP = f"customers/{CID}/assetGroups/5"
CAMPAIGN = f"customers/{CID}/campaigns/12"
#: A full asset group's text: (field type, asset id, text)
FULL_TEXT = [("HEADLINE", "61", "Soft rugs"), ("HEADLINE", "62", "Wool rugs"), ("HEADLINE", "63", "Rugs on sale"),
             ("LONG_HEADLINE", "64", "Handmade wool rugs for every room"),
             ("DESCRIPTION", "65", "Free shipping on all rugs."),
             ("DESCRIPTION", "66", "Our rugs are woven by hand from undyed wool, and every one ships free within a week."),
             ("BUSINESS_NAME", "67", "Rug Co")]


def _link(field_type, asset_id):
    return f"customers/{CID}/assetGroupAssets/5~{asset_id}~{field_type}"


class _GroupAds(FakeAds):
    """FakeAds that also answers an asset group's text links and its signals."""

    def __init__(self, texts=FULL_TEXT, themes=0, brand_guidelines=False, audiences=0):
        state = {
            GROUP: ("asset_group", {"name": "Spring PMax", "status": "ENABLED", "campaign": CAMPAIGN,
                                    "final_urls": ["https://rugs.example/spring"], "path1": "", "path2": ""}),
            CAMPAIGN: ("campaign", {"name": "PMax", "brand_guidelines_enabled": brand_guidelines}),
            **{_link(ft, a): ("asset_group_asset", {"status": "ENABLED"}) for ft, a, _ in texts},
            **{f"customers/{CID}/assetGroupSignals/5~{900 + i}": ("asset_group_signal", {"search_theme.text": f"theme {i}"})
               for i in range(themes)},
            **{f"customers/{CID}/assetGroupSignals/5~{800 + i}": ("asset_group_signal",
                                                                {"audience.audience": f"customers/{CID}/audiences/{i}"})
               for i in range(audiences)},
        }
        super().__init__(state)
        self.texts, self.themes = list(texts), themes

    def search(self, customer_id, query):
        if "FROM asset_group_asset WHERE asset_group.resource_name" in query:  # what removing the group stops
            return [NS(asset_group_asset=NS(resource_name=_link(ft, a))) for ft, a, _ in self.texts]
        if "asset_group_asset.asset_group =" in query:
            return [NS(asset_group_asset=NS(field_type=NS(name=ft), asset=f"customers/{CID}/assets/{a}"),
                       asset=NS(text_asset=NS(text=text))) for ft, a, text in self.texts]
        if "asset_group_signal.asset_group =" in query:
            return [NS(asset_group_signal=NS(resource_name=f"customers/{CID}/assetGroupSignals/5~{900 + i}",
                                             search_theme=NS(text=f"theme {i}"))) for i in range(self.themes)]
        return super().search(customer_id, query)


def _call(ads, **args):
    return json.loads(manage_asset_groups.call(_client(ads), {"customer_id": CID, "_account_currency": "USD", **args})[0].text)


def _ops(ads):
    return ads.requests[0]["mutate_operations"]


def _item(kind, action, **kw):
    return {"asset_group_id": "5", "kind": kind, "action": action, **kw}


class StatusTests(unittest.TestCase):
    """Pause and enable behave exactly as before."""

    def test_pause_is_one_update_applied_with_partial_failure(self):
        ads = _GroupAds()
        args = {"items": [{"asset_group_id": "5", "status": "PAUSED"}]}
        proposal = _call(ads, **args)
        self.assertEqual(_ops(ads), [{"asset_group_operation": {"update": {"resource_name": GROUP, "status": "PAUSED"},
                                                                "update_mask": {"paths": ["status"]}}}])
        _call(ads, **args, validate_only=False, checksum=proposal["checksum"])
        self.assertTrue(ads.requests[-1]["partial_failure"])

    def test_placing_an_existing_asset_still_points_to_manage_assets(self):
        with self.assertRaisesRegex(ValueError, "manage_assets \\(level ASSET_GROUP\\)"):
            _call(_GroupAds(), items=[{"asset_group_id": "5", "add_asset_id": "77", "field_type": "HEADLINE"}])


class EditTests(unittest.TestCase):
    def test_rename_asset_group_and_url(self):
        ads = _GroupAds()
        out = _call(ads, items=[{"asset_group_id": "5", "name": "Summer PMax", "final_urls": ["https://rugs.example/summer"],
                                 "path1": "rugs", "path2": "summer", "tracking_template": "{lpurl}?src=pmax"}])
        op = _ops(ads)[0]["asset_group_operation"]
        self.assertEqual(op["update"], {"resource_name": GROUP, "name": "Summer PMax", "final_urls": ["https://rugs.example/summer"],
                                        "path1": "rugs", "path2": "summer", "tracking_url_template": "{lpurl}?src=pmax"})
        self.assertEqual(sorted(op["update_mask"]["paths"]), ["final_urls", "name", "path1", "path2", "tracking_url_template"])
        lines = {line["field_readable"]: line for line in out["change_items"]}
        self.assertEqual((lines["name"]["original_value_readable"], lines["name"]["value_readable"]), ("Spring PMax", "Summer PMax"))
        self.assertEqual(sorted(lines), ["display path 1", "display path 2", "final URLs", "name", "tracking template"])

    def test_path2_needs_path1_and_urls_are_checked(self):
        for item, message in (({"path2": "summer"}, "path 2 needs path 1"),
                              ({"final_urls": ["rugs.example"]}, "http"),
                              ({"name": "x" * 129}, "the most is 128"),
                              ({"path1": "x" * 16}, "the most is 15")):
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, message):
                _call(_GroupAds(), items=[{"asset_group_id": "5", **item}])

    def test_remove_asset_group(self):
        ads = _GroupAds()
        out = _call(ads, items=[{"asset_group_id": "5", "status": "REMOVED"}])
        self.assertEqual(_ops(ads), [{"asset_group_operation": {"remove": GROUP}}])
        warnings = out["change_items"][0]["warnings"]
        self.assertIn("Removing this asset group is permanent: Google can't restore it.", warnings)
        self.assertIn(f"It also stops {len(FULL_TEXT)} assets.", warnings)
        with self.assertRaisesRegex(ValueError, "takes no other change"):
            _call(_GroupAds(), items=[{"asset_group_id": "5", "status": "REMOVED", "name": "Gone"}])

    def test_pause_and_enable_one_asset_link(self):
        ads = _GroupAds()
        out = _call(ads, items=[{"asset_group_id": "5", "action": "PAUSE", "asset_id": "61", "field_type": "HEADLINE"}])
        self.assertEqual(_ops(ads), [{"asset_group_asset_operation": {
            "update": {"resource_name": _link("HEADLINE", "61"), "status": "PAUSED"}, "update_mask": {"paths": ["status"]}}}])
        line = out["change_items"][0]
        self.assertEqual((line["original_value_readable"], line["value_readable"]), ("Enabled", "Paused"))
        self.assertEqual(line["primary_key_readable"], 'Asset 61 (headline) in asset group "Spring PMax"')
        with self.assertRaisesRegex(ValueError, "field_type"):
            _call(_GroupAds(), items=[{"asset_group_id": "5", "action": "ENABLE", "asset_id": "61"}])


class TextTests(unittest.TestCase):
    def test_add_a_headline_creates_the_text_then_links_it(self):
        ads = _GroupAds()
        out = _call(ads, items=[_item("HEADLINE", "ADD", text="Rugs that last")])
        ops = _ops(ads)
        self.assertEqual(ops[0]["asset_operation"]["create"]["text_asset"], {"text": "Rugs that last"})
        link = ops[1]["asset_group_asset_operation"]["create"]
        self.assertEqual((link["asset_group"], link["asset"], link["field_type"]), (GROUP, ops[0]["asset_operation"]["create"]["resource_name"], "HEADLINE"))
        self.assertEqual(out["status"], "PROPOSED")

    def test_removing_one_of_the_three_required_headlines_is_refused(self):
        with self.assertRaisesRegex(ValueError, "headlines.*at least 3"):
            _call(_GroupAds(), items=[_item("HEADLINE", "REMOVE", asset_id="61")])

    def test_a_replace_in_one_call_is_allowed_and_atomic(self):
        ads = _GroupAds()
        args = {"items": [_item("HEADLINE", "REMOVE", asset_id="61"), _item("HEADLINE", "ADD", text="Rugs that last")]}
        proposal = _call(ads, **args)
        kinds = [next(iter(op)) for op in _ops(ads)]
        self.assertEqual(kinds, ["asset_operation", "asset_group_asset_operation", "asset_group_asset_operation"])
        self.assertEqual(_ops(ads)[1]["asset_group_asset_operation"], {"remove": _link("HEADLINE", "61")})
        self.assertTrue(proposal.get("keep_together"))
        _call(ads, **args, validate_only=False, checksum=proposal["checksum"])
        self.assertFalse(ads.requests[-1]["partial_failure"])

    def test_the_last_short_description_cannot_go(self):
        long = "Our rugs are woven by hand from undyed wool and every one ships free in a week."
        with self.assertRaisesRegex(ValueError, "60 characters or fewer"):
            _call(_GroupAds(), items=[_item("DESCRIPTION", "REMOVE", asset_id="65"), _item("DESCRIPTION", "ADD", text=long)])

    def test_the_most_headlines(self):
        texts = FULL_TEXT + [("HEADLINE", str(70 + i), f"Rug {i}") for i in range(12)]
        with self.assertRaisesRegex(ValueError, "at most 15 headlines"):
            _call(_GroupAds(texts=texts), items=[_item("HEADLINE", "ADD", text="One more")])

    def test_a_headline_over_30_characters_is_refused(self):
        with self.assertRaisesRegex(ValueError, "the most is 30"):
            _call(_GroupAds(), items=[_item("HEADLINE", "ADD", text="x" * 31)])

    def test_a_business_name_is_one_so_it_is_replaced(self):
        with self.assertRaisesRegex(ValueError, "at most 1 business name"):
            _call(_GroupAds(), items=[_item("BUSINESS_NAME", "ADD", text="Rug Company")])
        ads = _GroupAds()
        _call(ads, items=[_item("BUSINESS_NAME", "REMOVE", asset_id="67"), _item("BUSINESS_NAME", "ADD", text="Rug Company")])
        self.assertEqual(_ops(ads)[2]["asset_group_asset_operation"]["create"]["field_type"], "BUSINESS_NAME")

    def test_one_asset_linked_as_two_kinds_is_counted_per_link(self):
        # Asset 65 is both a headline and the only short description: unlinking the headline keeps the description.
        texts = [*FULL_TEXT, ("HEADLINE", "65", "Free shipping on all rugs.")]
        longer = "Our rugs are woven by hand from undyed wool and every one ships free in a week."
        out = _call(_GroupAds(texts=texts), items=[_item("HEADLINE", "REMOVE", asset_id="65"),
                                                   _item("DESCRIPTION", "ADD", text=longer)])
        self.assertEqual(out["status"], "PROPOSED")

    def test_the_description_states_the_launch_numbers(self):
        from google_ads_mcp.launch import performance_max as pmax

        description = manage_asset_groups.TOOL.description
        for field_type, _label, (fewest, most), chars in pmax.TEXTS.values():
            self.assertIn(f"{field_type} ({fewest}-{most}, <= {chars}", description)
        self.assertIn(f"BUSINESS_NAME (exactly 1, <= {pmax.BUSINESS_NAME_CHARS})", description)
        self.assertIn(f"<= {pmax.SEARCH_THEME_WORDS} words, <= {pmax.MAX_SEARCH_THEMES} per group", description)

    def test_business_name_under_brand_guidelines_is_on_the_campaign(self):
        with self.assertRaisesRegex(ValueError, "brand guidelines.*campaign"):
            _call(_GroupAds(brand_guidelines=True), items=[_item("BUSINESS_NAME", "ADD", text="Rug Company")])


class SignalTests(unittest.TestCase):
    def test_adding_a_search_theme_previews(self):
        ads = _GroupAds()
        out = _call(ads, items=[_item("SEARCH_THEME", "ADD", text="wool rugs for living rooms")])
        self.assertEqual(out["status"], "PROPOSED")
        create = _ops(ads)[0]["asset_group_signal_operation"]["create"]
        self.assertEqual(create, {"asset_group": GROUP, "search_theme": {"text": "wool rugs for living rooms"}})

    def test_a_search_theme_has_at_most_ten_words(self):
        with self.assertRaisesRegex(ValueError, "the most is 10 words"):
            _call(_GroupAds(), items=[_item("SEARCH_THEME", "ADD", text=" ".join(["rug"] * 11))])

    def test_at_most_fifty_search_themes_per_group(self):
        with self.assertRaisesRegex(ValueError, "at most 50 search themes"):
            _call(_GroupAds(themes=49), items=[_item("SEARCH_THEME", "ADD", text="a"), _item("SEARCH_THEME", "ADD", text="b")])

    def test_an_audience_signal_is_an_audience_scoped_to_the_group(self):
        ads = _GroupAds()
        _call(ads, items=[_item("AUDIENCE", "ADD", user_list="321")])
        audience = _ops(ads)[0]["audience_operation"]["create"]
        self.assertEqual((audience["scope"], audience["asset_group"]), ("ASSET_GROUP", GROUP))
        self.assertEqual(audience["dimensions"][0]["audience_segments"]["segments"][0],
                         {"user_list": {"user_list": f"customers/{CID}/userLists/321"}})
        signal = _ops(ads)[1]["asset_group_signal_operation"]["create"]
        self.assertEqual(signal, {"asset_group": GROUP, "audience": {"audience": audience["resource_name"]}})

    def test_a_signal_remove_must_match_its_kind_and_exist(self):
        cases = [(_item("SEARCH_THEME", "REMOVE", signal_id="800"), "an audience signal, not a search theme"),
                 (_item("AUDIENCE", "REMOVE", signal_id="900"), "a search theme, not an audience signal"),
                 (_item("SEARCH_THEME", "REMOVE", signal_id="777"), "Signal 777 was not found")]
        for item, message in cases:
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, message):
                _call(_GroupAds(themes=1, audiences=1), items=[item])

    def test_remove_a_signal(self):
        ads = _GroupAds(themes=1)
        _call(ads, items=[_item("SEARCH_THEME", "REMOVE", signal_id="900")])
        self.assertEqual(_ops(ads), [{"asset_group_signal_operation": {"remove": f"customers/{CID}/assetGroupSignals/5~900"}}])


if __name__ == "__main__":
    unittest.main()
