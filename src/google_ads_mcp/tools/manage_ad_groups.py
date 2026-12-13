"""Tool: manage_ad_groups — an ad group's status, name and default max CPC, and a Demand Gen ad group's channels.

Google asks for all seven selected channels on every update (research/15 04 §2B): a channel the person doesn't name
keeps its current value, read just before, so naming one never switches the others off.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from ..launch.demand_gen import CHANNELS
from . import _area
from ._engine import ItemChange

CONTROLS = "demand_gen_ad_group_settings.channel_controls"
STRATEGIES = ("ALL_CHANNELS", "ALL_OWNED_AND_OPERATED_CHANNELS")
LABELS = {"cpc_bid_micros": "default max CPC", f"{CONTROLS}.channel_strategy": "channels",
          **{f"{CONTROLS}.selected_channels.{c}": f"channel: {c.replace('_', ' ')}" for c in CHANNELS}}

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {"AdGroup": frozenset({"status", "name", "cpc_bid_micros", CONTROLS})}

TOOL = Tool(
    name="manage_ad_groups",
    description=(
        "Change ad groups: status (ENABLED/PAUSED), name, cpc_bid (default max CPC in the account's currency; "
        "keywords without their own bid use it). Demand Gen ad groups: channels ALL_CHANNELS (every Google channel) or "
        "ALL_OWNED_AND_OPERATED_CHANNELS (Google's own: no Display Network), or selected_channels {youtube_in_stream, "
        "youtube_in_feed, youtube_shorts, discover, gmail, display, maps: true/false} to choose channels one by one; a "
        "channel not named keeps its current setting (on when the ad group serves on all channels; on except display "
        "on Google's own), at least one stays on. Only the fields given change." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["UPDATE"]},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "ad_group_id": {"type": "string"},
                        "status": {"type": "string", "enum": ["ENABLED", "PAUSED"]},
                        "name": {"type": "string"},
                        "cpc_bid": {"type": "number"},
                        "channels": {"type": "string", "enum": list(STRATEGIES)},
                        "selected_channels": {"type": "object", "properties": {c: {"type": "boolean"} for c in CHANNELS}},
                    },
                    "required": ["ad_group_id"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _channels(client: Any, cid: str, key: str, item: dict[str, Any], where: str) -> tuple[dict[str, Any], list[str]]:
    """The channel fields of an update (a strategy, or all seven selected channels) and the card's warnings."""
    if item.get("channels") is not None and item.get("selected_channels") is not None:
        raise ValueError(f"{where}: give channels (a strategy) or selected_channels, not both.")
    campaign = str(_area.current(client, cid, "ad_group", key, ["campaign"]).get("campaign") or "")
    kind = _area.current(client, cid, "campaign", campaign, ["advertising_channel_type"]).get(
        "advertising_channel_type") if campaign else None
    if kind and kind != "DEMAND_GEN":  # not found: the engine says so
        raise ValueError(f"{where} is in a {str(kind).replace('_', ' ').lower()} campaign; channels are only for Demand "
                         "Gen ad groups.")
    if item.get("channels") is not None:
        strategy = str(item["channels"]).upper()
        if strategy not in STRATEGIES:
            raise ValueError(f"{where}: channels is ALL_CHANNELS or ALL_OWNED_AND_OPERATED_CHANNELS; to choose channels "
                             "one by one, give selected_channels.")
        return {f"{CONTROLS}.channel_strategy": strategy}, []
    named = item["selected_channels"]
    if not isinstance(named, dict) or not named:
        raise ValueError(f"{where}: selected_channels names channels with true or false, e.g. {{\"display\": false}}.")
    named = {str(c).lower(): v for c, v in named.items()}
    unknown = sorted(set(named) - set(CHANNELS))
    if unknown:
        raise ValueError(f"{where}: unknown channel {unknown[0]!r}; choose from {', '.join(CHANNELS)}.")
    if not all(isinstance(v, bool) for v in named.values()):
        raise ValueError(f"{where}: each channel in selected_channels is true or false.")
    paths = {c: f"{CONTROLS}.selected_channels.{c}" for c in CHANNELS}
    now = _area.current(client, cid, "ad_group", key, [f"{CONTROLS}.channel_config", f"{CONTROLS}.channel_strategy",
                                                       *paths.values()])
    strategy = now.get(f"{CONTROLS}.channel_strategy")
    strategy = None if strategy in ("UNSPECIFIED", "UNKNOWN", 0) else strategy  # unset: Google's default
    warnings = [] if now.get(f"{CONTROLS}.channel_config") == "SELECTED_CHANNELS" else [
        f"The ad group serves on {strategy or 'ALL_CHANNELS'} now; from here on only the channels set to true."]
    if now.get(f"{CONTROLS}.channel_config") == "SELECTED_CHANNELS":
        kept = {c: bool(now.get(paths[c])) for c in CHANNELS}
    else:  # all channels (Google's default), or Google's own: every channel but the Display Network
        kept = {c: strategy != "ALL_OWNED_AND_OPERATED_CHANNELS" or c != "display" for c in CHANNELS}
    chosen = {**kept, **named}
    if not any(chosen.values()):
        raise ValueError(f"{where}: at least one channel must stay on.")
    return {paths[c]: chosen[c] for c in CHANNELS}, warnings


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    changes = []
    seen: dict[str, tuple[str, int]] = {}
    for item in _area.items_of(arguments):
        ad_group_id = _area.digits(item.get("ad_group_id"), "ad_group_id")
        fields: dict[str, Any] = {}
        if item.get("status") is not None:
            fields["status"] = _area.status(item["status"])
        if item.get("name"):
            fields["name"] = str(item["name"]).strip()
        if item.get("cpc_bid") is not None:
            fields["cpc_bid_micros"] = _area.micros(item["cpc_bid"], "cpc_bid")
        key = f"customers/{cid}/adGroups/{ad_group_id}"
        warnings: list[str] = []
        if item.get("channels") is not None or item.get("selected_channels") is not None:
            channels, warnings = _channels(client, cid, key, item, f"Ad group {ad_group_id}")
            fields.update(channels)
        if not fields:
            raise ValueError(f"Ad group {ad_group_id}: nothing to change.")
        note = _area.bid_note(_area.bidding_of(client, cid, ad_group=key, seen=seen)[0]) if "cpc_bid_micros" in fields else None
        changes.append(
            ItemChange(resource="ad_group", key=key, operation="UPDATE",
                       fields=fields, entity="Ad group", name_field="name", labels=LABELS,
                       warnings=warnings + ([note] if note else []))
        )
    return _area.respond(client, arguments, cid, changes)
