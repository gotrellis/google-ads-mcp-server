"""manage_recommendations: apply (every type whose change reads show in full, previewed from reads) and dismiss.

Run with: ``uv run python -m unittest tests.test_area_recommendations``
"""

from __future__ import annotations

import json
import unittest
from unittest import mock
from types import SimpleNamespace as NS

from google.ads.googleads.v26.enums.types.recommendation_type import RecommendationTypeEnum

from google_ads_mcp.tools import manage_recommendations, recommendation_types
from tests.test_engine import CID, FakeAds, _row

REC = f"customers/{CID}/recommendations/9"
CAMP = f"customers/{CID}/campaigns/11"
BUDGET = f"customers/{CID}/campaignBudgets/22"
AG1, AG2 = f"customers/{CID}/adGroups/31", f"customers/{CID}/adGroups/32"
GOAL_VALUE = manage_recommendations.GOAL_VALUE
GOAL_OPTION = manage_recommendations.GOAL_OPTION


class RecFake(FakeAds):
    def __init__(self, state, rec):
        super().__init__(state)
        self.recs = rec if isinstance(rec, list) else [rec]
        self.gone = False  # the recommendation, once applied, is no longer offered
        self.refuse = ""  # a FROM clause whose reads fail

    def search(self, customer_id, query):
        if self.refuse and f"FROM {self.refuse} " in query:
            raise RuntimeError(f"{self.refuse} can't be read")
        if "FROM recommendation" in query:
            return [] if self.gone else [NS(recommendation=r) for r in self.recs if f"'{r.resource_name}'" in query]
        if "FROM goal " in query:  # the account's customer goals
            return [_row(res, rn, v) for rn, (res, v) in self.state.items() if res == "goal"]
        if "ad_group_criterion.keyword.text =" in query:  # the read that finds a keyword an apply added
            return [_row(res, rn, v) for rn, (res, v) in self.state.items() if res == "ad_group_criterion"
                    and f"'{v['ad_group']}'" in query and f"'{v['keyword.text']}'" in query and f"= {v['keyword.match_type']} " in query]
        if f"WHERE campaign.resource_name = '{CAMP}'" in query:  # a campaign's ad groups or keywords
            resource = query.split(" FROM ", 1)[1].split()[0]
            return [_row(res, rn, v) for rn, (res, v) in self.state.items() if res == resource and v.get("campaign") == CAMP]
        return super().search(customer_id, query)


class RecService:
    def __init__(self):
        self.applied, self.dismissed = [], []

    def apply_recommendation(self, request):
        self.applied.append(request)
        return NS(results=[NS(resource_name=REC)], partial_failure_error=None)

    def dismiss_recommendation(self, request):
        self.dismissed.append(request)
        return NS(results=[NS(resource_name=REC)], partial_failure_error=None)


def _client(ads, recs):
    return NS(get_service=lambda name: recs if name == "RecommendationService" else ads)


def _state():
    return {
        CAMP: ("campaign", {"name": "Brand", "bidding_strategy_type": "MAXIMIZE_CONVERSIONS",
                            "maximize_conversions.target_cpa_micros": 80_000_000, "campaign_budget": BUDGET, "bidding_strategy": ""}),
        BUDGET: ("campaign_budget", {"name": "Brand budget", "amount_micros": 40_000_000}),
    }


def _rec(kind, block=None, **attrs):
    blocks = {f"{kind.lower()}_recommendation": block} if block is not None else {}
    return NS(**{"resource_name": REC, "type_": NS(name=kind), "campaign": CAMP, "campaign_budget": BUDGET, "ad_group": "",
                 "dismissed": False, **blocks, **attrs})


def _call(ads, recs, **args):
    return json.loads(manage_recommendations.call(_client(ads, recs), {"customer_id": CID, "_account_currency": "USD", **args})[0].text)


def _preview(state, rec):
    return _call(RecFake(state, rec), RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])


def _lines(out):
    return [(line["primary_key_readable"], line["field_readable"], line["original_value_readable"], line["value_readable"]) for line in out["change_items"]]


def _confirm(ads, out, changes):
    """Confirm a preview with an apply that makes ``changes`` (rn -> (resource, fields)) in the fake account."""
    recs = RecService()

    def apply(request):
        recs.applied.append(request)
        ads.gone = True
        for rn, (res, values) in changes.items():
            ads.state.setdefault(rn, (res, {}))[1].update(values)
        return NS(results=[NS(resource_name=REC)], partial_failure_error=None)

    recs.apply_recommendation = apply
    done = _call(ads, recs, operation="APPLY", items=[{"recommendation_id": "9"}], validate_only=False, checksum=out["checksum"])
    return done, recs.applied[0]["operations"][0]


def _kw(text, match):
    return NS(text=text, match_type=NS(name=match))


class RecommendationTests(unittest.TestCase):
    def test_set_target_cpa_previews_target_and_budget_and_applies_exactly_those(self):
        rec = _rec("SET_TARGET_CPA", NS(
            recommended_target_cpa_micros=87_000_000,
            campaign_budget=NS(current_amount_micros=40_000_000, recommended_new_amount_micros=52_000_000)))
        ads, recs = RecFake(_state(), rec), RecService()
        out = _call(ads, recs, operation="APPLY", items=[{"recommendation_id": "9"}])
        lines = [(line["field_readable"], line["original_value_readable"], line["value_readable"]) for line in out["change_items"]]
        self.assertEqual(lines, [("Target CPA", "80.00 USD", "87.00 USD"), ("daily budget", "40.00 USD", "52.00 USD")])
        self.assertEqual(recs.applied, [])
        recs_apply = RecService()

        def apply(request):
            recs_apply.applied.append(request)
            ads.state[CAMP][1]["maximize_conversions.target_cpa_micros"] = 87_000_000
            ads.state[BUDGET][1]["amount_micros"] = 52_000_000
            return NS(results=[NS(resource_name=REC)], partial_failure_error=None)

        recs_apply.apply_recommendation = apply
        done = _call(ads, recs_apply, operation="APPLY", items=[{"recommendation_id": "9"}], validate_only=False, checksum=out["checksum"])
        self.assertEqual(done["status"], "APPLIED")
        self.assertEqual(recs_apply.applied[0]["operations"][0],
                         {"resource_name": REC, "set_target_cpa": {"target_cpa_micros": 87_000_000, "campaign_budget_amount_micros": 52_000_000}})

    def test_a_target_on_a_portfolio_points_at_manage_bid_strategies(self):
        port = f"customers/{CID}/biddingStrategies/5"
        state = _state()
        state[CAMP][1]["bidding_strategy"] = port
        state[port] = ("bidding_strategy", {"name": "Brand portfolio"})
        rec = _rec("SET_TARGET_CPA", NS(
            recommended_target_cpa_micros=87_000_000, campaign_budget=NS(current_amount_micros=0, recommended_new_amount_micros=0)))
        with self.assertRaisesRegex(ValueError, 'portfolio bid strategy "Brand portfolio".*manage_bid_strategies'):
            _call(RecFake(state, rec), RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])

    def test_every_type_has_a_row(self):
        rows = recommendation_types.load()
        v26 = {t.name for t in RecommendationTypeEnum.RecommendationType} - {"UNSPECIFIED", "UNKNOWN"}
        self.assertEqual(set(rows), v26)
        self.assertEqual(len(rows), 59)
        for kind, row in rows.items():
            self.assertEqual(set(row), {"applies", "reason", "evidence", "reads", "creates"}, kind)
            self.assertIsInstance(row["applies"], bool, kind)
            self.assertIsInstance(row["creates"], bool, kind)
            self.assertTrue(row["reason"].strip(), kind)
            self.assertIsInstance(row["reads"], list, kind)
            self.assertEqual(bool(row["reads"]), row["applies"], f"{kind}: an applied type says what its preview reads")
        self.assertEqual(set(manage_recommendations.PLANS), set(recommendation_types.applied()))

    def test_reasons_are_customer_words_only(self):
        # A reason reaches every organisation's Q: no account Qore read, no build notes. Those go in evidence.
        for kind, row in recommendation_types.load().items():
            for word in ("Trellis", "Yaraghi", "Abani", "Express Medals", "Part L", "task F", "F14", "live", "unproven"):
                self.assertNotIn(word, row["reason"], kind)
        self.assertTrue(recommendation_types.load()["SHOPPING_MIGRATE_REGULAR_SHOPPING_CAMPAIGN_OFFERS_TO_PERFORMANCE_MAX"]["creates"])
        self.assertNotIn("manage_product_groups",
                         recommendation_types.load()["SHOPPING_MIGRATE_REGULAR_SHOPPING_CAMPAIGN_OFFERS_TO_PERFORMANCE_MAX"]["reason"])

    def test_non_applicable_type_refused_with_reason(self):
        reason = recommendation_types.load()["PERFORMANCE_MAX_OPT_IN"]["reason"]
        with self.assertRaises(ValueError) as caught:
            _preview(_state(), _rec("PERFORMANCE_MAX_OPT_IN", NS()))
        self.assertIn(reason, str(caught.exception))
        self.assertIn("dismiss", str(caught.exception))
        self.assertTrue(str(caught.exception).startswith("Performance Max opt in recommendations aren't applied here"))

    def test_sitelinks_google_lists_none_of_are_refused(self):
        rec = _rec("SITELINK_ASSET", NS(recommended_campaign_sitelink_assets=[], recommended_customer_sitelink_assets=[]))
        with self.assertRaisesRegex(ValueError, "lists no sitelinks.*manage_assets"):
            _preview(_state(), rec)

    def test_a_multiplier_is_previewed_as_the_new_target(self):
        state = _state()
        state[CAMP][1].update({"bidding_strategy_type": "MAXIMIZE_CONVERSION_VALUE", "maximize_conversion_value.target_roas": 3.5})
        rec = _rec("LOWER_TARGET_ROAS", NS(target_adjustment=NS(recommended_target_multiplier=0.8)))
        out = _call(RecFake(state, rec), RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        self.assertEqual([(line["original_value_readable"], line["value_readable"]) for line in out["change_items"]], [("350%", "280%")])

    def test_multiplier_preview_shows_targets(self):
        state = _state()
        state[AG1] = ("ad_group", {"name": "Shoes", "campaign": CAMP, "target_cpa_micros": 50_000_000})
        state[AG2] = ("ad_group", {"name": "Socks", "campaign": CAMP, "target_cpa_micros": 0})
        rec = _rec("RAISE_TARGET_CPA", NS(target_adjustment=NS(recommended_target_multiplier=1.2, shared_set="")))
        ads = RecFake(state, rec)
        out = _preview(state, rec)
        self.assertEqual(_lines(out), [("Brand", "Target CPA", "80.00 USD", "96.00 USD"), ("Shoes", "Target CPA", "50.00 USD", "60.00 USD")])
        self.assertIn("multiplies every Target CPA in the campaign by 1.2", out["change_items"][1]["warnings"][0])
        done, op = _confirm(ads, out, {CAMP: ("campaign", {"maximize_conversions.target_cpa_micros": 96_000_000}),
                                       AG1: ("ad_group", {"target_cpa_micros": 60_000_000})})
        self.assertEqual(done["status"], "APPLIED")
        self.assertEqual(op, {"resource_name": REC, "raise_target_cpa": {"target_cpa_multiplier": 1.2}})

    def test_a_multiplier_on_a_portfolio_target_points_at_manage_bid_strategies(self):
        rec = _rec("LOWER_TARGET_ROAS", NS(target_adjustment=NS(recommended_target_multiplier=0.8, shared_set=f"customers/{CID}/sharedSets/7")))
        with self.assertRaisesRegex(ValueError, "portfolio.*manage_bid_strategies"):
            _preview(_state(), rec)

    def test_raise_target_cpa_bid_too_low_multiplies_the_ad_groups_too(self):
        state = _state()
        state[AG1] = ("ad_group", {"name": "Shoes", "campaign": CAMP, "target_cpa_micros": 50_000_000})
        out = _preview(state, _rec("RAISE_TARGET_CPA_BID_TOO_LOW", NS(recommended_target_multiplier=1.5)))
        self.assertEqual([line[3] for line in _lines(out)], ["120.00 USD", "75.00 USD"])
        self.assertIn("over a few minutes", out["change_items"][0]["warnings"][0])

    def test_raise_target_cpa_performance_bid_too_low(self):
        out = _preview(_state(), _rec("RAISE_TARGET_CPA_PERFORMANCE_BID_TOO_LOW", NS(recommended_target_multiplier=1.25)))
        self.assertEqual(_lines(out), [("Brand", "Target CPA", "80.00 USD", "100.00 USD")])

    def test_lower_target_roas_performance_bid_too_low(self):
        state = _state()
        state[CAMP][1].update({"bidding_strategy_type": "MAXIMIZE_CONVERSION_VALUE", "maximize_conversion_value.target_roas": 4.0})
        state[AG1] = ("ad_group", {"name": "Shoes", "campaign": CAMP, "target_roas": 5.0})
        out = _preview(state, _rec("LOWER_TARGET_ROAS_PERFORMANCE_BID_TOO_LOW", NS(recommended_target_multiplier=0.9)))
        self.assertEqual(_lines(out), [("Brand", "Target ROAS", "400%", "360%"), ("Shoes", "Target ROAS", "500%", "450%")])

    def test_raise_budget_performance_too_low(self):
        ads = RecFake(_state(), _rec("RAISE_BUDGET_PERFORMANCE_TOO_LOW", NS(current_budget_amount_micros=40_000_000,
                                                                             recommended_budget_amount_micros=60_000_000)))
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        self.assertEqual(_lines(out), [("Brand budget", "daily budget", "40.00 USD", "60.00 USD")])
        done, op = _confirm(ads, out, {BUDGET: ("campaign_budget", {"amount_micros": 60_000_000})})
        self.assertEqual((done["status"], op), ("APPLIED", {"resource_name": REC, "raise_budget_performance_too_low": {"new_budget_amount_micros": 60_000_000}}))

    def test_forecasting_and_marginal_roi_budgets_apply_googles_amount(self):
        for kind in ("FORECASTING_CAMPAIGN_BUDGET", "MARGINAL_ROI_CAMPAIGN_BUDGET"):
            rec = _rec(kind, NS(current_budget_amount_micros=40_000_000, recommended_budget_amount_micros=55_000_000))
            ads = RecFake(_state(), rec)
            out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
            self.assertEqual(_lines(out), [("Brand budget", "daily budget", "40.00 USD", "55.00 USD")], kind)
            self.assertEqual(_confirm(ads, out, {BUDGET: ("campaign_budget", {"amount_micros": 55_000_000})})[1], {"resource_name": REC}, kind)
            with self.assertRaisesRegex(ValueError, "its own amount"):
                _call(RecFake(_state(), rec), RecService(), operation="APPLY", items=[{"recommendation_id": "9", "amount": 70}])

    def test_move_unused_budget_moves_between_both_budgets(self):
        spare = f"customers/{CID}/campaignBudgets/23"
        state = _state()
        state[spare] = ("campaign_budget", {"name": "Spare budget", "amount_micros": 100_000_000})
        rec = _rec("MOVE_UNUSED_BUDGET", NS(excess_campaign_budget=spare, budget_recommendation=NS(
            current_budget_amount_micros=40_000_000, recommended_budget_amount_micros=55_000_000)))
        ads = RecFake(state, rec)
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        self.assertEqual(_lines(out), [("Spare budget", "daily budget", "100.00 USD", "85.00 USD"),
                                       ("Brand budget", "daily budget", "40.00 USD", "55.00 USD")])
        done, op = _confirm(ads, out, {spare: ("campaign_budget", {"amount_micros": 85_000_000}), BUDGET: ("campaign_budget", {"amount_micros": 55_000_000})})
        self.assertEqual((done["status"], op), ("APPLIED", {"resource_name": REC, "move_unused_budget": {"budget_micros_to_move": 15_000_000}}))

    def test_forecasting_set_target_cpa_leaves_a_later_budget_as_a_note(self):
        rec = _rec("FORECASTING_SET_TARGET_CPA", NS(recommended_target_cpa_micros=90_000_000, campaign_budget=NS(
            current_amount_micros=40_000_000, recommended_new_amount_micros=60_000_000, new_start_date="2026-12-20")))
        out = _preview(_state(), rec)
        self.assertEqual(_lines(out), [("Brand", "Target CPA", "80.00 USD", "90.00 USD")])
        self.assertIn("60.00 USD from 2026-12-20", out["change_items"][0]["warnings"][0])
        _, op = _confirm(RecFake(_state(), rec), out, {CAMP: ("campaign", {"maximize_conversions.target_cpa_micros": 90_000_000})})
        self.assertEqual(op["forecasting_set_target_cpa"], {"target_cpa_micros": 90_000_000,
                                                            "campaign_budget_amount_micros": 40_000_000})  # kept as it is
        state = _state()  # a total budget reads no daily amount: no zero budget is ever sent
        state[BUDGET][1].update({"amount_micros": 0, "total_amount_micros": 900_000_000})
        out = _preview(state, rec)
        self.assertIn("total budget", " ".join(out["change_items"][0]["warnings"]))
        _, op = _confirm(RecFake(state, rec), out, {CAMP: ("campaign", {"maximize_conversions.target_cpa_micros": 90_000_000})})
        self.assertEqual(op["forecasting_set_target_cpa"], {"target_cpa_micros": 90_000_000})

    def test_forecasting_set_target_roas(self):
        state = _state()
        state[CAMP][1].update({"bidding_strategy_type": "MAXIMIZE_CONVERSION_VALUE", "maximize_conversion_value.target_roas": 3.0})
        rec = _rec("FORECASTING_SET_TARGET_ROAS", NS(recommended_target_roas=4.0, campaign_budget=NS(
            current_amount_micros=40_000_000, recommended_new_amount_micros=50_000_000, new_start_date="")))
        ads = RecFake(state, rec)
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        self.assertEqual(_lines(out), [("Brand", "Target ROAS", "300%", "400%"), ("Brand budget", "daily budget", "40.00 USD", "50.00 USD")])
        _, op = _confirm(ads, out, {})
        self.assertEqual(op, {"resource_name": REC, "forecasting_set_target_roas": {"target_roas": 4.0, "campaign_budget_amount_micros": 50_000_000}})

    def test_target_roas_opt_in_switches_and_raises_the_budget_when_google_says_so(self):
        rec = _rec("TARGET_ROAS_OPT_IN", NS(recommended_target_roas=5.0, required_campaign_budget_amount_micros=50_000_000))
        ads = RecFake(_state(), rec)
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        self.assertEqual(_lines(out), [("Brand", "Bid strategy", "Maximize conversions", "Maximize conversion value"),
                                       ("Brand", "Target ROAS", "not set", "500%"), ("Brand budget", "daily budget", "40.00 USD", "50.00 USD")])
        _, op = _confirm(ads, out, {})
        self.assertEqual(op, {"resource_name": REC, "target_roas_opt_in": {"target_roas": 5.0, "new_campaign_budget_amount_micros": 50_000_000}})

    def test_bid_strategy_opt_ins_switch_the_strategy_and_keep_the_budget(self):
        for kind, word in (("MAXIMIZE_CONVERSIONS_OPT_IN", "Maximize conversions"), ("MAXIMIZE_CLICKS_OPT_IN", "Maximize clicks"),
                           ("MAXIMIZE_CONVERSION_VALUE_OPT_IN", "Maximize conversion value")):
            state = _state()
            state[CAMP][1]["bidding_strategy_type"] = "MANUAL_CPC"
            out = _preview(state, _rec(kind, NS(recommended_budget_amount_micros=70_000_000)))
            self.assertEqual(_lines(out), [("Brand", "Bid strategy", "Manual CPC", word)], kind)
            self.assertIn("70.00 USD", out["change_items"][0]["warnings"][0])

    def test_maximize_conversions_opt_in_confirms_the_switch(self):
        state = _state()
        state[CAMP][1]["bidding_strategy_type"] = "MANUAL_CPC"
        ads = RecFake(state, _rec("MAXIMIZE_CONVERSIONS_OPT_IN", NS(recommended_budget_amount_micros=0)))
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        done, op = _confirm(ads, out, {CAMP: ("campaign", {"bidding_strategy_type": "MAXIMIZE_CONVERSIONS"})})
        self.assertEqual((done["status"], op), ("APPLIED", {"resource_name": REC}))

    def test_search_partners_opt_in(self):
        state = _state()
        state[CAMP][1]["network_settings.target_search_network"] = False
        ads = RecFake(state, _rec("SEARCH_PARTNERS_OPT_IN", NS()))
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        self.assertEqual(_lines(out), [("Brand", "search partners", "off", "on")])
        done, _ = _confirm(ads, out, {CAMP: ("campaign", {"network_settings.target_search_network": True})})
        self.assertEqual(done["status"], "APPLIED")

    def test_display_expansion_opt_in(self):
        state = _state()
        state[CAMP][1]["network_settings.target_content_network"] = False
        self.assertEqual(_lines(_preview(state, _rec("DISPLAY_EXPANSION_OPT_IN", NS()))), [("Brand", "Display network", "off", "on")])

    def test_optimize_ad_rotation(self):
        state = _state()
        state[AG1] = ("ad_group", {"name": "Shoes", "campaign": CAMP, "ad_rotation_mode": "ROTATE_FOREVER"})
        out = _preview(state, _rec("OPTIMIZE_AD_ROTATION", NS(), ad_group=AG1))
        self.assertEqual(_lines(out), [("Shoes", "ad rotation", "Rotate evenly", "Optimize (best ads shown more often)")])

    def test_performance_max_final_url_opt_in(self):
        state = _state()
        state[CAMP][1]["asset_automation_settings"] = [{"asset_automation_type": "TEXT_ASSET_AUTOMATION", "asset_automation_status": "OPTED_IN"}]
        out = _preview(state, _rec("PERFORMANCE_MAX_FINAL_URL_OPT_IN", NS()))
        self.assertEqual(_lines(out)[0][1:], ("Asset optimization", "text customization on", "text customization on, final URL expansion on"))

    def test_keyword_adds_googles_keyword_to_its_ad_group_and_reads_it_back(self):
        state = _state()
        state[AG1] = ("ad_group", {"name": "Shoes", "campaign": CAMP})
        rec = _rec("KEYWORD", NS(keyword=_kw("trail shoes", "PHRASE"), recommended_cpc_bid_micros=1_000_000), ad_group=AG1)
        ads = RecFake(state, rec)
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        self.assertEqual([(line["primary_key_readable"], line["field_readable"], line["value_readable"]) for line in out["change_items"]],
                         [('"trail shoes" in ad group "Shoes"', "keyword", "trail shoes"), ('"trail shoes" in ad group "Shoes"', "match type", "Phrase")])
        self.assertIn("enabled", out["change_items"][0]["warnings"][0])
        made = f"customers/{CID}/adGroupCriteria/31~77"
        done, op = _confirm(ads, out, {made: ("ad_group_criterion", {"ad_group": AG1, "keyword.text": "trail shoes", "keyword.match_type": "PHRASE"})})
        self.assertEqual(op, {"resource_name": REC, "keyword": {"ad_group": AG1, "match_type": "PHRASE"}})
        self.assertEqual((done["status"], done["results"][0]["item_key"]), ("APPLIED", made))

    def test_broad_match_reads_the_keywords_and_adds_a_broad_copy_of_each(self):
        state = _state()
        state[AG1] = ("ad_group", {"name": "Shoes", "campaign": CAMP})
        for n, (text, match) in enumerate((("trail shoes", "PHRASE"), ("red shoes", "EXACT"), ("socks", "PHRASE")), 1):
            state[f"customers/{CID}/adGroupCriteria/31~{n}"] = ("ad_group_criterion", {
                "campaign": CAMP, "ad_group": AG1, "keyword.text": text, "keyword.match_type": match})
        block = NS(keyword=[_kw("trail shoes", "PHRASE"), _kw("red shoes", "EXACT")], suggested_keywords_count=2,
                   campaign_keywords_count=3, required_campaign_budget_amount_micros=0)
        out = _preview(state, _rec("USE_BROAD_MATCH_KEYWORD", block))
        self.assertEqual([(line["primary_key_readable"], line["value_readable"]) for line in out["change_items"] if line["field_readable"] == "match type"],
                         [('"trail shoes" in ad group "Shoes"', "Broad"), ('"red shoes" in ad group "Shoes"', "Broad")])
        self.assertIn("keeps the phrase keyword", out["change_items"][0]["warnings"][0])

    def test_broad_match_with_only_a_sample_is_refused(self):
        block = NS(keyword=[_kw("trail shoes", "PHRASE")], suggested_keywords_count=4, campaign_keywords_count=6,
                   required_campaign_budget_amount_micros=0)
        with self.assertRaisesRegex(ValueError, "only 1 of the 4 keywords"):
            _preview(_state(), _rec("USE_BROAD_MATCH_KEYWORD", block))

    def test_responsive_search_ad_asset_adds_googles_headlines_to_the_ad(self):
        ad = f"customers/{CID}/ads/55"
        state = _state()
        state[AG1] = ("ad_group", {"name": "Shoes", "campaign": CAMP})
        state[ad] = ("ad", {"responsive_search_ad.headlines": ["Shoes", "Trail"]})
        rsa = NS(headlines=[NS(text="Shoes", pinned_field=None), NS(text="Trail", pinned_field=None)], descriptions=[NS(text="Run more", pinned_field=None)])
        rec = _rec("RESPONSIVE_SEARCH_AD_ASSET", NS(current_ad=NS(resource_name=ad, id=55, responsive_search_ad=rsa),
                                                    recommended_assets=NS(responsive_search_ad=NS(headlines=[NS(text="Free returns", pinned_field=None)], descriptions=[]))),
                   ad_group=AG1)
        self.assertEqual(_lines(_preview(state, rec)), [('Ad in ad group "Shoes"', "headlines", "Shoes | Trail", "Shoes | Trail | Free returns")])

    def test_creates_type_preview_marks_makes_new(self):
        ad = f"customers/{CID}/ads/55"
        state = _state()
        state[AG1] = ("ad_group", {"name": "Shoes", "campaign": CAMP})
        state[ad] = ("ad", {"responsive_search_ad.headlines": ["Shoes", "Trail"]})
        rsa = NS(headlines=[NS(text="Shoes", pinned_field=None)], descriptions=[])
        rec = _rec("RESPONSIVE_SEARCH_AD_ASSET", NS(current_ad=NS(resource_name=ad, id=55, responsive_search_ad=rsa),
                                                    recommended_assets=NS(responsive_search_ad=NS(headlines=[NS(text="Free returns", pinned_field=None)], descriptions=[]))),
                   ad_group=AG1)
        out = _preview(state, rec)
        self.assertEqual(out["change_items"][0]["operation"], "UPDATE")
        self.assertTrue(all(line.get("makes_new") is True for line in out["change_items"]))

    def test_plain_type_has_no_makes_new(self):
        out = _preview(_state(), _rec("RAISE_BUDGET_PERFORMANCE_TOO_LOW", NS(current_budget_amount_micros=40_000_000,
                                                                              recommended_budget_amount_micros=52_000_000)))
        self.assertTrue(out["change_items"])
        self.assertFalse(any(line.get("makes_new") for line in out["change_items"]))

    def test_improve_ad_strength_replaces_the_text_and_an_empty_suggestion_is_refused(self):
        ad = f"customers/{CID}/ads/55"
        state = _state()
        state[ad] = ("ad", {"responsive_search_ad.headlines": ["Shoes"], "responsive_search_ad.descriptions": ["Run"]})
        current = NS(resource_name=ad, id=55, responsive_search_ad=NS(headlines=[], descriptions=[]))
        better = NS(responsive_search_ad=NS(headlines=[NS(text="Shoes", pinned_field=None), NS(text="Trail shoes", pinned_field=None)], descriptions=[]))
        out = _preview(state, _rec("RESPONSIVE_SEARCH_AD_IMPROVE_AD_STRENGTH", NS(current_ad=current, recommended_ad=better)))
        self.assertEqual(_lines(out), [("Ad", "headlines", "Shoes", "Shoes | Trail shoes")])
        empty = NS(current_ad=current, recommended_ad=NS(responsive_search_ad=NS(headlines=[], descriptions=[])))
        with self.assertRaisesRegex(ValueError, "came back empty"):
            _preview(state, _rec("RESPONSIVE_SEARCH_AD_IMPROVE_AD_STRENGTH", empty))

    def test_callout_asset_adds_the_callouts_google_lists_to_the_campaign(self):
        callouts = [NS(callout_asset=NS(callout_text="Free shipping")), NS(callout_asset=NS(callout_text="24/7 support"))]
        rec = _rec("CALLOUT_ASSET", NS(recommended_campaign_callout_assets=callouts, recommended_customer_callout_assets=[]))
        ads = RecFake(_state(), rec)
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        self.assertEqual([(line["entity_readable"], line["value_readable"]) for line in out["change_items"]],
                         [("Callout", "Free shipping"), ("Callout", "24/7 support")])
        self.assertIn('campaign "Brand"', out["change_items"][0]["warnings"][0])
        _, op = _confirm(ads, out, {})
        self.assertEqual(op["callout_asset"]["ad_asset_apply_parameters"]["scope"], "CAMPAIGN")
        self.assertEqual(op["callout_asset"]["ad_asset_apply_parameters"]["new_assets"], callouts)

    def test_account_level_suggestions_left_out_are_said(self):
        callouts = [NS(callout_asset=NS(callout_text="Free shipping"))]
        account = [NS(callout_asset=NS(callout_text="Price match")), NS(callout_asset=NS(callout_text="Since 1990"))]
        out = _preview(_state(), _rec("CALLOUT_ASSET", NS(recommended_campaign_callout_assets=callouts,
                                                          recommended_customer_callout_assets=account)))
        self.assertEqual([line["value_readable"] for line in out["change_items"]], ["Free shipping"])
        self.assertIn('Google also suggests 2 callouts for every campaign in the account ("Price match", "Since 1990"); '
                      "those aren't added here", " ".join(out["change_items"][0]["warnings"]))

    def test_a_strategy_opt_in_on_a_portfolio_campaign_is_refused(self):
        state = _state()
        port = f"customers/{CID}/biddingStrategies/5"
        state[CAMP][1]["bidding_strategy"] = port
        state[port] = ("bidding_strategy", {"name": "Brand ROAS"})
        for rec in (_rec("MAXIMIZE_CONVERSIONS_OPT_IN", NS(recommended_budget_amount_micros=0)),
                    _rec("TARGET_CPA_OPT_IN", NS(recommended_target_cpa_micros=50_000_000)),
                    _rec("TARGET_ROAS_OPT_IN", NS(recommended_target_roas=5.0, required_campaign_budget_amount_micros=0))):
            with self.subTest(kind=rec.type_.name), self.assertRaisesRegex(ValueError, '"Brand ROAS".*manage_bid_strategies'):
                _preview(state, rec)

    def test_google_refusing_the_whole_apply_is_not_applied(self):
        from tests.test_engine import _google_refusal

        callouts = [NS(callout_asset=NS(callout_text="Free shipping"))]
        ads = RecFake(_state(), _rec("CALLOUT_ASSET", NS(recommended_campaign_callout_assets=callouts,
                                                         recommended_customer_callout_assets=[])))
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        refused = RecService()

        def refuse(request):
            raise _google_refusal(("This recommendation is no longer valid.", None, None, None))

        refused.apply_recommendation = refuse
        done = _call(ads, refused, operation="APPLY", items=[{"recommendation_id": "9"}], validate_only=False,
                     checksum=out["checksum"])
        self.assertEqual((done["status"], done["results"][0]["outcome"]), ("NOT_APPLIED", "not_applied"))
        self.assertIn("no longer valid", done["results"][0]["reason"])

    def test_sitelink_asset_on_the_account(self):
        links = [NS(sitelink_asset=NS(link_text="Sale", description1="Up to 50% off", description2=""), final_urls=["https://x.test/sale"])]
        rec = _rec("SITELINK_ASSET", NS(recommended_campaign_sitelink_assets=[], recommended_customer_sitelink_assets=links))
        out = _preview(_state(), rec)
        self.assertEqual([(line["field_readable"], line["value_readable"]) for line in out["change_items"]],
                         [("sitelink text", "Sale"), ("description line 1", "Up to 50% off"), ("landing page", "https://x.test/sale")])
        self.assertIn("every campaign in the account", out["change_items"][0]["warnings"][0])

    def test_googles_opaque_ids_and_resource_names_are_accepted(self):
        self.assertEqual(manage_recommendations._resource(CID, "AbC-12_x~9"), f"customers/{CID}/recommendations/AbC-12_x~9")
        self.assertEqual(manage_recommendations._resource(CID, REC), REC)
        with self.assertRaisesRegex(ValueError, "recommendation_id"):
            manage_recommendations._resource(CID, "x' OR 1=1")

    def test_dismiss_any_type(self):
        rec = _rec("SITELINK_ASSET")
        out = _call(RecFake({REC: ("recommendation", {"dismissed": False})}, rec), RecService(), operation="DISMISS",
                    items=[{"recommendation_id": "9"}])
        self.assertEqual([(line["field_readable"], line["original_value_readable"], line["value_readable"])
                          for line in out["change_items"]], [("status", "active", "dismissed")])

    def test_a_created_ad_settles_applied_on_googles_answer(self):
        ad = NS(responsive_search_ad=NS(headlines=[NS(text="Shoes", pinned_field=None)], descriptions=[NS(text="Run", pinned_field=None)]))
        ads = RecFake(_state(), _rec("RESPONSIVE_SEARCH_AD", NS(ad=ad), ad_group=AG1))
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        done, op = _confirm(ads, out, {})
        self.assertEqual((done["status"], op), ("APPLIED", {"resource_name": REC, "responsive_search_ad": {"ad": ad}}))
        self.assertEqual(done["results"][0]["note"], f"{manage_recommendations.ADDED} Google no longer offers the recommendation.")

    def test_a_suggested_ads_landing_page_and_paths_are_shown_and_checked(self):
        def rec(url):
            ad = NS(final_urls=[url], responsive_search_ad=NS(
                headlines=[NS(text="Shoes", pinned_field=None)], descriptions=[NS(text="Run", pinned_field=None)],
                path1="shoes", path2=""))
            return _rec("RESPONSIVE_SEARCH_AD", NS(ad=ad), ad_group=AG1)

        ads = RecFake(_state(), rec("https://example.com/shoes"))
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        shown = {line["field_readable"]: line["value_readable"] for line in out["change_items"]}
        self.assertEqual((shown["landing page"], shown["path 1"]), ("https://example.com/shoes", "shoes"))
        self.assertNotIn("path 2", shown)
        ads.recs = [rec("https://example.com/sale")]  # Google's suggestion changed after the person saw it
        done = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}], validate_only=False,
                     checksum=out["checksum"])
        self.assertEqual(done["status"], "STALE")

    def test_added_callouts_settle_applied_even_while_the_recommendation_is_still_offered(self):
        callouts = [NS(callout_asset=NS(callout_text="Free shipping"))]
        ads = RecFake(_state(), _rec("CALLOUT_ASSET", NS(recommended_campaign_callout_assets=callouts, recommended_customer_callout_assets=[])))
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        recs = RecService()  # Google accepts; the recommendation still reads back as offered
        done = _call(ads, recs, operation="APPLY", items=[{"recommendation_id": "9"}], validate_only=False, checksum=out["checksum"])
        self.assertEqual(done["status"], "APPLIED")
        self.assertEqual(done["results"][0]["note"], manage_recommendations.ADDED)

    def test_a_lost_send_is_unknown(self):
        callouts = [NS(callout_asset=NS(callout_text="Free shipping"))]
        ads = RecFake(_state(), _rec("CALLOUT_ASSET", NS(recommended_campaign_callout_assets=callouts, recommended_customer_callout_assets=[])))
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        recs = RecService()

        def lost(request):
            raise ConnectionError("connection reset")

        recs.apply_recommendation = lost
        done = _call(ads, recs, operation="APPLY", items=[{"recommendation_id": "9"}], validate_only=False, checksum=out["checksum"])
        self.assertEqual((done["status"], done["results"][0]["outcome"]), ("UNKNOWN", "unknown"))

    def test_a_refused_apply_is_not_applied(self):
        callouts = [NS(callout_asset=NS(callout_text="Free shipping"))]
        ads = RecFake(_state(), _rec("CALLOUT_ASSET", NS(recommended_campaign_callout_assets=callouts, recommended_customer_callout_assets=[])))
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        refused = RecService()
        refused.apply_recommendation = lambda request: NS(results=[], partial_failure_error=None)
        with mock.patch.object(manage_recommendations._engine, "_partial_failures", return_value=({0: "Google refused it."}, "")):
            done = _call(ads, refused, operation="APPLY", items=[{"recommendation_id": "9"}], validate_only=False, checksum=out["checksum"])
        self.assertEqual((done["status"], done["results"][0]["reason"]), ("NOT_APPLIED", "Google refused it."))

    def test_bid_too_low_settles_applied_while_google_finishes_it(self):
        ads = RecFake(_state(), _rec("RAISE_TARGET_CPA_BID_TOO_LOW", NS(recommended_target_multiplier=1.5)))
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        done, _ = _confirm(ads, out, {})  # the target still reads 80: Google hasn't finished
        self.assertEqual((done["status"], done["results"][0]["note"]),
                         ("APPLIED", f"{manage_recommendations.FINISHING} Google no longer offers the recommendation."))

    def test_a_keyword_the_read_cant_find_is_unknown(self):
        state = _state()
        state[AG1] = ("ad_group", {"name": "Shoes", "campaign": CAMP})
        ads = RecFake(state, _rec("KEYWORD", NS(keyword=_kw("trail shoes", "PHRASE")), ad_group=AG1))
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        done, _ = _confirm(ads, out, {})  # Google accepted, but no keyword reads back
        self.assertEqual((done["status"], done["results"][0]["outcome"]), ("UNKNOWN", "unknown"))
        self.assertIn("could not be found to read back", done["results"][0]["reason"])
        ads.refuse, ads.gone = "ad_group_criterion", False  # the finding read itself fails: still unknown, never applied
        done, _ = _confirm(ads, out, {})
        self.assertEqual(done["results"][0]["outcome"], "unknown")

    def test_an_ad_settled_by_googles_answer_never_spoils_a_keywords_read_back(self):
        rec2 = f"customers/{CID}/recommendations/10"
        state = _state()
        state[AG1] = ("ad_group", {"name": "Shoes", "campaign": CAMP})
        ad = NS(responsive_search_ad=NS(headlines=[NS(text="Shoes", pinned_field=None)], descriptions=[]))
        recs = [_rec("RESPONSIVE_SEARCH_AD", NS(ad=ad), ad_group=AG1),
                _rec("KEYWORD", NS(keyword=_kw("trail shoes", "PHRASE")), ad_group=AG1, resource_name=rec2)]
        ads = RecFake(state, recs)
        ads.refuse = "ad_group_ad"  # a read-back probe of the ad (named by the recommendation) would raise
        items = [{"recommendation_id": "9"}, {"recommendation_id": "10"}]
        out = _call(ads, RecService(), operation="APPLY", items=items)
        made = f"customers/{CID}/adGroupCriteria/31~77"
        service = RecService()

        def apply(request):
            ads.state[made] = ("ad_group_criterion", {"ad_group": AG1, "keyword.text": "trail shoes", "keyword.match_type": "PHRASE"})
            return NS(results=[NS(resource_name=REC), NS(resource_name=rec2)], partial_failure_error=None)

        service.apply_recommendation = apply
        done = _call(ads, service, operation="APPLY", items=items, validate_only=False, checksum=out["checksum"])
        self.assertEqual([r["outcome"] for r in done["results"]], ["applied", "applied"])
        self.assertEqual(done["results"][1]["item_key"], made)

    def test_optimize_for_new_customers_on_an_account_with_the_goal(self):
        goal = f"customers/{CID}/goals/5"
        config = f"customers/{CID}/campaignGoalConfigs/11~5"
        state = _state()
        state[goal] = ("goal", {"goal_type": "NEW_CUSTOMER_ACQUISITION", GOAL_VALUE: 50.0,
                                "new_customer_acquisition_goal_settings.value_settings.value_multiplier": 0.0})
        ads = RecFake(state, _rec("OPTIMIZE_FOR_NEW_CUSTOMERS", NS(recommended_incremental_conversion_value=119.90155758210959)))
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        self.assertEqual(_lines(out), [("New customer acquisition goal", "value of a new customer", "50.00 USD", "119.90 USD"),
                                       ("Brand", "customer acquisition", "", "bid higher for new customers")])
        self.assertIn("every campaign bidding for new customers", out["change_items"][0]["warnings"][0])
        self.assertIn("Turns on bidding for new customers", out["change_items"][1]["warnings"][0])
        self.assertTrue(recommendation_types.load()["OPTIMIZE_FOR_NEW_CUSTOMERS"]["creates"])
        done, op = _confirm(ads, out, {goal: ("goal", {GOAL_VALUE: 119.9}),
                                       config: ("campaign_goal_config", {"campaign": CAMP, "goal": goal, GOAL_OPTION: "TARGET_ALL"})})
        self.assertEqual(op, {"resource_name": REC, "optimize_for_new_customers": {"account_default_incremental_conversion_value": 119.9}})
        self.assertEqual([(r["outcome"], r["item_key"]) for r in done["results"]], [("applied", goal), ("applied", config)])
        self.assertNotIn("note", done["results"][0])

    def test_optimize_for_new_customers_sets_up_the_goal_when_missing(self):
        goal = f"customers/{CID}/goals/6"
        ads = RecFake(_state(), _rec("OPTIMIZE_FOR_NEW_CUSTOMERS", NS(recommended_incremental_conversion_value=20.0)))
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        self.assertEqual([line[1:] for line in _lines(out)], [("value of a new customer", "", "20.00 USD"),
                                                              ("customer acquisition", "", "bid higher for new customers")])
        self.assertIn("Google sets it up", out["change_items"][0]["warnings"][0])
        done, _ = _confirm(ads, out, {goal: ("goal", {"goal_type": "NEW_CUSTOMER_ACQUISITION", GOAL_VALUE: 20.0}),
                                      f"customers/{CID}/campaignGoalConfigs/11~6": ("campaign_goal_config", {
                                          "campaign": CAMP, "goal": goal, GOAL_OPTION: "TARGET_ALL"})})
        self.assertEqual(done["status"], "APPLIED")

    def test_dynamic_image_extension_opt_in_turns_on_landing_page_images(self):
        state = _state()
        state[CAMP][1]["asset_automation_settings"] = []
        ads = RecFake(state, _rec("DYNAMIC_IMAGE_EXTENSION_OPT_IN", NS()))
        out = _call(ads, RecService(), operation="APPLY", items=[{"recommendation_id": "9"}])
        self.assertEqual(_lines(out), [("Brand", "Asset optimization", "none", "landing page images on")])
        on = [{"asset_automation_type": "GENERATE_IMAGE_EXTRACTION", "asset_automation_status": "OPTED_IN"}]
        done, op = _confirm(ads, out, {CAMP: ("campaign", {"asset_automation_settings": on})})
        self.assertEqual((done["status"], op), ("APPLIED", {"resource_name": REC}))

if __name__ == "__main__":
    unittest.main()
