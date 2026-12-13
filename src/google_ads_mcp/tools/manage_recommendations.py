"""Tool: manage_recommendations — apply or dismiss Google's recommendations.

Google's ApplyRecommendation has no dry run, so a type is applied only when reads before the apply show every value it
changes (Qore notes research/14). The preview is built from those reads (the recommendation, then what it changes:
every target a multiplier touches, the keywords, the budgets, the ad, the assets), the apply passes exactly the
previewed values, and the after-read checks them, as for every other change. ``recommendation_types.yaml`` says per
v26 type whether it applies, why not, what it reads and whether it makes something new; ``PLANS`` holds the applied
ones. Dismiss works for any type.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from mcp.types import TextContent, Tool

from .. import settings
from . import _area, _engine, manage_budgets, recommendation_types
from ._engine import ItemChange
from .manage_ad_groups import LABELS as AD_GROUP_LABELS
from .manage_campaigns import LABELS as CAMPAIGN_LABELS
from .manage_campaigns import TARGET_PATHS
from .manage_customer_goals import _account_goals
from .manage_keywords import LABELS as KEYWORD_LABELS

#: A multiplier on targets: (its apply parameter, cpa | roas). Google multiplies the campaign's target and each ad
#: group's own; a portfolio's target is refused (manage_bid_strategies).
MULTIPLIERS = {
    "LOWER_TARGET_ROAS": ("target_roas_multiplier", "roas"),
    "RAISE_TARGET_CPA": ("target_cpa_multiplier", "cpa"),
    "RAISE_TARGET_CPA_BID_TOO_LOW": ("target_multiplier", "cpa"),
    "RAISE_TARGET_CPA_PERFORMANCE_BID_TOO_LOW": ("target_cpa_multiplier", "cpa"),
    "LOWER_TARGET_ROAS_PERFORMANCE_BID_TOO_LOW": ("target_roas_multiplier", "roas"),
}
#: A bid strategy switch with no parameters -> the strategy Google reads back.
OPT_INS = {"MAXIMIZE_CONVERSIONS_OPT_IN": "MAXIMIZE_CONVERSIONS", "MAXIMIZE_CONVERSION_VALUE_OPT_IN": "MAXIMIZE_CONVERSION_VALUE",
           "MAXIMIZE_CLICKS_OPT_IN": "TARGET_SPEND"}
#: An on/off with no parameters -> (resource, field, the value applying sets).
SWITCHES = {"SEARCH_PARTNERS_OPT_IN": ("campaign", "network_settings.target_search_network", True),
            "DISPLAY_EXPANSION_OPT_IN": ("campaign", "network_settings.target_content_network", True),
            "OPTIMIZE_AD_ROTATION": ("ad_group", "ad_rotation_mode", "OPTIMIZE")}
#: A campaign asset automation Google turns on -> its answer key in settings.AUTOMATION.
AUTOMATIONS = {"PERFORMANCE_MAX_FINAL_URL_OPT_IN": "final_url_expansion", "DYNAMIC_IMAGE_EXTENSION_OPT_IN": "landing_page_images"}
#: An asset type -> (its word, the fields shown on each new asset).
ASSETS = {"CALLOUT_ASSET": ("callout", ("callout_asset.callout_text",)),
          "SITELINK_ASSET": ("sitelink", ("sitelink_asset.link_text", "sitelink_asset.description1",
                                          "sitelink_asset.description2", "final_urls"))}
ASSET_LABELS = {"callout_asset.callout_text": "callout", "sitelink_asset.link_text": "sitelink text",
                "sitelink_asset.description1": "description line 1", "sitelink_asset.description2": "description line 2",
                "final_urls": "landing page"}
RSA_LABELS = {"responsive_search_ad.headlines": "headlines", "responsive_search_ad.descriptions": "descriptions"}
#: What else a suggested new ad carries (sent whole with the apply): shown, and so in the checksum.
NEW_AD_LABELS = {"ad.final_urls": "landing page", "ad.responsive_search_ad.path1": "path 1",
                 "ad.responsive_search_ad.path2": "path 2"}
TARGET_LABEL = {"cpa": "Target CPA", "roas": "Target ROAS"}
#: The result note on something an apply made that no read finds (its ad, asset, a goal): Google accepting it settles it.
ADDED = "Google added it; it shows in the account within a few minutes."
#: The result note on a change Google finishes after it answers.
FINISHING = "Google finishes this change within a few minutes; read it again then."
AD_GROUP_TARGET = {"cpa": "target_cpa_micros", "roas": "target_roas"}

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {}  # applies or dismisses Google's recommendations, not settings a person picks

TOOL = Tool(
    name="manage_recommendations",
    description=(
        "Google's recommendations (list them with search on resource 'recommendation'). APPLY items "
        "[{recommendation_id, amount?}] for the types whose change can be shown first: " + ", ".join(recommendation_types.applied())
        + ". The preview reads what it changes (every target a multiplier touches, the keywords, budgets, ad or assets) "
        "and shows before and after. Other types are refused with the reason and the tool that makes the change; a "
        "portfolio's target is changed with manage_bid_strategies. Keywords, ad text and assets Google adds go live "
        "enabled. amount overrides a CAMPAIGN_BUDGET or RAISE_BUDGET_PERFORMANCE_TOO_LOW recommendation's amount (account "
        "currency). DISMISS items [{recommendation_id}] works for any type." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["APPLY", "DISMISS"]},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"recommendation_id": {"type": "string"}, "amount": {"type": "number"}},
                    "required": ["recommendation_id"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "operation", "items"],
    },
)


def _resource(cid: str, value: Any) -> str:
    """A recommendation's resource name from Google's id (opaque text) or the full resource name."""
    text = str(value or "").strip()
    prefix = f"customers/{cid}/recommendations/"
    rid = text.removeprefix(prefix)
    if not rid or not all(ch.isalnum() or ch in "-_~" for ch in rid):
        raise ValueError("recommendation_id must be the id Google gives (letters, digits, - _ ~) or its resource name.")
    return prefix + rid


def _search(client: Any, cid: str, query: str) -> list[Any]:
    return list(client.get_service("GoogleAdsService").search(customer_id=cid, query=query))


def _read(client: Any, cid: str, rn: str) -> Any:
    base = ("SELECT recommendation.resource_name, recommendation.type, recommendation.campaign, recommendation.campaign_budget, "
            f"recommendation.ad_group, recommendation.dismissed FROM recommendation WHERE recommendation.resource_name = '{rn}'")
    rows = _search(client, cid, base)
    if not rows:
        raise ValueError(f"Recommendation {rn} is not offered on this account (any more).")
    return rows[0].recommendation


def _block(client: Any, cid: str, rec: Any) -> Any:
    """The type's own block (``<type>_recommendation``); None when Google gives none. Its sub-fields can't be selected
    one by one."""
    field = f"{str(_engine._plain(rec.type_)).lower()}_recommendation"
    rows = _search(client, cid, f"SELECT recommendation.{field} FROM recommendation WHERE recommendation.resource_name = '{rec.resource_name}'")
    return getattr(rows[0].recommendation, field, None) if rows else None


def _text(value: str) -> str:
    """A text value inside a GAQL string literal."""
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


def _portfolio_refusal(name: str) -> ValueError:
    return ValueError(f"The campaign uses the portfolio bid strategy \"{name}\", shared with other campaigns, so this target is "
                      "the portfolio's: set it with manage_bid_strategies (UPDATE the portfolio; its preview lists every "
                      "campaign on it), then dismiss this recommendation.")


def _own_strategy(client: Any, cid: str, campaign: str) -> None:
    """Refuse a switch of a campaign on a portfolio: it would leave the portfolio, which is manage_bid_strategies'."""
    portfolio = str(_area.current(client, cid, "campaign", campaign, ["bidding_strategy"]).get("bidding_strategy") or "")
    if portfolio:
        name = _area.names(client, cid, [portfolio]).get(portfolio, portfolio.rsplit("/", 1)[-1])
        raise ValueError(f"The campaign uses the portfolio bid strategy \"{name}\", shared with other campaigns; this switch "
                         "would take it off the portfolio. Do that with manage_bid_strategies (DETACH, with the strategy "
                         "to use), then dismiss this recommendation.")


def _campaign_target(client: Any, cid: str, campaign: str, which: str) -> tuple[str, Any]:
    now = _area.current(client, cid, "campaign", campaign, ["bidding_strategy_type", "bidding_strategy", *[
        p for pair in TARGET_PATHS.values() for p in pair if p]])
    if now.get("bidding_strategy"):
        portfolio = str(now["bidding_strategy"])
        raise _portfolio_refusal(_area.names(client, cid, [portfolio]).get(portfolio, portfolio.rsplit("/", 1)[-1]))
    cpa_path, roas_path = TARGET_PATHS.get(str(now.get("bidding_strategy_type") or ""), (None, None))
    path = cpa_path if which == "cpa" else roas_path
    if not path:
        raise ValueError(f"The campaign's strategy has no target {which.upper()} to change.")
    return path, now.get(path)


def _budget(client: Any, cid: str, campaign_budget: str, amount: int) -> ItemChange:
    return manage_budgets.budget_change(client, cid, campaign_budget, {"amount": amount / 1_000_000})


def _budget_of(client: Any, cid: str, rec: Any) -> tuple[str, int]:
    """(the budget the recommendation is about, or its campaign's; its amount now)."""
    budget = str(rec.campaign_budget or "") or str(_area.current(client, cid, "campaign", str(rec.campaign), ["campaign_budget"]).get("campaign_budget") or "")
    if not budget:
        raise ValueError("The recommendation names no budget, so it can't be shown; change the budget with manage_budgets.")
    return budget, int(_area.current(client, cid, "campaign_budget", budget, ["amount_micros"]).get("amount_micros") or 0)


def _campaign(campaign: str, fields: dict[str, Any], warnings: list[str] | None = None) -> ItemChange:
    return ItemChange(resource="campaign", key=campaign, operation="UPDATE", fields=fields, entity="Campaign",
                      name_field="name", labels=CAMPAIGN_LABELS, warnings=warnings or [])


def _ad_group(ad_group: str, fields: dict[str, Any], warnings: list[str] | None = None) -> ItemChange:
    return ItemChange(resource="ad_group", key=ad_group, operation="UPDATE", fields=fields, entity="Ad group",
                      name_field="name", labels=AD_GROUP_LABELS, warnings=warnings or [])


def _times(now: Any, multiplier: float, which: str) -> Any:
    return round(now * multiplier) if which == "cpa" else round(float(now) * multiplier, 2)


Plan = tuple[list[ItemChange], dict[str, Any]]


def _plan_budget(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    block = _block(client, cid, rec)
    recommended = int(getattr(block, "recommended_budget_amount_micros", 0) or 0)
    budget, _ = _budget_of(client, cid, rec)
    param = {"CAMPAIGN_BUDGET": "campaign_budget", "RAISE_BUDGET_PERFORMANCE_TOO_LOW": "raise_budget_performance_too_low"}.get(kind)
    if item.get("amount") is not None and not param:
        raise ValueError(f"Google applies its own amount for a {_engine.lower_words(kind)} recommendation; to set another, change the budget with manage_budgets "
                         "and dismiss this recommendation.")
    amount = _area.micros(item["amount"]) if item.get("amount") is not None else recommended
    if not amount:
        raise ValueError("Google's recommendation shows no budget amount, so it isn't applied.")
    return [_budget(client, cid, budget, amount)], ({param: {"new_budget_amount_micros": amount}} if param else {})


def _plan_set_target(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    which = "cpa" if kind.endswith("CPA") else "roas"
    block = _block(client, cid, rec)
    target = int(block.recommended_target_cpa_micros) if which == "cpa" else float(block.recommended_target_roas)
    if not target:
        raise ValueError("Google's recommendation shows no target, so it isn't applied.")
    campaign = str(rec.campaign)
    path, _ = _campaign_target(client, cid, campaign, which)
    changes = [_campaign(campaign, {path: target})]
    params: dict[str, Any] = {"target_cpa_micros" if which == "cpa" else "target_roas": target}
    suggested = getattr(block, "campaign_budget", None)
    new_budget = int(getattr(suggested, "recommended_new_amount_micros", 0) or 0)
    start = str(getattr(suggested, "new_start_date", "") or "")
    if new_budget and new_budget != int(getattr(suggested, "current_amount_micros", 0) or 0):
        if start:  # a seasonal budget from a later date: a read now couldn't confirm it, so it is left to that day
            changes[0].warnings.append(f"Google also suggests a daily budget of {_engine.money(new_budget, currency)} from "
                                       f"{start}; that isn't applied here (change it then with manage_budgets).")
            # Sent as it is now, so Google's apply can't move the budget unseen. A total budget reads 0 as a daily
            # amount, and the apply has no total field (v26): nothing is sent for it, never a zero budget.
            today = _budget_of(client, cid, rec)[1]
            if today > 0:
                params["campaign_budget_amount_micros"] = today
            else:
                changes[0].warnings.append("The campaign's budget is a total budget, which this apply can't pin; check "
                                           "the budget in Google Ads after applying.")
        else:
            budget = str(rec.campaign_budget or "") or str(_area.current(client, cid, "campaign", campaign, ["campaign_budget"]).get("campaign_budget"))
            changes.append(_budget(client, cid, budget, new_budget))
            params["campaign_budget_amount_micros"] = new_budget
    return changes, {kind.lower(): params}


def _plan_target_cpa_opt_in(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    _own_strategy(client, cid, str(rec.campaign))
    target = int(_block(client, cid, rec).recommended_target_cpa_micros)
    return ([_campaign(str(rec.campaign), {"maximize_conversions.target_cpa_micros": target},
                       ["Switches the campaign to Maximize conversions with a target CPA."])],
            {"target_cpa_opt_in": {"target_cpa_micros": target}})


def _plan_target_roas_opt_in(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    _own_strategy(client, cid, str(rec.campaign))
    block = _block(client, cid, rec)
    roas = float(getattr(block, "recommended_target_roas", 0) or 0)
    if not roas:
        raise ValueError("Google's recommendation shows no target ROAS, so it isn't applied.")
    changes = [_campaign(str(rec.campaign), {"bidding_strategy_type": "MAXIMIZE_CONVERSION_VALUE",
                                             "maximize_conversion_value.target_roas": roas},
                         ["Switches the campaign to Maximize conversion value with a target ROAS."])]
    params: dict[str, Any] = {"target_roas": roas}
    required = int(getattr(block, "required_campaign_budget_amount_micros", 0) or 0)
    budget, now = _budget_of(client, cid, rec)
    if required > now:
        changes.append(_budget(client, cid, budget, required))
        params["new_campaign_budget_amount_micros"] = required
    return changes, {"target_roas_opt_in": params}


def _plan_multiplier(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    param, which = MULTIPLIERS[kind]
    block = _block(client, cid, rec)
    adjustment = getattr(block, "target_adjustment", None) or block
    shared = str(getattr(adjustment, "shared_set", "") or "")
    if shared:
        raise _portfolio_refusal(shared.rsplit("/", 1)[-1])
    multiplier = float(getattr(adjustment, "recommended_target_multiplier", 0) or 0)
    if not multiplier:
        raise ValueError("Google's recommendation shows no multiplier, so it isn't applied.")
    campaign = str(rec.campaign)
    path, now = _campaign_target(client, cid, campaign, which)
    note = f"Google multiplies every {TARGET_LABEL[which]} in the campaign by {multiplier}."
    if kind == "RAISE_TARGET_CPA_BID_TOO_LOW":
        note += " Google finishes this over a few minutes."
    tolerance = 10_000 if which == "cpa" else 0.01  # Google applies the multiplier itself and may round
    changes = []
    if now:
        changes.append(_campaign(campaign, {path: _times(now, multiplier, which)}, [note]))
    field = AD_GROUP_TARGET[which]
    rows = _search(client, cid, f"SELECT ad_group.resource_name, ad_group.{field} FROM ad_group WHERE campaign.resource_name = "
                                f"'{campaign}' AND ad_group.status != 'REMOVED' AND ad_group.{field} > 0")
    for row in rows:  # every ad group with its own target: Google multiplies those too
        own = getattr(row.ad_group, field, 0)
        if own:
            changes.append(_ad_group(row.ad_group.resource_name, {field: _times(own, multiplier, which)}, [note]))
    if not changes:
        raise ValueError("Neither the campaign nor its ad groups hold a target to multiply: set one with manage_campaigns "
                         "(target_cpa or target_roas), then dismiss this recommendation.")
    for change in changes:
        change.labels = {**change.labels, path: TARGET_LABEL[which], field: TARGET_LABEL[which]}
        change.tolerance = dict.fromkeys(change.fields, tolerance)
        if kind == "RAISE_TARGET_CPA_BID_TOO_LOW":  # asynchronous at Google: a read straight after can't settle it
            change.accepted_note = FINISHING
    return changes, {kind.lower(): {param: multiplier}}


def _plan_opt_in(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    _own_strategy(client, cid, str(rec.campaign))
    change = _campaign(str(rec.campaign), {"bidding_strategy_type": OPT_INS[kind]})
    change.shown_as = {"TARGET_SPEND": "Maximize clicks"}
    suggested = int(getattr(_block(client, cid, rec), "recommended_budget_amount_micros", 0) or 0)
    if suggested:
        change.warnings.append(f"Google suggests a daily budget of {_engine.money(suggested, currency)} with it; the budget "
                               "stays as it is (change it with manage_budgets).")
    return [change], {}


def _plan_switch(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    resource, path, value = SWITCHES[kind]
    key = str(rec.ad_group if resource == "ad_group" else rec.campaign) or ""
    if not key:
        raise ValueError(f"The recommendation names no {resource.replace('_', ' ')}, so it can't be shown.")
    change = (_ad_group if resource == "ad_group" else _campaign)(key, {path: value})
    change.shown_as = {"OPTIMIZE": "Optimize (best ads shown more often)", "ROTATE_FOREVER": "Rotate evenly"}
    return [change], {}


def _plan_automation(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    campaign = str(rec.campaign or "")
    if not campaign:
        raise ValueError("The recommendation names no campaign, so it can't be shown.")
    now = _area.current(client, cid, "campaign", campaign, ["asset_automation_settings"]).get("asset_automation_settings") or []
    return [_campaign(campaign, {"asset_automation_settings": settings.asset_automation({AUTOMATIONS[kind]: "OPTED_IN"}, now)})], {}


def _plan_move_unused_budget(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    block = _block(client, cid, rec)
    excess, constrained = str(getattr(block, "excess_campaign_budget", "") or ""), str(rec.campaign_budget or "")
    suggestion = getattr(block, "budget_recommendation", None)
    move = int(getattr(suggestion, "recommended_budget_amount_micros", 0) or 0) - int(getattr(suggestion, "current_budget_amount_micros", 0) or 0)
    if not excess or not constrained or move <= 0:
        raise ValueError("Google's recommendation doesn't show both budgets and the amount to move, so it isn't applied.")
    excess_now = int(_area.current(client, cid, "campaign_budget", excess, ["amount_micros"]).get("amount_micros") or 0)
    constrained_now = int(_area.current(client, cid, "campaign_budget", constrained, ["amount_micros"]).get("amount_micros") or 0)
    if excess_now - move <= 0:
        raise ValueError("Moving that much would leave the unspent budget at nothing; change the budgets with manage_budgets.")
    note = f"Moves {_engine.money(move, currency)} a day from one budget to the other."
    changes = [_budget(client, cid, excess, excess_now - move), _budget(client, cid, constrained, constrained_now + move)]
    for change in changes:
        change.warnings.append(note)
    return changes, {"move_unused_budget": {"budget_micros_to_move": move}}


def _new_keyword(cid: str, n: int, ad_group: str, text: str, match: str, where: str, warnings: list[str]) -> ItemChange:
    return ItemChange(resource="ad_group_criterion", key=f"customers/{cid}/adGroupCriteria/-{n}", operation="CREATE",
                      fields={"ad_group": ad_group, "keyword.text": text, "keyword.match_type": match}, entity="Keyword",
                      name=f'"{text}" in {where}', labels=KEYWORD_LABELS, warnings=warnings)


LIVE_AT_ONCE = "Google adds it enabled, so it can serve at once."


def _plan_keyword(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    keyword = getattr(_block(client, cid, rec), "keyword", None)
    text, match, ad_group = str(getattr(keyword, "text", "") or ""), str(_engine._plain(getattr(keyword, "match_type", "")) or ""), str(rec.ad_group or "")
    if not text or not ad_group or match in _engine.UNSET_ENUMS:
        raise ValueError("Google's recommendation doesn't show the keyword, its match type and its ad group, so it isn't applied.")
    where = _area.called(_area.names(client, cid, [ad_group]), ad_group, "ad group")
    return [_new_keyword(cid, 1, ad_group, text, match, where, [LIVE_AT_ONCE])], {"keyword": {"ad_group": ad_group, "match_type": match}}


def _plan_broad_match(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    block = _block(client, cid, rec)
    sample, total = list(getattr(block, "keyword", None) or []), int(getattr(block, "suggested_keywords_count", 0) or 0)
    if not sample or len(sample) < total:
        raise ValueError(f"Google lists only {len(sample)} of the {total} keywords it would add as broad match, so it can't be "
                         "shown in full; add broad match keywords with manage_keywords, then dismiss this recommendation.")
    campaign = str(rec.campaign)
    rows = _search(client, cid, "SELECT ad_group_criterion.ad_group, ad_group_criterion.keyword.text, ad_group_criterion.keyword.match_type "
                                f"FROM ad_group_criterion WHERE campaign.resource_name = '{campaign}' AND ad_group_criterion.type = 'KEYWORD' "
                                "AND ad_group_criterion.negative = FALSE AND ad_group_criterion.status != 'REMOVED'")
    held: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        c = row.ad_group_criterion
        held.setdefault((str(c.keyword.text).lower(), str(_engine._plain(c.keyword.match_type))), []).append(str(c.ad_group))
    wanted: list[tuple[str, str, str]] = []  # (ad group, text, the match type it has now)
    for keyword in sample:
        text, match = str(keyword.text), str(_engine._plain(keyword.match_type))
        groups = held.get((text.lower(), match))
        if not groups:
            raise ValueError(f'Google\'s keyword "{text}" ({match.lower()}) isn\'t in the campaign any more; preview again later or dismiss it.')
        wanted += [(g, text, match) for g in groups if g not in held.get((text.lower(), "BROAD"), []) and (g, text, match) not in wanted]
    if not wanted:
        raise ValueError("Every keyword Google lists already has a broad match copy; dismiss this recommendation.")
    found = _area.names(client, cid, [g for g, _, _ in wanted])
    changes = [_new_keyword(cid, n, g, text, "BROAD", _area.called(found, g, "ad group"),
                            [f"Google keeps the {match.lower()} keyword and adds this broad match copy beside it. {LIVE_AT_ONCE}"])
               for n, (g, text, match) in enumerate(wanted, 1)]
    required = int(getattr(block, "required_campaign_budget_amount_micros", 0) or 0)
    if required and required > _budget_of(client, cid, rec)[1]:
        changes[0].warnings.append(f"Google says the campaign needs a daily budget of {_engine.money(required, currency)} to keep "
                                   "up; the budget stays as it is (change it with manage_budgets).")
    return changes, {}


def _ad_key(cid: str, ad: Any) -> str:
    return str(getattr(ad, "resource_name", "") or "") or f"customers/{cid}/ads/{getattr(ad, 'id', '')}"


def _plan_rsa_update(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    block = _block(client, cid, rec)
    current = getattr(block, "current_ad", None)
    if kind == "RESPONSIVE_SEARCH_AD_ASSET":
        added = getattr(getattr(block, "recommended_assets", None), "responsive_search_ad", None)
        fields = {f"responsive_search_ad.{part}": _engine._plain(getattr(current.responsive_search_ad, part)) + new
                  for part in ("headlines", "descriptions") if (new := _engine._plain(getattr(added, part, None) or []))}
    else:
        better = getattr(getattr(block, "recommended_ad", None), "responsive_search_ad", None)
        fields = {f"responsive_search_ad.{part}": _engine._plain(getattr(better, part, None) or []) for part in ("headlines", "descriptions")}
        fields = {p: v for p, v in fields.items() if v}
    if current is None or not getattr(current, "id", None) or not fields:
        raise ValueError("Google's suggested ad text came back empty, so it can't be shown and isn't applied; change the "
                         "ad with manage_ads, then dismiss this recommendation.")
    ad_group = str(rec.ad_group or "")
    name = "Ad in " + _area.called(_area.names(client, cid, [ad_group]), ad_group, "ad group") if ad_group else "Ad"
    return [ItemChange(resource="ad", key=_ad_key(cid, current), operation="UPDATE", fields=fields, entity="Responsive search ad",
                       name=name, labels=RSA_LABELS, warnings=["Google's suggested text goes live on this ad."])], {}


def _plan_rsa(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    ad = _block(client, cid, rec).ad
    rsa = ad.responsive_search_ad
    fields = {"ad.responsive_search_ad.headlines": _engine._plain(rsa.headlines),
              "ad.responsive_search_ad.descriptions": _engine._plain(rsa.descriptions)}
    if not fields["ad.responsive_search_ad.headlines"]:
        raise ValueError("Google's suggested ad came back empty; it can't be shown, so it isn't applied.")
    extra = {"ad.final_urls": list(getattr(ad, "final_urls", None) or []),
             "ad.responsive_search_ad.path1": getattr(rsa, "path1", ""), "ad.responsive_search_ad.path2": getattr(rsa, "path2", "")}
    fields.update({p: v for p, v in extra.items() if v})
    change = ItemChange(resource="ad_group_ad", key=f"{rec.resource_name}/ad", operation="CREATE", fields=fields, entity="Responsive search ad",
                        name="Google's suggested ad", labels={**{f"ad.{p}": label for p, label in RSA_LABELS.items()}, **NEW_AD_LABELS},
                        warnings=["Google adds it enabled, so it can serve at once."], accepted_note=ADDED)
    return [change], {"responsive_search_ad": {"ad": ad}}


def _plan_assets(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    word, paths = ASSETS[kind]
    block = _block(client, cid, rec)
    on_campaign = list(getattr(block, f"recommended_campaign_{word}_assets", None) or [])
    on_account = list(getattr(block, f"recommended_customer_{word}_assets", None) or [])
    assets, scope = (on_campaign, "CAMPAIGN") if on_campaign else (on_account, "CUSTOMER")
    if not assets:
        raise ValueError(f"Google's recommendation lists no {word}s to add, so there is nothing to show; add {word}s with "
                         "manage_assets, then dismiss this recommendation.")
    campaign = str(rec.campaign or "")
    where = (_area.called(_area.names(client, cid, [campaign]), campaign, "campaign") if scope == "CAMPAIGN"
             else "every campaign in the account")
    changes = []
    for n, asset in enumerate(assets, 1):
        fields = {p: v for p in paths if (v := _engine._get(asset, p))}
        changes.append(ItemChange(resource="asset", key=f"customers/{cid}/assets/-{n}", operation="CREATE", fields=fields,
                                  entity=word.capitalize(), name=str(next(iter(fields.values()), "")), labels=ASSET_LABELS,
                                  warnings=[f"Added to {where}; it can serve at once."], accepted_note=ADDED))
    if on_campaign and on_account:  # an apply takes one scope: say what is left, never drop it unseen
        left = [str(next((v for p in paths if (v := _engine._get(a, p))), "")) for a in on_account]
        quoted = ", ".join(f'"{t}"' for t in left)
        changes[0].warnings.append(f"Google also suggests {len(left)} {word}{'' if len(left) == 1 else 's'} for every campaign "
                                   f"in the account ({quoted}); those aren't added here (add them "
                                   "with manage_assets, level ACCOUNT).")
    return changes, {kind.lower(): {"ad_asset_apply_parameters": {"new_assets": assets, "scope": scope}}}


GOAL_VALUE = "new_customer_acquisition_goal_settings.value_settings.additional_value"
GOAL_OPTION = "campaign_new_customer_acquisition_settings.target_option"


def _plan_new_customers(client: Any, cid: str, rec: Any, item: dict[str, Any], kind: str, currency: str) -> Plan:
    """The account's new customer acquisition goal (its value of a new customer: every campaign bidding for new customers
    uses it), made if missing, and the campaign pointed at it to bid higher for new customers; each read before and
    after, as manage_conversions and manage_customer_goals read them."""
    value = round(float(getattr(_block(client, cid, rec), "recommended_incremental_conversion_value", 0) or 0), 2)
    campaign = str(rec.campaign or "")
    if not value or not campaign:
        raise ValueError("Google's recommendation shows no value for a new customer, so it isn't applied.")
    goal = _account_goals(client, cid).get("NEW_CUSTOMER_ACQUISITION")
    title = "New customer acquisition goal"
    every = "This is the account's value of a new customer: it changes for every campaign bidding for new customers."
    if goal:
        multiplier = _area.current(client, cid, "goal", goal, ["new_customer_acquisition_goal_settings.value_settings.value_multiplier"])
        warnings = [every]
        if any(multiplier.values()):
            warnings.append("The goal now multiplies the value of a new customer; Google may replace that with this extra value.")
        changes = [ItemChange(resource="goal", key=goal, operation="UPDATE", fields={GOAL_VALUE: value}, entity=title, name=title,
                              labels={GOAL_VALUE: "value of a new customer"}, warnings=warnings)]
    else:
        goal = f"customers/{cid}/goals/-1"
        changes = [ItemChange(resource="goal", key=goal, operation="CREATE", fields={GOAL_VALUE: value}, entity=title, name=title,
                              labels={GOAL_VALUE: "value of a new customer"}, temp_id=True,
                              warnings=["The account has no new customer acquisition goal; Google sets it up. " + every])]
    config = f"customers/{cid}/campaignGoalConfigs/{campaign.rsplit('/', 1)[-1]}~{goal.rsplit('/', 1)[-1]}"
    now = {} if goal.endswith("/-1") else _area.current(client, cid, "campaign_goal_config", config, [GOAL_OPTION])
    if not now or now.get(GOAL_OPTION) in _engine.UNSET_ENUMS or now.get(GOAL_OPTION) is None:
        fields = {GOAL_OPTION: "TARGET_ALL"} if now else {"campaign": campaign, "goal": goal, GOAL_OPTION: "TARGET_ALL"}
        name = _area.names(client, cid, [campaign]).get(campaign, "the campaign")
        changes.append(ItemChange(resource="campaign_goal_config", key=config, operation="UPDATE" if now else "CREATE", fields=fields,
                                  entity="New customer acquisition", name=name, labels={GOAL_OPTION: "customer acquisition"},
                                  shown_as={"TARGET_ALL": "bid higher for new customers", "TARGET_SPECIFIC": "new customers only"},
                                  warnings=["Turns on bidding for new customers: Google bids higher for them and keeps reaching "
                                            "existing customers."]))
    return changes, {"optimize_for_new_customers": {"account_default_incremental_conversion_value": value}}


#: Type -> how its preview is read and what the apply passes. Exactly the types recommendation_types.yaml applies.
PLANS: dict[str, Callable[..., Plan]] = {
    "CAMPAIGN_BUDGET": _plan_budget, "FORECASTING_CAMPAIGN_BUDGET": _plan_budget, "MARGINAL_ROI_CAMPAIGN_BUDGET": _plan_budget,
    "RAISE_BUDGET_PERFORMANCE_TOO_LOW": _plan_budget, "MOVE_UNUSED_BUDGET": _plan_move_unused_budget,
    "SET_TARGET_CPA": _plan_set_target, "SET_TARGET_ROAS": _plan_set_target,
    "FORECASTING_SET_TARGET_CPA": _plan_set_target, "FORECASTING_SET_TARGET_ROAS": _plan_set_target,
    "TARGET_CPA_OPT_IN": _plan_target_cpa_opt_in, "TARGET_ROAS_OPT_IN": _plan_target_roas_opt_in,
    **dict.fromkeys(MULTIPLIERS, _plan_multiplier), **dict.fromkeys(OPT_INS, _plan_opt_in),
    **dict.fromkeys(SWITCHES, _plan_switch), **dict.fromkeys(AUTOMATIONS, _plan_automation),
    "KEYWORD": _plan_keyword, "USE_BROAD_MATCH_KEYWORD": _plan_broad_match,
    "RESPONSIVE_SEARCH_AD": _plan_rsa, "RESPONSIVE_SEARCH_AD_ASSET": _plan_rsa_update,
    "RESPONSIVE_SEARCH_AD_IMPROVE_AD_STRENGTH": _plan_rsa_update, **dict.fromkeys(ASSETS, _plan_assets),
    "OPTIMIZE_FOR_NEW_CUSTOMERS": _plan_new_customers,
}


def _apply_plan(client: Any, cid: str, rec: Any, item: dict[str, Any], currency: str = "") -> Plan:
    kind = str(_engine._plain(rec.type_))
    plan = PLANS.get(kind)
    if plan is None:
        row = recommendation_types.load().get(kind) or {"reason": "Qore doesn't know this type yet."}
        raise ValueError(f"{_engine._enum_words(kind)} recommendations aren't applied here: {row['reason']} You can dismiss it.")
    return plan(client, cid, rec, item, kind, currency)


def _confirm_taken(client: Any, cid: str, settled: list[tuple[str, ItemChange]]) -> None:
    """Adds to the note of each change settled by Google's answer whether Google still offers its recommendation: one
    applied is gone (or dismissed). A failed read changes nothing; the answer already settles it."""
    if not settled:
        return
    names = ", ".join(sorted({f"'{rn}'" for rn, _ in settled}))
    query = f"SELECT recommendation.resource_name, recommendation.dismissed FROM recommendation WHERE recommendation.resource_name IN ({names})"
    try:
        offered = {str(r.recommendation.resource_name) for r in _search(client, cid, query) if not r.recommendation.dismissed}
    except Exception:
        return
    for rn, change in settled:
        if rn not in offered:
            change.accepted_note += " Google no longer offers the recommendation."


def _found(client: Any, cid: str, change: ItemChange, real: dict[str, str]) -> str:
    """What an apply made, found so the engine reads it back (an apply answers with the recommendation, not what it
    made): a keyword by its ad group, text and match type; the account's new customer goal; a campaign's link to it (its
    name follows from both). "" when not found or the read fails: the engine settles it unknown."""
    f = change.fields
    try:
        if change.resource == "ad_group_criterion":
            rows = _search(client, cid, f"SELECT ad_group_criterion.resource_name FROM ad_group_criterion WHERE "
                                        f"ad_group_criterion.ad_group = '{f['ad_group']}' AND ad_group_criterion.keyword.text = "
                                        f"'{_text(f['keyword.text'])}' AND ad_group_criterion.keyword.match_type = "
                                        f"{f['keyword.match_type']} AND ad_group_criterion.status != 'REMOVED'")
            return str(rows[0].ad_group_criterion.resource_name) if rows else ""
        if change.resource == "goal":
            return str(_account_goals(client, cid).get("NEW_CUSTOMER_ACQUISITION") or "")
        if change.resource == "campaign_goal_config":
            goal = real.get(f["goal"], f["goal"])
            return "" if goal.endswith("/-1") else f"customers/{cid}/campaignGoalConfigs/{f['campaign'].rsplit('/', 1)[-1]}~{goal.rsplit('/', 1)[-1]}"
    except Exception:
        return ""
    return ""


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "").upper()
    if operation not in ("APPLY", "DISMISS"):
        raise ValueError("operation must be APPLY or DISMISS.")
    currency = str(arguments.get("_account_currency") or "")
    changes: list[ItemChange] = []
    operations: list[dict[str, Any]] = []
    owner: list[int] = []  # change index -> operation index
    for item in _area.items_of(arguments):
        rn = _resource(cid, item.get("recommendation_id"))
        rec = _read(client, cid, rn)
        if operation == "DISMISS":
            planned = [ItemChange(resource="recommendation", key=rn, operation="UPDATE", fields={"dismissed": True},
                                  entity="Recommendation", name=f"{_engine._enum_words(str(_engine._plain(rec.type_)))} recommendation",
                                  labels={"dismissed": "status"}, shown_as={"False": "active", "True": "dismissed"})]
            op: dict[str, Any] = {"resource_name": rn}
        else:
            planned, params = _apply_plan(client, cid, rec, item, currency)
            if recommendation_types.load().get(str(_engine._plain(rec.type_)), {}).get("creates"):
                for change in planned:
                    change.makes_new = True
            op = {"resource_name": rn, **params}
        owner += [len(operations)] * len(planned)
        operations.append(op)
        changes += planned

    def send() -> tuple[dict[int, str], list[Any]]:
        service = client.get_service("RecommendationService")
        request = {"customer_id": cid, "operations": operations, "partial_failure": True}
        response = (service.dismiss_recommendation if operation == "DISMISS" else service.apply_recommendation)(request=request)
        failed_ops, loose = _engine._partial_failures(response)
        if loose:  # an error tied to no operation: the engine settles each item as unknown, with Google's message
            raise RuntimeError(loose)
        failed = {i: failed_ops[o] for i, o in enumerate(owner) if o in failed_ops}
        # Google answers with the recommendation, never what it made: a create is found and read back, or (an ad, an
        # asset: no read finds those) settled by its accepted_note. Nothing else is a result to read.
        out: list[Any] = [None] * len(changes)
        real: dict[str, str] = {}
        for i, change in enumerate(changes):
            if change.operation == "CREATE" and not change.accepted_note and i not in failed:
                made = _found(client, cid, change, real)
                out[i] = SimpleNamespace(resource_name=made)
                if made and change.temp_id:
                    real[change.key] = made
        _confirm_taken(client, cid, [(str(operations[o]["resource_name"]), change) for i, (o, change)
                                     in enumerate(zip(owner, changes)) if change.accepted_note and i not in failed])
        return failed, out

    answer = _engine.run(client, cid, changes, validate_only=arguments.get("validate_only", True) is not False,
                         checksum=arguments.get("checksum"), currency=currency,
                         allow_large_change=settings.switch(arguments.get("allow_large_change"), "allow_large_change"), send=send)
    return [TextContent(type="text", text=json.dumps(answer))]
