"""Tool: create_campaign_structure — launch a whole campaign (or add ad groups to one) as one all-or-nothing request.

The tree holds the answers to the launch steps (``google_ads_mcp/launch/steps``). While a required answer is missing the
tool answers ``NEEDS_ANSWERS`` with the next step's questions and does not call Google. A complete tree is previewed by
Google itself (``validate_only``) with every item's refusal named; the apply sends the same operations in one atomic
request with the preview's checksum, reads every created item back, and makes sure the new campaign is paused.
"""

from __future__ import annotations

import json
import re
from typing import Any

from google.ads.googleads.errors import GoogleAdsException
from mcp.types import TextContent, Tool

from ..launch import listing_groups, performance_max, shopping, steps
from ..launch import tree as launch_tree
from .. import settings
from . import _area, _engine
from ._errors import google_ads_error_message
from ._planning import with_retry

#: Only these items can carry a policy exemption (asset text cannot be exempted through the API).
EXEMPTIBLE = {"ad_group_ad": "policy_validation_parameter", "ad_group_criterion": None}

TOOL = Tool(
    name="create_campaign_structure",
    description=(
        "Launch a campaign of campaign_type SEARCH, PERFORMANCE_MAX, SHOPPING or DEMAND_GEN with its budget, settings, "
        "targeting, assets and the ad groups (asset groups for Performance Max) with their ads in one all-or-nothing "
        "request, or add ad groups to an existing campaign (tree.campaign_id). A Display ask becomes Demand Gen. "
        "tree.campaign and each child hold answers keyed by the launch questions; the first call with an incomplete "
        "tree returns the questions for the type (next_questions). Give the whole "
        "launch at once: with fill_defaults=true every optional answer left out takes Google's default, and "
        "NEEDS_ANSWERS lists only the required answers still missing (next_questions, with their options). "
        "Ask the person for the budget, bid strategy and targets, dates, locations, networks and the EU political "
        "ads declaration; never choose them. You may draft keywords (keyword_ideas) and ad copy within the limits in the "
        "questions for the person to confirm. The new campaign, its ad groups and its ads are always created PAUSED "
        "(keywords ENABLED): after it is created say so and offer to turn it on, which takes the campaign "
        "(manage_campaigns), its ad groups (manage_ad_groups) and its ads (manage_ads) set to ENABLED, with the "
        "person's approval. Video, Smart and Local Services campaigns cannot be created here. A budget far above the account's largest is refused as a likely typo: ask, and only if the person "
        "confirms call again with allow_large_change=true. Money in the account's currency. exempt_policy_keys "
        "[{ref (or item_key), policy_name, violating_text}] asks Google to exempt policy findings the preview showed as "
        "exemptible: only after the person explicitly agreed, having seen the policy and the text." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "campaign_type": {"type": "string", "enum": list(steps.KINDS)},
            "tree": {"type": "object", "description": "{campaign: {...answers}, <ad_groups or asset_groups>: [{...}]} "
                     "for a new campaign, or {campaign_id, ...} to add to one that exists. The answers are the type's "
                     "launch questions, returned as next_questions."},
            "fill_defaults": {
                "type": "boolean",
                "description": "For a skill, or anyone who cannot be asked: unanswered optional questions take "
                "Google's default, and only a missing required answer comes back as NEEDS_ANSWERS.",
            },
            "exempt_policy_keys": {
                "type": "array",
                "items": {"type": "object", "properties": {"ref": {"type": "string"},
                                                          "item_key": {"type": "string"},
                                                          "policy_name": {"type": "string"},
                                                          "violating_text": {"type": "string"}},
                          "required": ["policy_name"]},
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "campaign_type", "tree"],
    },
)


def _needs(cid: str, campaign_type: str, tree: dict[str, Any], fill_defaults: bool = False) -> dict[str, Any] | None:
    """The next questions for the first incomplete part of the tree, or None when it is complete. With
    ``fill_defaults`` only a missing required answer is asked for: every optional one takes Google's default."""
    launch_tree.check_children(campaign_type, tree)
    parts: list[tuple[str, str, dict[str, Any]]] = []
    campaign = tree.get("campaign")
    if not tree.get("campaign_id") and (campaign is None or isinstance(campaign, dict)):  # else the builder refuses it
        parts.append(("campaign", steps.KINDS[campaign_type][0], dict(campaign or {})))
    child_key = launch_tree.CHILD_KEY[campaign_type]
    groups = list(tree.get(child_key) or [])
    if not groups:
        groups = [{}]
    kinds = steps.KINDS[campaign_type]
    for i, group in enumerate(groups):
        if group is not None and not isinstance(group, dict):
            continue  # not an object of answers: its builder refuses it in words, under its place in the tree
        parts.append((f"{child_key}[{i}]", kinds[1], dict(group or {})))
        if len(kinds) > 2:  # Demand Gen: each ad group's ads, a launch level of their own
            ads = list((group or {}).get("ads") or []) or [{}]
            parts += [(f"{child_key}[{i}].ads[{j}]", kinds[2], dict(ad or {})) for j, ad in enumerate(ads)
                      if ad is None or isinstance(ad, dict)]
    for where, kind, answers in parts:
        questions = steps.missing_required(kind, answers) if fill_defaults else steps.next_questions(kind, answers)
        if questions:
            return {"status": "NEEDS_ANSWERS", "customer_id": cid, "for": where, "kind": kind,
                    "next_questions": steps.as_dicts(questions),
                    "message": "Ask these questions (show each default), add the answers to the tree, then call again."}
    return None


def _exemptions(items: list[_engine.ItemChange], keys: list[dict[str, Any]]) -> None:
    """Each exemption on the ad or keyword it names: by ``ref`` (its place in the tree, which stays put when another
    part is dropped) or by ``item_key`` (a temporary key, which shifts then)."""
    by_key = {item.key: item for item in items}
    for entry in keys or []:
        if entry.get("ref"):
            named = [i for i in items if i.ref == str(entry["ref"]).strip() and i.resource in EXEMPTIBLE]
            if len(named) != 1:
                raise ValueError(f"A policy exemption's ref {entry['ref']!r} "
                                 f"{'names no ad or keyword' if not named else 'names 2 or more items'} of this launch; "
                                 "give the ref of one ad or keyword (as the preview's refusal gave it).")
            item = named[0]
        else:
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
    # Daily against daily only: a total for the whole run is not comparable with the account's daily budgets.
    new = [item for item in items if item.resource == "campaign_budget" and item.operation == "CREATE"
           and item.fields.get("amount_micros")]
    if not new:
        return
    query = ("SELECT campaign_budget.amount_micros FROM campaign_budget WHERE campaign_budget.status = 'ENABLED' "
             "ORDER BY campaign_budget.amount_micros DESC LIMIT 1")
    service = client.get_service("GoogleAdsService")
    rows = list(with_retry(lambda: list(service.search(customer_id=cid, query=query))))
    largest = int(rows[0].campaign_budget.amount_micros or 0) if rows else 0
    if largest <= 0:
        return
    for item in new:
        amount = int(item.fields.get("amount_micros") or 0)
        if amount > largest * _engine.JUMP_FACTOR:
            raise ValueError(
                f"{item.name}: {_engine.money(amount, currency)} is more than {_engine.JUMP_FACTOR}x the largest budget "
                f"this account runs ({_engine.money(largest, currency)}). Check the amount with the person (amounts are "
                "in the account's currency); if it is meant, call again with allow_large_change=true."
            )


#: Where each type's product tree sits on a child of the launch tree.
_PRODUCT_TREE_KEY = {"SHOPPING": "product_groups", "DEMAND_GEN": "product_groups", "PERFORMANCE_MAX": "listing_filters"}
NO_MATCH = "matches no product in the feed (check its spelling and capitals)"
EMPTY_FEED = "the feed has no products under this label, so nothing will serve"


def _feed_is_empty(client: Any, cid: str, merchant_id: str, feed_label: str | None, cache: dict) -> bool:
    """Whether the feed (under its label) has no product at all: one read per launch, kept in ``cache``."""
    key = ("any product", cid, merchant_id, feed_label)
    if key not in cache:
        where = [f"shopping_product.merchant_center_id = {int(_area.digits(merchant_id, 'The Merchant Center account'))}"]
        if feed_label:
            where.append(f"shopping_product.feed_label = {listing_groups._literal(feed_label)}")
        query = f"SELECT shopping_product.item_id FROM shopping_product WHERE {' AND '.join(where)} LIMIT 1"
        service = client.get_service("GoogleAdsService")
        cache[key] = not list(service.search(customer_id=cid, query=query))
    return cache[key]


def _no_match_warnings(client: Any, cid: str, campaign_type: str, tree: dict[str, Any],
                       items: list[_engine.ItemChange], now: dict[str, Any] | None = None) -> None:
    """Preview only: a product group or filter whose value no product in the named feed has is warned on its own item,
    and a tree that is absent or All products on a feed with no product is warned on its root (never a refusal). A feed
    that cannot be read leaves one warning on the tree. Adding to an existing campaign takes the feed from that
    campaign's Shopping setting, read with its status (``now``; None when that read failed)."""
    campaign = tree.get("campaign") or {}
    if tree.get("campaign_id"):
        if campaign_type not in ("SHOPPING", "PERFORMANCE_MAX"):  # no feed is normal for the others
            return
        if now is None or not now.get("shopping_setting.merchant_id"):
            if items:  # a Shopping or Performance Max campaign always has a feed: not readable is worth saying
                items[0].warnings.append("Couldn't check the campaign's products.")
            return
        campaign = {"merchant_id": now.get("shopping_setting.merchant_id") or None,
                    "feed_label": now.get("shopping_setting.feed_label") or None}
    elif campaign_type == "DEMAND_GEN" and not campaign.get("product_feed"):
        return
    if not campaign.get("merchant_id"):
        return
    cache: dict = {}
    merchant_id, feed_label = str(campaign["merchant_id"]), campaign.get("feed_label")
    child_key, tree_key = launch_tree.CHILD_KEY[campaign_type], _PRODUCT_TREE_KEY[campaign_type]
    for index, group in enumerate(tree.get(child_key) or []):
        product_tree = (group or {}).get(tree_key)
        # ponytail: a feed-using group always gets a root item (All products); a group without one doesn't use the feed
        mine = [i for i in items if i.ref == f"{child_key}[{index}].{tree_key}"]
        if not mine:
            continue
        try:
            if not any(n.value is not None for n in listing_groups._flatten(product_tree)):  # absent or All products
                if _feed_is_empty(client, cid, merchant_id, feed_label, cache):
                    mine[0].warnings.append(EMPTY_FEED if feed_label else EMPTY_FEED.replace(" under this label", ""))
                continue
            missing = listing_groups.unmatched_values(client, cid, product_tree, merchant_id=merchant_id,
                                                      feed_label=feed_label, cache=cache)
        except Exception as exc:
            mine[0].warnings.append(f"The feed couldn't be checked for products that match these groups: {_error_text(exc)}")
            continue
        for node, item in zip(listing_groups._flatten(product_tree), mine):
            if node.value is not None and node.value in missing.get(listing_groups.column(node), []):
                item.warnings.append(NO_MATCH)


#: A campaign Google created (a real id), never a temporary one left on a refused launch's results.
_REAL_CAMPAIGN = re.compile(r"^customers/\d+/campaigns/\d+$")


def _error_text(exc: Exception) -> str:
    return google_ads_error_message(exc) if isinstance(exc, GoogleAdsException) else (str(exc) or type(exc).__name__)


def _keep_paused(client: Any, cid: str, answer: dict[str, Any]) -> None:
    """The pause guarantee: a new campaign Google shows as anything but PAUSED is paused at once, and the answer says so.
    It runs after the launch was sent, so it never raises: a check that fails is noted on the campaign's result, and a
    pause that fails makes the campaign (and the launch) unknown, telling the person to pause it."""
    for result in answer.get("results", []):
        key = str(result.get("item_key") or "")
        if result.get("operation") != "CREATE" or not _REAL_CAMPAIGN.match(key):
            continue
        try:
            status = str(_area.current(client, cid, "campaign", key, ["status"]).get("status") or "")
        except Exception as exc:
            result["pause_check"] = f"could not confirm the campaign is paused: {_error_text(exc)}"
            continue
        if not status or status == "PAUSED":
            continue
        result["status_found"] = status
        try:
            client.get_service("GoogleAdsService").mutate(request={
                "customer_id": cid,
                "mutate_operations": [{"campaign_operation": {"update": {"resource_name": key, "status": "PAUSED"},
                                                              "update_mask": {"paths": ["status"]}}}],
            })
        except Exception as exc:
            result["outcome"] = "unknown"
            result["reason"] = (f"Google shows this campaign {status} and pausing it failed ({_error_text(exc)}): "
                                "pause it in Google Ads now.")
            answer["status"] = "UNKNOWN"
            continue
        result["status_corrected"] = True
        reason = str(result.get("reason") or "")
        if result.get("outcome") == "not_applied" and reason.startswith("Google created it with status") \
                and ";" not in reason:
            # Created, and paused again: the one difference was the status, now as asked.
            result["outcome"] = "applied"
            result["reason"] = f"Google created it {status}; it was paused again."
    if answer.get("status") in ("PARTIAL", "NOT_APPLIED") and all(
        r.get("outcome") == "applied" for r in answer.get("results", [])
    ):
        answer["status"] = "APPLIED"


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    campaign_type = str(arguments.get("campaign_type") or "").upper()
    if campaign_type not in steps.KINDS:
        raise ValueError(f"campaign_type must be one of {', '.join(steps.KINDS)}.")
    if campaign_type not in launch_tree.BUILDERS:
        raise ValueError(f"Launching {campaign_type} campaigns is not available yet.")
    tree = arguments.get("tree")
    if not isinstance(tree, dict):
        raise ValueError("Give tree: the launch's answers.")
    if campaign_type == "SHOPPING":  # before any question: answers for refused ad groups would be wasted
        shopping.check_ad_group_count(tree)
    if campaign_type == "PERFORMANCE_MAX":
        performance_max.check_asset_group_count(tree)
    needs = _needs(cid, campaign_type, tree, arguments.get("fill_defaults") is True)
    if needs:
        return [TextContent(type="text", text=json.dumps(needs))]

    existing, now = None, None
    if tree.get("campaign_id"):
        key = f"customers/{cid}/campaigns/{_area.digits(tree['campaign_id'], 'campaign_id')}"
        paths = ["status", "shopping_setting.merchant_id", "shopping_setting.feed_label"]
        try:
            now = _area.current(client, cid, "campaign", key, paths)
        except Exception:  # the feed check is optional: fall back to the status alone (which refuses as before)
            now = None
        existing = str((now if now is not None else _area.current(client, cid, "campaign", key, ["status"])).get("status") or "")
        if not existing:
            raise ValueError(f"Campaign {tree['campaign_id']} was not found in this account.")
    try:
        items = launch_tree.build_tree(campaign_type, cid, tree)
    except launch_tree.LaunchRefusal as exc:  # nothing is sent: each part that breaks a rule, as Google's refusals read
        # "source": "connector" marks this check's refusals; Google's own preview refusals carry no source.
        return [TextContent(type="text", text=json.dumps({
            "status": "REFUSED",
            "customer_id": cid,
            "refusals": [{"index": None, "item_key": "", "name": "", "reason": reason, "policy": None, "ref": ref,
                          "source": "connector"} for ref, reason in exc.refusals],
            "message": "These parts of the launch break Google's rules; nothing was sent. Fix them and preview again.",
        }))]
    _exemptions(items, arguments.get("exempt_policy_keys") or [])
    _budget_sanity(client, cid, items, settings.switch(arguments.get("allow_large_change"), "allow_large_change"),
                   str(arguments.get("_account_currency") or ""))

    validate_only = arguments.get("validate_only", True) is not False
    if validate_only:
        _no_match_warnings(client, cid, campaign_type, tree, items, now)
    answer = _engine.run(
        client, cid, items, validate_only=validate_only, checksum=arguments.get("checksum"),
        currency=str(arguments.get("_account_currency") or ""), allow_large_change=settings.switch(arguments.get("allow_large_change"), "allow_large_change"),
        atomic=True,
    )
    if answer.get("status") == "PROPOSED":
        answer["operation_count"] = launch_tree.operation_count(items)
    elif not validate_only and answer.get("status") != "STALE":
        _keep_paused(client, cid, answer)
    if arguments.get("compact"):
        answer = _engine.compact(answer)
    return [TextContent(type="text", text=json.dumps(answer))]
