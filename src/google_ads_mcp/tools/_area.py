"""What every ``manage_<area>`` tool shares: the common inputs, money conversion, and the answer. Not a tool."""

from __future__ import annotations

import json
from typing import Any

from mcp.types import TextContent

from . import _engine
from ._engine import ItemChange

#: Inputs every area tool takes, after its own ``items`` / ``operation`` (Google's Ads MCP conventions).
COMMON_PROPERTIES: dict[str, Any] = {
    "customer_id": {"type": "string", "description": "Account id, digits, from list_accessible_customers."},
    "validate_only": {
        "type": "boolean",
        "description": "Default true: preview only, nothing changes; returns change_items (current and new value per "
        "field) and a checksum. Show them to the user; apply only after approval, with validate_only=false, the same "
        "parameters and the checksum.",
    },
    "checksum": {"type": "string", "description": "From the preview; required when validate_only=false."},
    "compact": {
        "type": "boolean",
        "description": "Answer without the per-field lines and serving state (for a caller that reads the verdicts).",
    },
    "allow_large_change": {
        "type": "boolean",
        "description": f"Allow an amount more than {_engine.JUMP_FACTOR}x up or down from its current value; ask the "
        "person first.",
    },
}

PREVIEW_NOTE = (
    " Preview first (validate_only, the default): nothing changes until the same call is sent with "
    "validate_only=false and the preview's checksum, after the user approves. The answer to that call says per item "
    "whether Google applied it (read back), refused it, or could not be confirmed. Never say a change is done until its "
    "item says applied; a created item's id is in results[i].id. unknown: say so and preview again before retrying. "
    "STALE: the item changed since the preview; preview again."
)


def customer_id(arguments: dict[str, Any]) -> str:
    value = str(arguments.get("customer_id") or "").replace("-", "").strip()
    if not value.isdigit():
        raise ValueError("customer_id must be the account's digits.")
    return value


def digits(value: Any, what: str) -> str:
    text = str(value or "").replace("-", "").strip()
    if not text.isdigit():
        raise ValueError(f"{what} must be digits.")
    return text


#: Resource-name segment -> (resource, the fields a person knows the item by; the first one set wins).
NAMED = {
    "campaigns": ("campaign", ("name",)),
    "adGroups": ("ad_group", ("name",)),
    "adGroupCriteria": ("ad_group_criterion", ("keyword.text",)),
    "labels": ("label", ("name",)),
    "sharedSets": ("shared_set", ("name",)),
    "assetGroups": ("asset_group", ("name",)),
    "assets": ("asset", ("youtube_video_asset.youtube_video_title", "name", "text_asset.text", "sitelink_asset.link_text", "callout_asset.callout_text",
                         "structured_snippet_asset.header")),
}


def names(client: Any, cid: str, resource_names: list[str]) -> dict[str, str]:
    """What a person calls each item (its name, a keyword's or an asset's text), one query per kind. An item not found,
    not made yet or of a kind not in NAMED is left out, and so is a kind whose read fails: a name is never worth a
    refusal."""
    probes = []
    for rn in dict.fromkeys(resource_names):
        parts = rn.split("/")
        if len(parts) == 4 and parts[2] in NAMED and "-" not in parts[3]:
            resource, fields = NAMED[parts[2]]
            probes.append(ItemChange(resource=resource, key=rn, operation="UPDATE", fields=dict.fromkeys(fields)))
    current: dict[str, dict[str, Any]] = {}
    for kind in {probe.resource for probe in probes}:  # one kind failing keeps the others' names
        try:
            current |= _engine.read_current(client, cid, [p for p in probes if p.resource == kind])
        except Exception:
            continue
    out = {}
    for rn, values in current.items():
        value = next((values.get(f) for f in NAMED[rn.split("/")[2]][1] if values.get(f)), None)
        if value:
            out[rn] = str(value)
    return out


def called(found: dict[str, str], rn: str, kind: str) -> str:
    """``campaign "Summer"`` when the name was found, else ``campaign 123``."""
    return f'{kind} "{found[rn]}"' if rn in found else f"{kind} {rn.rsplit('/', 1)[-1]}"


#: A name to finish once the names are read: plain text, and (resource name, kind) for each item it mentions.
Parts = list[str | tuple[str, str]]


def name_all(client: Any, cid: str, pending: list[tuple[ItemChange, Parts]]) -> None:
    """Name every pending change with one read per kind of item mentioned, not one per change."""
    found = names(client, cid, [part[0] for _, parts in pending for part in parts if isinstance(part, tuple)])
    for change, parts in pending:
        change.name = "".join(part if isinstance(part, str) else called(found, *part) for part in parts)


def resource_name(value: Any, cid: str, segment: str) -> str:
    """A resource name of this account and kind (``customers/{cid}/{segment}/...``); refuses anything else, so a
    quote or another account's item never reaches a query."""
    import re

    text = str(value or "").strip()
    if not re.fullmatch(rf"customers/{cid}/{re.escape(segment)}/[A-Za-z0-9_~-]+", text):
        raise ValueError(f"'{text[:60]}' is not a {segment} resource name of this account.")
    return text


def micros(amount: Any, what: str = "amount") -> int:
    """An amount in the account's currency (e.g. 25.50) as micros; must be more than 0."""
    try:
        value = float(amount)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number in the account's currency.") from None
    if value <= 0:
        raise ValueError(f"{what} must be more than 0.")
    return round(value * 1_000_000)


def items_of(arguments: dict[str, Any]) -> list[dict[str, Any]]:
    items = arguments.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("Give items: a list of at least one item to change.")
    if not all(isinstance(item, dict) for item in items):
        raise ValueError("Each item must be an object.")
    return items


def status(value: Any) -> str:
    text = str(value or "").upper()
    if text not in ("ENABLED", "PAUSED"):
        raise ValueError("status must be ENABLED or PAUSED.")
    return text


def current(client: Any, cid: str, resource: str, key: str, paths: list[str]) -> dict[str, Any]:
    """Current values of ``paths`` on one item (empty dict when it does not exist)."""
    probe = ItemChange(resource=resource, key=key, operation="UPDATE", fields=dict.fromkeys(paths))
    return _engine.read_current(client, cid, [probe]).get(key, {})


#: Which bid strategies use what a user sets, from Google's bid adjustment table (support.google.com/google-ads/answer/2732132).
#: Bids on keywords, ad groups and product groups count only under manual bidding.
USES_BIDS = ("MANUAL_CPC", "ENHANCED_CPC", "MANUAL_CPM", "MANUAL_CPV")
#: Location, ad schedule and audience adjustments count under manual bidding and Maximize clicks.
USES_ADJUSTMENTS = (*USES_BIDS, "TARGET_SPEND")
#: Device adjustments also count under target CPA (in the API: Maximize conversions with a target CPA).
USES_DEVICE_ADJUSTMENTS = (*USES_ADJUSTMENTS, "TARGET_CPA")


def bidding_of(
    client: Any, cid: str, *, campaign: str = "", ad_group: str = "", seen: dict[str, tuple[str, int]] | None = None
) -> tuple[str, int]:
    """(bid strategy type, target CPA micros) of a campaign, or of an ad group's campaign; ("", 0) when not found.
    ``seen`` keeps what one call has read already."""
    seen = {} if seen is None else seen
    key = campaign or ad_group
    if key not in seen:
        if not campaign:
            campaign = str(current(client, cid, "ad_group", ad_group, ["campaign"]).get("campaign") or "")
        now = current(client, cid, "campaign", campaign, ["bidding_strategy_type", "maximize_conversions.target_cpa_micros"]) if campaign else {}
        seen[key] = (str(now.get("bidding_strategy_type") or ""), int(now.get("maximize_conversions.target_cpa_micros") or 0))
    return seen[key]


def bid_note(strategy: str) -> str | None:
    """The card's warning for a max CPC bid Google won't use under ``strategy``."""
    if not strategy or strategy in USES_BIDS:
        return None
    return (f"Google ignores this bid while the campaign bids with {strategy}; switch the campaign to MANUAL_CPC "
            "(manage_campaigns) for bids to count.")


def adjustment_note(kind: str, value: float, strategy: str, target_cpa: int) -> str | None:
    """The card's warning for a bid adjustment Google won't use under ``strategy``. Excluding a device always counts."""
    if not strategy or value == 1.0 or (kind == "DEVICE" and value == 0):
        return None
    if kind == "DEVICE":
        used = strategy in USES_DEVICE_ADJUSTMENTS or (strategy == "MAXIMIZE_CONVERSIONS" and target_cpa > 0)
    else:
        used = strategy in USES_ADJUSTMENTS
    if used:
        return None
    return (f"Google ignores this adjustment while the campaign bids with {strategy}"
            + ("; only excluding the device (0) counts." if kind == "DEVICE" else "; only Manual CPC and Maximize clicks use it."))


def respond(
    client: Any,
    arguments: dict[str, Any],
    cid: str,
    changes: list[ItemChange],
    extra: dict[str, Any] | None = None,
    *,
    atomic: bool = False,
) -> list[TextContent]:
    if not changes:
        return [TextContent(type="text", text=json.dumps({"status": "NOTHING_TO_DO", "customer_id": cid, **(extra or {})}))]
    answer = _engine.run(
        client,
        cid,
        changes,
        validate_only=arguments.get("validate_only", True) is not False,
        checksum=arguments.get("checksum"),
        currency=str(arguments.get("_account_currency") or ""),
        allow_large_change=bool(arguments.get("allow_large_change")),
        atomic=atomic,
    )
    if answer.get("status") == "REFUSED":
        # A refused preview stays a tool error here: Qore raises no approval card for an error.
        raise ValueError("Google refused this change: " + "; ".join(
            f"{r['name']}: {r['reason']}" if r["name"] else r["reason"] for r in answer["refusals"]
        ))
    if arguments.get("compact"):
        answer = _engine.compact(answer)
    return [TextContent(type="text", text=json.dumps({**answer, **(extra or {})}))]
