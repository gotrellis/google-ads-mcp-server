"""Tool: manage_ad_groups — an ad group's status (or removal), name, bids, rotation, URL options, targeting settings, and
a Demand Gen ad group's channels.

Google asks for all seven selected channels on every update (research/15 04 §2B): a channel the person doesn't name
keeps its current value, read just before, so naming one never switches the others off.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from .. import settings
from ..launch.demand_gen import CHANNELS
from . import _area, _engine
from ._engine import ItemChange

CONTROLS = "demand_gen_ad_group_settings.channel_controls"
STRATEGIES = ("ALL_CHANNELS", "ALL_OWNED_AND_OPERATED_CHANNELS")
ROTATION = {"OPTIMIZE": "Optimize: prefer best performing ads", "ROTATE_FOREVER": "Do not optimize: rotate ads indefinitely"}
DIMENSIONS = {d: d.replace("_", " ").lower() for d in (
    "KEYWORD", "AUDIENCE", "TOPIC", "GENDER", "AGE_RANGE", "PLACEMENT", "PARENTAL_STATUS", "INCOME_RANGE")}
STATUSES = ("ENABLED", "PAUSED", "REMOVED")
URL_LABELS = {"tracking_url_template": "Tracking template", "final_url_suffix": "Final URL suffix",
              "url_custom_parameters": "Custom parameters"}
LABELS = {"cpc_bid_micros": "default max CPC", "cpm_bid_micros": "max CPM", "cpv_bid_micros": "max CPV",
          "target_cpa_micros": "target CPA", "target_cpm_micros": "target CPM", "target_cpc_micros": "target CPC",
          "target_cpv_micros": "target CPV", "display_custom_bid_dimension": "Display bid applies to", "target_roas": "target ROAS",
          "ad_rotation_mode": "ad rotation", **URL_LABELS, "optimized_targeting_enabled": "optimized targeting",
          "exclude_demographic_expansion": "keep optimized targeting within age and gender",
          "ai_max_ad_group_setting.disable_search_term_matching": "AI Max search term matching",
          "excluded_parent_asset_field_types": "campaign and account assets not used",
          "targeting_setting.target_restrictions": "audience mode", f"{CONTROLS}.channel_strategy": "channels",
          **{f"{CONTROLS}.selected_channels.{c}": f"channel: {c.replace('_', ' ')}" for c in CHANNELS}}

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {"AdGroup": frozenset({
    "status", "name", "cpc_bid_micros", "cpm_bid_micros", "cpv_bid_micros", "target_cpa_micros", "target_cpm_micros",
    "target_cpc_micros", "target_cpv_micros", "display_custom_bid_dimension",
    "target_roas", "ad_rotation_mode", "tracking_url_template", "final_url_suffix", "url_custom_parameters",
    "optimized_targeting_enabled", "exclude_demographic_expansion", "ai_max_ad_group_setting.disable_search_term_matching",
    "excluded_parent_asset_field_types", "targeting_setting.target_restrictions", CONTROLS})}
#: Settings that take their reading from the item's current values.
BIDS = {"cpc_bid": "cpc_bid_micros", "cpm_bid": "cpm_bid_micros", "cpv_bid": "cpv_bid_micros"}

TOOL = Tool(
    name="manage_ad_groups",
    description=(
        "Change ad groups: status (ENABLED/PAUSED, or REMOVED: permanent, alone), name, bids in the account's currency "
        "(cpc_bid default max CPC; cpm_bid and cpv_bid for Display and Video ad groups; counted only under manual "
        "bidding, the card warns otherwise), target_cpa, target_roas (percent: 400 means 400%), target_cpm, target_cpc, target_cpv (Display/Video/Demand Gen ad groups), display_bid_dimension (KEYWORD, AUDIENCE, TOPIC, GENDER, AGE_RANGE, PLACEMENT, PARENTAL_STATUS or INCOME_RANGE: what a Display ad group's bid applies to), ad_rotation "
        "(OPTIMIZE/ROTATE_FOREVER), tracking_template, final_url_suffix, custom_parameters [{key, value}] (\"\" or [] "
        "clears), optimized_targeting and exclude_demographic_expansion (true/false), ai_max_search_term_matching "
        "(true/false), excluded_parent_assets (list of asset types the ad group should not use, e.g. SITELINK, CALLOUT; "
        "[] clears), audience_mode (OBSERVATION or TARGETING). Demand Gen ad groups: channels ALL_CHANNELS (every Google channel) or "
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
                        "status": {"type": "string", "enum": list(STATUSES)},
                        "name": {"type": "string"},
                        "cpc_bid": {"type": "number"},
                        "cpm_bid": {"type": "number"},
                        "cpv_bid": {"type": "number"},
                        "target_cpa": {"type": "number"},
                        "target_roas": {"type": "number", "description": "percent: 400 means 400%"},
                        "target_cpm": {"type": "number"},
                        "target_cpc": {"type": "number"},
                        "target_cpv": {"type": "number"},
                        "display_bid_dimension": {"type": "string", "enum": list(DIMENSIONS)},
                        "ad_rotation": {"type": "string", "enum": list(ROTATION)},
                        "tracking_template": {"type": "string"},
                        "final_url_suffix": {"type": "string"},
                        "custom_parameters": {"type": "array", "items": {"type": "object", "properties": {
                            "key": {"type": "string"}, "value": {"type": "string"}}, "required": ["key", "value"]}},
                        "optimized_targeting": {"type": "boolean"},
                        "exclude_demographic_expansion": {"type": "boolean"},
                        "ai_max_search_term_matching": {"type": "boolean"},
                        "excluded_parent_assets": {"type": "array", "items": {"type": "string"}},
                        "audience_mode": {"type": "string", "enum": ["OBSERVATION", "TARGETING"]},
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
    paths = {c: f"{CONTROLS}.selected_channels.{c}" for c in CHANNELS}
    # Its campaign and, for channels chosen one by one, its channels now: one read.
    chosen_now = [] if item.get("channels") is not None else [f"{CONTROLS}.channel_config", f"{CONTROLS}.channel_strategy",
                                                              *paths.values()]
    now = _area.current(client, cid, "ad_group", key, ["campaign", *chosen_now])
    campaign = str(now.get("campaign") or "")
    kind = _area.current(client, cid, "campaign", campaign, ["advertising_channel_type"]).get(
        "advertising_channel_type") if campaign else None
    if kind and kind != "DEMAND_GEN":  # not found: the engine says so
        raise ValueError(f"{where} is in a {_engine.lower_words(str(kind))} campaign; channels are only for Demand "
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


def _settings(client: Any, cid: str, key: str, item: dict[str, Any], where: str) -> dict[str, Any]:
    """The fields of every setting the item names, through the launch's builders (settings.py)."""
    fields: dict[str, Any] = {}
    for given, path in (("target_cpa", "target_cpa_micros"), ("target_cpm", "target_cpm_micros"),
                        ("target_cpc", "target_cpc_micros"), ("target_cpv", "target_cpv_micros"), *BIDS.items()):
        if item.get(given) is not None:
            fields[path] = _area.micros(item[given], given)
    if item.get("target_roas") is not None:
        fields.update(settings.fields(["target_roas_override"], {"target_roas_override": item["target_roas"]}, cid)[0])
    if item.get("display_bid_dimension") is not None:
        dimension = str(item["display_bid_dimension"]).upper()
        if dimension not in DIMENSIONS:
            raise ValueError(f"{where}: display_bid_dimension is one of {', '.join(DIMENSIONS)}.")
        fields["display_custom_bid_dimension"] = dimension
    if item.get("ad_rotation") is not None:
        rotation = str(item["ad_rotation"]).upper()
        if rotation not in ROTATION:
            raise ValueError(f"{where}: ad_rotation is OPTIMIZE or ROTATE_FOREVER.")
        fields["ad_rotation_mode"] = rotation
    fields.update(settings.fields(settings.URL_OPTIONS, item, cid)[0])
    if item.get("optimized_targeting") is not None:
        fields["optimized_targeting_enabled"] = settings.switch(item["optimized_targeting"], "optimized_targeting")
    if item.get("exclude_demographic_expansion") is not None:
        if fields.get("optimized_targeting_enabled") is False:
            raise ValueError(f"{where}: exclude_demographic_expansion needs optimized targeting on.")
        fields["exclude_demographic_expansion"] = settings.switch(item["exclude_demographic_expansion"], "exclude_demographic_expansion")
    if item.get("ai_max_search_term_matching") is not None:
        fields["ai_max_ad_group_setting.disable_search_term_matching"] = not settings.switch(item["ai_max_search_term_matching"], "ai_max_search_term_matching")
    if item.get("excluded_parent_assets") is not None:
        fields.update(settings.fields(["excluded_account_assets"], {"excluded_account_assets": item["excluded_parent_assets"]}, cid)[0])
    if item.get("audience_mode") is not None:
        path = "targeting_setting.target_restrictions"
        now = _area.current(client, cid, "ad_group", key, [path])
        fields.update(settings.fields(["audience_mode"], {"audience_mode": item["audience_mode"], "current": now}, cid)[0])
    return fields


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    changes = []
    seen: dict[str, tuple[str, int]] = {}
    for item in _area.items_of(arguments):
        ad_group_id = _area.digits(item.get("ad_group_id"), "ad_group_id")
        key = f"customers/{cid}/adGroups/{ad_group_id}"
        if item.get("status") is not None and _area.status(item["status"], STATUSES) == "REMOVED":
            if {k for k, v in item.items() if v is not None} - {"ad_group_id", "status"}:
                raise ValueError(f"Ad group {ad_group_id}: an ad group being removed takes no other change.")
            changes.append(_area.removal(client, cid, key, "ad group"))
            continue
        fields: dict[str, Any] = {}
        if item.get("status") is not None:
            fields["status"] = _area.status(item["status"])
        if item.get("name"):
            fields["name"] = str(item["name"]).strip()
        fields.update(_settings(client, cid, key, item, f"Ad group {ad_group_id}"))
        warnings: list[str] = []
        if item.get("channels") is not None or item.get("selected_channels") is not None:
            channels, warnings = _channels(client, cid, key, item, f"Ad group {ad_group_id}")
            fields.update(channels)
        if not fields:
            raise ValueError(f"Ad group {ad_group_id}: nothing to change.")
        if any(p in fields for p in (*BIDS.values(), *_area.TARGET_USERS)):
            strategy = _area.bidding_of(client, cid, ad_group=key, seen=seen)[0]
            notes = [_area.bid_note(strategy)] if any(p in fields for p in BIDS.values()) else []
            notes += [_area.target_note(p, strategy) for p in _area.TARGET_USERS if p in fields]
            warnings += [n for n in dict.fromkeys(notes) if n]
        changes.append(
            ItemChange(resource="ad_group", key=key, operation="UPDATE",
                       fields=fields, entity="Ad group", name_field="name", labels=LABELS, shown_as={**ROTATION, **DIMENSIONS},
                       warnings=warnings)
        )
    return _area.respond(client, arguments, cid, changes)
