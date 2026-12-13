"""Tool: manage_recommendations — apply or dismiss Google's recommendations.

Google's ApplyRecommendation has no dry run, so a recommendation is applied only when its own read shows every value
the apply changes (Qore notes research/14). The preview is built from reads (the recommendation, the campaign, the
budget), the apply passes exactly the previewed values, and the after-read checks them, as for every other change.
Types not shown in full are refused; Q makes those changes with the other tools. Dismiss works for any type.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.types import TextContent, Tool

from . import _area, _engine, manage_budgets
from ._engine import ItemChange
from .manage_campaigns import LABELS as CAMPAIGN_LABELS
from .manage_campaigns import TARGET_PATHS

#: Proven live 2026-12-08 to show every value they change (keep in step with research/14).
APPLY_PROVEN = ("CAMPAIGN_BUDGET", "SET_TARGET_ROAS", "SET_TARGET_CPA", "TARGET_CPA_OPT_IN", "RESPONSIVE_SEARCH_AD")
#: A multiplier on the campaign's target: applied only when the campaign holds its own target.
MULTIPLIERS = {
    "LOWER_TARGET_ROAS": ("lower_target_roas_recommendation", "target_roas_multiplier", "roas"),
    "RAISE_TARGET_CPA": ("raise_target_cpa_recommendation", "target_cpa_multiplier", "cpa"),
    "RAISE_TARGET_CPA_BID_TOO_LOW": ("raise_target_cpa_bid_too_low_recommendation", "target_multiplier", "cpa"),
}

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {}  # applies or dismisses Google's recommendations, not settings a person picks

TOOL = Tool(
    name="manage_recommendations",
    description=(
        "Google's recommendations (list them with search on resource 'recommendation'). APPLY items "
        "[{recommendation_id, amount?}] for types whose change can be shown in full: " + ", ".join(APPLY_PROVEN)
        + ", and target multipliers (" + ", ".join(MULTIPLIERS) + ") when the campaign holds its own target; other "
        "types are refused (make the change with the other tools). amount overrides a CAMPAIGN_BUDGET recommendation's "
        "amount. DISMISS items [{recommendation_id}] works for any type." + _area.PREVIEW_NOTE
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


def _block(client: Any, cid: str, rn: str, field: str) -> Any:
    rows = _search(client, cid, f"SELECT recommendation.{field} FROM recommendation WHERE recommendation.resource_name = '{rn}'")
    return getattr(rows[0].recommendation, field) if rows else None


def _campaign_target(client: Any, cid: str, campaign: str, which: str) -> tuple[str, Any]:
    now = _area.current(client, cid, "campaign", campaign, ["bidding_strategy_type", "bidding_strategy", *[
        p for pair in TARGET_PATHS.values() for p in pair if p]])
    if now.get("bidding_strategy"):
        portfolio = str(now["bidding_strategy"])
        name = _area.names(client, cid, [portfolio]).get(portfolio, portfolio.rsplit("/", 1)[-1])
        raise ValueError(f"The campaign uses the portfolio bid strategy \"{name}\", shared with other campaigns, so this target is "
                         "the portfolio's: set it with manage_bid_strategies (UPDATE the portfolio; its preview lists every "
                         "campaign on it), then dismiss this recommendation.")
    cpa_path, roas_path = TARGET_PATHS.get(str(now.get("bidding_strategy_type") or ""), (None, None))
    path = cpa_path if which == "cpa" else roas_path
    if not path:
        raise ValueError(f"The campaign's strategy has no target {which.upper()} to change.")
    return path, now.get(path)


def _budget(client: Any, cid: str, campaign_budget: str, amount: int) -> ItemChange:
    return manage_budgets.budget_change(client, cid, campaign_budget, {"amount": amount / 1_000_000})


def _campaign(campaign: str, fields: dict[str, Any], warnings: list[str] | None = None) -> ItemChange:
    return ItemChange(resource="campaign", key=campaign, operation="UPDATE", fields=fields, entity="Campaign",
                      name_field="name", labels=CAMPAIGN_LABELS, warnings=warnings or [])


def _apply_plan(client: Any, cid: str, rec: Any, item: dict[str, Any]) -> tuple[list[ItemChange], dict[str, Any]]:
    kind = str(_engine._plain(rec.type_))
    rn, campaign, budget = rec.resource_name, str(rec.campaign or ""), str(rec.campaign_budget or "")
    if kind == "CAMPAIGN_BUDGET":
        block = _block(client, cid, rn, "campaign_budget_recommendation")
        amount = _area.micros(item["amount"]) if item.get("amount") is not None else int(block.recommended_budget_amount_micros)
        return [_budget(client, cid, budget, amount)], {"campaign_budget": {"new_budget_amount_micros": amount}}
    if kind in ("SET_TARGET_CPA", "SET_TARGET_ROAS"):
        which = "cpa" if kind == "SET_TARGET_CPA" else "roas"
        block = _block(client, cid, rn, f"{kind.lower()}_recommendation")
        target = int(block.recommended_target_cpa_micros) if which == "cpa" else float(block.recommended_target_roas)
        path, _ = _campaign_target(client, cid, campaign, which)
        new_budget = int(block.campaign_budget.recommended_new_amount_micros or 0)
        changes = [_campaign(campaign, {path: target})]
        if new_budget and new_budget != int(block.campaign_budget.current_amount_micros or 0):
            campaign_budget = budget or str(_area.current(client, cid, "campaign", campaign, ["campaign_budget"]).get("campaign_budget"))
            changes.append(_budget(client, cid, campaign_budget, new_budget))
        key = "target_cpa_micros" if which == "cpa" else "target_roas"
        return changes, {kind.lower(): {key: target, **({"campaign_budget_amount_micros": new_budget} if new_budget else {})}}
    if kind == "TARGET_CPA_OPT_IN":
        block = _block(client, cid, rn, "target_cpa_opt_in_recommendation")
        target = int(block.recommended_target_cpa_micros)
        return ([_campaign(campaign, {"maximize_conversions.target_cpa_micros": target},
                           ["Switches the campaign to Maximize conversions with a target CPA."])],
                {"target_cpa_opt_in": {"target_cpa_micros": target}})
    if kind == "RESPONSIVE_SEARCH_AD":
        ad = _block(client, cid, rn, "responsive_search_ad_recommendation").ad
        rsa = ad.responsive_search_ad
        fields = {"ad.responsive_search_ad.headlines": _engine._plain(rsa.headlines),
                  "ad.responsive_search_ad.descriptions": _engine._plain(rsa.descriptions)}
        if not fields["ad.responsive_search_ad.headlines"]:
            raise ValueError("Google's suggested ad came back empty; it can't be shown, so it isn't applied.")
        change = ItemChange(resource="ad_group_ad", key=f"{rn}/ad", operation="CREATE", fields=fields, entity="Responsive search ad",
                            name="Google's suggested ad", labels={"ad.responsive_search_ad.headlines": "headlines",
                                                                   "ad.responsive_search_ad.descriptions": "descriptions"})
        return [change], {"responsive_search_ad": {"ad": ad}}
    if kind in MULTIPLIERS:
        field, param, which = MULTIPLIERS[kind]
        block = _block(client, cid, rn, field)
        multiplier = float(getattr(getattr(block, "target_adjustment", block), "recommended_target_multiplier", 0) or 0)
        path, now = _campaign_target(client, cid, campaign, which)
        if not multiplier or not now:
            raise ValueError("The campaign has no target of its own to multiply: set one with manage_campaigns (target_cpa "
                             "or target_roas), or apply this in Google Ads (Recommendations).")
        new = round(now * multiplier) if which == "cpa" else round(float(now) * multiplier, 2)
        change = _campaign(campaign, {path: new}, [f"Google's multiplier {multiplier} on the current target."])
        # Google applies the multiplier itself and may round: a cent on a CPA, 0.01 on a ROAS.
        change.tolerance = {path: 10_000 if which == "cpa" else 0.01}
        return [change], {kind.lower(): {param: multiplier}}
    raise ValueError(f"{kind} recommendations are not shown in full by Google, so they aren't applied here; make this change "
                     "with the other tools, or dismiss it.")


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "").upper()
    if operation not in ("APPLY", "DISMISS"):
        raise ValueError("operation must be APPLY or DISMISS.")
    changes: list[ItemChange] = []
    operations: list[dict[str, Any]] = []
    owner: list[int] = []  # change index -> operation index
    for item in _area.items_of(arguments):
        rn = _resource(cid, item.get("recommendation_id"))
        rec = _read(client, cid, rn)
        if operation == "DISMISS":
            planned = [ItemChange(resource="recommendation", key=rn, operation="UPDATE", fields={"dismissed": True},
                                  entity="Recommendation", name=f"{_engine._plain(rec.type_)} recommendation")]
            op: dict[str, Any] = {"resource_name": rn}
        else:
            planned, params = _apply_plan(client, cid, rec, item)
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
        results = list(getattr(response, "results", []) or [])
        return ({i: failed_ops[o] for i, o in enumerate(owner) if o in failed_ops},
                [results[o] if o < len(results) else None for o in owner])

    answer = _engine.run(client, cid, changes, validate_only=arguments.get("validate_only", True) is not False,
                         checksum=arguments.get("checksum"), currency=str(arguments.get("_account_currency") or ""),
                         allow_large_change=bool(arguments.get("allow_large_change")), send=send)
    return [TextContent(type="text", text=json.dumps(answer))]
