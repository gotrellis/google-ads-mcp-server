"""Tool: create_campaign_structure — launch a whole campaign (or add ad groups to one) as one all-or-nothing request.

The tree holds the answers to the launch steps (``google_ads_mcp/launch/steps``). While a required answer is missing the
tool answers ``NEEDS_ANSWERS`` with the next step's questions and does not call Google. A complete tree is previewed by
Google itself (``validate_only``) with every item's refusal named; the apply sends the same operations in one atomic
request with the preview's checksum, reads every created item back, and makes sure the new campaign is paused.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.types import TextContent, Tool

from ..launch import steps
from ..launch import tree as launch_tree
from . import _area, _engine

#: Only these items can carry a policy exemption (asset text cannot be exempted through the API).
EXEMPTIBLE = {"ad_group_ad": "policy_validation_parameter", "ad_group_criterion": None}

TOOL = Tool(
    name="create_campaign_structure",
    description=(
        "Launch a Search campaign with its budget, settings, targeting, assets, ad groups, keywords and ads in one "
        "all-or-nothing request, or add ad groups to an existing campaign (tree.campaign_id). tree.campaign and each "
        "tree.ad_groups[i] hold answers keyed by the launch questions (the tree schema lists them). While answers are "
        "missing the answer is NEEDS_ANSWERS with next_questions: ask them in the order given, offering each default, "
        "add the answers to the tree and call again. To skip a question (Google's default) answer it null; "
        "more_settings_seen: true accepts the defaults of every More settings question left unanswered. "
        "Ask the person for the budget, bid strategy, target CPA/ROAS, dates "
        "and locations; never choose them. You may draft keywords (keyword_ideas) and ad copy within the limits in the "
        "schema for the person to confirm. The new campaign is always created PAUSED (its ad groups, keywords and ads "
        "ENABLED): after it is created say so and offer to turn it on (manage_campaigns status ENABLED, its own "
        "approval). Video, Smart and Local Services campaigns cannot be created here; for Display, Google recommends "
        "Demand Gen. A budget far above the account's largest is refused as a likely typo: ask, and only if the person "
        "confirms call again with allow_large_change=true. Money in the account's currency. exempt_policy_keys "
        "[{item_key, policy_name, violating_text}] asks Google to exempt policy findings the preview showed as "
        "exemptible: only after the person explicitly agreed, having seen the policy and the text." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "campaign_type": {"type": "string", "enum": ["SEARCH"]},
            "tree": steps.tree_schema("SEARCH"),
            "fill_defaults": {
                "type": "boolean",
                "description": "For a skill, or anyone who cannot be asked: unanswered optional questions take "
                "Google's default, and only a missing required answer comes back as NEEDS_ANSWERS.",
            },
            "exempt_policy_keys": {
                "type": "array",
                "items": {"type": "object", "properties": {"item_key": {"type": "string"},
                                                          "policy_name": {"type": "string"},
                                                          "violating_text": {"type": "string"}},
                          "required": ["item_key", "policy_name"]},
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "campaign_type", "tree"],
    },
)


def _needs(cid: str, tree: dict[str, Any], fill_defaults: bool = False) -> dict[str, Any] | None:
    """The next questions for the first incomplete part of the tree, or None when it is complete. With
    ``fill_defaults`` only a missing required answer is asked for: every optional one takes Google's default."""
    parts: list[tuple[str, str, dict[str, Any]]] = []
    if not tree.get("campaign_id"):
        parts.append(("campaign", "search_campaign", dict(tree.get("campaign") or {})))
    groups = list(tree.get("ad_groups") or [])
    if not groups:
        groups = [{}]
    parts += [(f"ad_groups[{i}]", "search_ad_group", dict(g or {})) for i, g in enumerate(groups)]
    for where, kind, answers in parts:
        questions = steps.missing_required(kind, answers) if fill_defaults else steps.next_questions(kind, answers)
        if questions:
            return {"status": "NEEDS_ANSWERS", "customer_id": cid, "for": where, "kind": kind,
                    "next_questions": steps.as_dicts(questions),
                    "message": "Ask these questions (show each default), add the answers to the tree, then call again."}
    return None


def _exemptions(items: list[_engine.ItemChange], keys: list[dict[str, Any]]) -> None:
    by_key = {item.key: item for item in items}
    for entry in keys or []:
        item = by_key.get(str(entry.get("item_key") or ""))
        if item is None or item.resource not in EXEMPTIBLE:
            raise ValueError(f"Policy exemptions are for only ads and keywords of this launch; "
                             f"{entry.get('item_key')!r} is not one.")
        key = {"policy_name": str(entry["policy_name"]), "violating_text": str(entry.get("violating_text") or "")}
        wrapper = EXEMPTIBLE[item.resource]
        if wrapper:
            item.operation_extra.setdefault(wrapper, {}).setdefault("exempt_policy_violation_keys", []).append(key)
        else:
            item.operation_extra.setdefault("exempt_policy_violation_keys", []).append(key)


def _budget_sanity(client: Any, cid: str, items: list[_engine.ItemChange], allow_large_change: bool, currency: str) -> None:
    """A new budget more than JUMP_FACTOR times the largest budget the account runs now is most likely a typo (25000
    for 25.00): refused unless the person confirms it (``allow_large_change``). A new account has nothing to compare."""
    if allow_large_change:
        return
    new = [item for item in items if item.resource == "campaign_budget" and item.operation == "CREATE"]
    if not new:
        return
    query = ("SELECT campaign_budget.amount_micros FROM campaign_budget WHERE campaign_budget.status = 'ENABLED' "
             "ORDER BY campaign_budget.amount_micros DESC LIMIT 1")
    rows = list(client.get_service("GoogleAdsService").search(customer_id=cid, query=query))
    largest = int(rows[0].campaign_budget.amount_micros or 0) if rows else 0
    if largest <= 0:
        return
    for item in new:
        amount = int(item.fields.get("amount_micros") or item.fields.get("total_amount_micros") or 0)
        if amount > largest * _engine.JUMP_FACTOR:
            raise ValueError(
                f"{item.name}: {_engine.money(amount, currency)} is more than {_engine.JUMP_FACTOR}x the largest budget "
                f"this account runs ({_engine.money(largest, currency)}). Check the amount with the person (amounts are "
                "in the account's currency); if it is meant, call again with allow_large_change=true."
            )


def _keep_paused(client: Any, cid: str, answer: dict[str, Any]) -> None:
    """The pause guarantee: a new campaign Google shows as anything but PAUSED is paused at once, and the answer says so."""
    for result in answer.get("results", []):
        key = str(result.get("item_key") or "")
        if result.get("outcome") == "unknown" or "/campaigns/" not in key or result.get("operation") != "CREATE":
            continue
        status = str(_area.current(client, cid, "campaign", key, ["status"]).get("status") or "")
        if status and status != "PAUSED":
            client.get_service("GoogleAdsService").mutate(request={
                "customer_id": cid,
                "mutate_operations": [{"campaign_operation": {"update": {"resource_name": key, "status": "PAUSED"},
                                                              "update_mask": {"paths": ["status"]}}}],
            })
            result["status_corrected"] = True
            result["status_found"] = status


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    if str(arguments.get("campaign_type") or "").upper() != "SEARCH":
        raise ValueError("campaign_type must be SEARCH.")
    tree = arguments.get("tree")
    if not isinstance(tree, dict):
        raise ValueError("Give tree: the launch's answers.")
    needs = _needs(cid, tree, arguments.get("fill_defaults") is True)
    if needs:
        return [TextContent(type="text", text=json.dumps(needs))]

    existing = None
    if tree.get("campaign_id"):
        key = f"customers/{cid}/campaigns/{_area.digits(tree['campaign_id'], 'campaign_id')}"
        existing = str(_area.current(client, cid, "campaign", key, ["status"]).get("status") or "")
        if not existing:
            raise ValueError(f"Campaign {tree['campaign_id']} was not found in this account.")
    items = launch_tree.build_search_tree(cid, tree, existing_campaign_status=existing)
    _exemptions(items, arguments.get("exempt_policy_keys") or [])
    _budget_sanity(client, cid, items, bool(arguments.get("allow_large_change")),
                   str(arguments.get("_account_currency") or ""))

    validate_only = arguments.get("validate_only", True) is not False
    answer = _engine.run(
        client, cid, items, validate_only=validate_only, checksum=arguments.get("checksum"),
        currency=str(arguments.get("_account_currency") or ""), allow_large_change=bool(arguments.get("allow_large_change")),
        atomic=True,
    )
    if answer.get("status") == "PROPOSED":
        answer["operation_count"] = launch_tree.operation_count(items)
    elif not validate_only and answer.get("status") != "STALE":
        _keep_paused(client, cid, answer)
    if arguments.get("compact"):
        answer = _engine.compact(answer)
    return [TextContent(type="text", text=json.dumps(answer))]
