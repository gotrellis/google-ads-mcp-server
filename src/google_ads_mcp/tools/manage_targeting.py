"""Tool: manage_targeting — who, where and when a campaign or ad group reaches: locations, radius, ad schedule,
devices, languages, audiences (user lists, custom, Google and combined segments, life events) and their mode,
demographics, placements, YouTube channels and videos, topics, pages, and exclusions (IP addresses, content labels,
brand lists), with their bid adjustments, bids, pause and removal.

A bid adjustment is a plain multiplier (1.2 = +20%, 0.8 = -20%); Q works out percentages. Device adjustments go on the
device criteria Google already keeps for each campaign (read, never assumed). Location ids come from find_locations.
Every criterion's fields come from the launch's builders in ``settings``; a criterion itself is immutable (added or
removed), so only its bid adjustment, bid and status change.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from .. import settings
from . import _area, _engine, _planning
from ._engine import ItemChange

KINDS = ("LOCATION", "AD_SCHEDULE", "DEVICE", "AUDIENCE", "LANGUAGE", "BRAND_LIST", "PLACEMENT", "TOPIC", "AGE", "GENDER",
         "PARENTAL_STATUS", "INCOME", "USER_INTEREST", "LIFE_EVENT", "COMBINED_AUDIENCE", "PROXIMITY", "IP_BLOCK", "WEBPAGE",
         "CONTENT_LABEL", "YOUTUBE_CHANNEL", "YOUTUBE_VIDEO")
ACTIONS = ("ADD", "REMOVE", "SET_ADJUSTMENT", "SET_MODE", "PAUSE", "ENABLE", "SET_BID")
DEVICES = ("MOBILE", "DESKTOP", "TABLET", "CONNECTED_TV")
LABELS = {"bid_modifier": "bid adjustment", "negative": "excluded"}
#: Kinds a campaign holds and its ad groups don't (LOCATION and LANGUAGE too, unless the campaign is Demand Gen with
#: per-ad-group targeting).
CAMPAIGN_ONLY = ("AD_SCHEDULE", "BRAND_LIST", "PROXIMITY", "IP_BLOCK", "CONTENT_LABEL")
#: Kinds that only exclude here (brand inclusions are manage_campaigns') and kinds Google only targets.
EXCLUDE_ONLY = ("BRAND_LIST", "IP_BLOCK", "CONTENT_LABEL")
TARGET_ONLY = ("COMBINED_AUDIENCE", "PROXIMITY")
#: The audience kinds, whose criteria narrow who sees the ads or are only watched (SET_MODE).
AUDIENCES = ("AUDIENCE", "USER_INTEREST", "LIFE_EVENT", "COMBINED_AUDIENCE")
DEMOGRAPHIC_KINDS = {"AGE": "AGE_RANGE", "GENDER": "GENDER", "PARENTAL_STATUS": "PARENTAL_STATUS", "INCOME": "INCOME_RANGE"}
#: A placement kind -> the item keys it takes (one of them).
PLACEMENT_KINDS = {"PLACEMENT": ("url", "app_id"), "YOUTUBE_CHANNEL": ("youtube_channel_id",),
                   "YOUTUBE_VIDEO": ("youtube_video_id",)}
WORDS = {"YOUTUBE_CHANNEL": "YouTube channel", "YOUTUBE_VIDEO": "YouTube video", "IP_BLOCK": "IP address",
         "USER_INTEREST": "Google segment", "COMBINED_AUDIENCE": "Combined segment", "PROXIMITY": "Radius",
         "WEBPAGE": "Page", "INCOME": "Household income"}
#: A criterion bid's field under the campaign's bid strategy (Display CPM, Video CPV; otherwise a max CPC).
BID_FIELDS = {"MANUAL_CPM": "cpm_bid_micros", "MANUAL_CPV": "cpv_bid_micros"}
_MODE = "targeting_setting.target_restrictions"

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py). A criterion itself
#: (its location, placement, audience...) is immutable: it is added or removed, never changed.
CHANGES: dict[str, frozenset[str]] = {
    "CampaignCriterion": frozenset({"bid_modifier", "status"}),
    "AdGroupCriterion": frozenset({"bid_modifier", "status", "cpc_bid_micros", "cpm_bid_micros", "cpv_bid_micros"}),
    "AdGroupBidModifier": frozenset({"bid_modifier"}),
    "Campaign": frozenset({_MODE}),
    "AdGroup": frozenset({_MODE}),
}

_STRING_KEYS = ("criterion_id", "location_id", "day", "audience_id", "custom_audience_id", "language", "brand_list_id",
                "url", "app_id", "youtube_channel_id", "youtube_video_id", "topic_id", "value", "user_interest_id",
                "life_event_id", "combined_audience_id", "content_label", "ip_address", "units")

TOOL = Tool(
    name="manage_targeting",
    description=(
        "Campaign (or ad group) targeting. items: [{campaign_id, ad_group_id?, kind, action, ...}]. Kinds and what they "
        "take: LOCATION (location_id from find_locations), LANGUAGE (language name or code); on an ad group only in a "
        "Demand Gen campaign with per-ad-group targeting. AD_SCHEDULE (day MONDAY..SUNDAY, start_hour, end_hour 0-24, "
        "start_minute/end_minute 0, 15, 30 or 45). DEVICE (device MOBILE/DESKTOP/TABLET/CONNECTED_TV; SET_ADJUSTMENT "
        "only, 0 excludes the device). AUDIENCE (audience_id = a user list, or custom_audience_id = a custom segment "
        "from manage_custom_segments), USER_INTEREST (user_interest_id: in-market, affinity, detailed demographics), "
        "LIFE_EVENT (life_event_id), COMBINED_AUDIENCE (combined_audience_id); ids from search (user_interest, "
        "life_event, combined_audience). AGE, GENDER, PARENTAL_STATUS, INCOME (value: AGE_RANGE_18_24.., MALE/FEMALE/"
        "UNDETERMINED, PARENT/NOT_A_PARENT/UNDETERMINED, INCOME_RANGE_90_UP..). PLACEMENT (url of a site, or app_id "
        "1-<iOS id> / 2-<Android package>), YOUTUBE_CHANNEL (youtube_channel_id), YOUTUBE_VIDEO (youtube_video_id), "
        "TOPIC (topic_id from search: topic_constant). PROXIMITY (radius, units MILES/KILOMETERS, address {city_name, "
        "postal_code, country_code...} or latitude+longitude; campaign). WEBPAGE (url: a page; exclude on a campaign "
        "keeps final URL expansion off it). Campaign exclusions only: IP_BLOCK (ip_address), CONTENT_LABEL "
        "(content_label e.g. TRAGEDY, JUVENILE, SEXUALLY_SUGGESTIVE), BRAND_LIST (brand_list_id; brand inclusions are "
        "manage_campaigns'). exclude: true excludes (not for COMBINED_AUDIENCE, custom segments or PROXIMITY). Actions: "
        "ADD; REMOVE, PAUSE, ENABLE (criterion_id); SET_ADJUSTMENT (criterion_id, or device; bid_adjustment a "
        "multiplier 0.1-10, 1.2 = +20%); SET_BID (ad group criterion_id, bid in the account's currency: a CPM, CPV or "
        "max CPC by the campaign's bid strategy); SET_MODE (mode TARGETING narrows who sees the ads to the audiences, "
        "OBSERVATION only watches them; on the campaign, or the ad group with ad_group_id). An added audience follows "
        "that mode."
        " A campaign without an EU political ads declaration takes no location change: ask the person whether it has EU political ads, set eu_political_ads (manage_campaigns), then add the location." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "campaign_id": {"type": "string"},
                        "ad_group_id": {"type": "string"},
                        "kind": {"type": "string", "enum": list(KINDS)},
                        "action": {"type": "string", "enum": list(ACTIONS)},
                        **{key: {"type": "string"} for key in _STRING_KEYS},
                        "exclude": {"type": "boolean"},
                        "start_hour": {"type": "integer"},
                        "end_hour": {"type": "integer"},
                        "start_minute": {"type": "integer", "enum": list(settings.MINUTES)},
                        "end_minute": {"type": "integer", "enum": list(settings.MINUTES)},
                        "device": {"type": "string", "enum": list(DEVICES)},
                        "radius": {"type": "number"},
                        "latitude": {"type": "number"},
                        "longitude": {"type": "number"},
                        "address": {"type": "object"},
                        "mode": {"type": "string", "enum": ["TARGETING", "OBSERVATION"]},
                        "bid": {"type": "number"},
                        "bid_adjustment": {"type": "number"},
                    },
                    "required": ["campaign_id", "kind", "action"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _word(kind: str) -> str:
    return WORDS.get(kind) or kind.replace("_", " ").capitalize()


def _adjustment(value: Any, *, allow_zero: bool = False) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("bid_adjustment must be a number, e.g. 1.2 for +20%.") from None
    if allow_zero and number == 0:
        return 0.0
    if not 0.1 <= number <= 10:
        raise ValueError("bid_adjustment must be between 0.1 and 10 (0 excludes a device).")
    return number


def _need(item: dict[str, Any], key: str, kind: str) -> Any:
    if item.get(key) in (None, ""):
        raise ValueError(f"{kind} needs {key}.")
    return item[key]


def _criterion_fields(client: Any, cid: str, item: dict[str, Any], kind: str) -> tuple[dict[str, Any], _area.Parts]:
    """The criterion's fields, from the launch's builders in ``settings``, and its name in words (a part to read is a
    (resource name, kind) the shared namer looks up)."""
    if kind == "LOCATION":
        fields = settings.location(_need(item, "location_id", kind))
        return fields, [f"Location {fields['location.geo_target_constant'].rsplit('/', 1)[-1]}"]
    if kind == "AD_SCHEDULE":
        fields = settings.ad_schedule({k: item.get(k) for k in ("day", "start_hour", "end_hour", "start_minute", "end_minute")})
        minute = {v: k for k, v in settings.MINUTES.items()}
        return fields, [f"{fields['ad_schedule.day_of_week'].title()} {fields['ad_schedule.start_hour']:02d}:"
                        f"{minute[fields['ad_schedule.start_minute']]:02d}-{fields['ad_schedule.end_hour']:02d}:"
                        f"{minute[fields['ad_schedule.end_minute']]:02d}"]
    if kind == "AUDIENCE":
        if item.get("audience_id") and item.get("custom_audience_id"):
            raise ValueError("An audience is one segment: give audience_id or custom_audience_id (a user list or a custom "
                             "segment), not both.")
        if not (item.get("audience_id") or item.get("custom_audience_id")):
            raise ValueError("AUDIENCE needs audience_id (a user list) or custom_audience_id (a custom segment).")
        segment, word = ("custom_audience", "Custom segment") if item.get("custom_audience_id") else ("user_list", "Audience")
        fields = settings.audience(cid, {segment: item.get("custom_audience_id") or item["audience_id"]}, [segment])
        return fields, [(fields[settings.SEGMENTS[segment][0]], word)]
    if kind in ("USER_INTEREST", "COMBINED_AUDIENCE"):
        segment = kind.lower()
        fields = settings.audience(cid, {segment: _need(item, f"{segment}_id", kind)}, [segment])
        return fields, [(fields[settings.SEGMENTS[segment][0]], _word(kind))]
    if kind == "LIFE_EVENT":
        fields = settings.life_event(_need(item, "life_event_id", kind))
        return fields, [(f"customers/{cid}/lifeEvents/{fields['life_event.life_event_id']}", "Life event")]
    if kind == "TOPIC":
        fields = settings.topic(_need(item, "topic_id", kind))
        return fields, [(fields["topic.topic_constant"], "Topic")]
    if kind in DEMOGRAPHIC_KINDS:
        field, value = settings.demographic({"type": DEMOGRAPHIC_KINDS[kind], "value": _need(item, "value", kind)}, kind)
        return {field: value}, [f"{_word(kind)} unknown" if value == "UNDETERMINED" else settings.DEMOGRAPHIC_WORDS[value]]
    if kind in PLACEMENT_KINDS:
        given = [k for k in PLACEMENT_KINDS[kind] if item.get(k)]
        if len(given) != 1:
            raise ValueError(f"{kind} takes one of {', '.join(PLACEMENT_KINDS[kind])}.")
        fields = settings.placement(given[0], item[given[0]])
        word = settings.PLACEMENTS[given[0]][1]
        return fields, [f"{word[:1].upper()}{word[1:]} {next(iter(fields.values()))}"]
    if kind == "PROXIMITY":
        fields = settings.radius({k: item.get(k) for k in ("radius", "units", "address", "latitude", "longitude")})
        place = (", ".join(str(v) for v in item["address"].values()) if isinstance(item.get("address"), dict) and item["address"]
                 else f"{item['latitude']}, {item['longitude']}")
        return fields, [f"{fields['proximity.radius']:g} {fields['proximity.radius_units'].lower()} around {place}"]
    if kind == "IP_BLOCK":
        fields = settings.ip_block(_need(item, "ip_address", kind))
        return fields, [f"IP address {fields['ip_block.ip_address']}"]
    if kind == "WEBPAGE":
        fields = settings.webpage(_need(item, "url", kind))
        return fields, [f"Page {fields['webpage.criterion_name']}"]
    if kind == "CONTENT_LABEL":
        fields = settings.content_label(_need(item, "content_label", kind))
        return fields, [f"Content: {fields['content_label.type_'].lower().replace('_', ' ')}"]
    if kind == "LANGUAGE":
        language = _planning.language_resource(client, cid, item.get("language"))
        if language is None:
            raise ValueError("Give the language, e.g. English or en.")
        return settings.language(language[0].rsplit("/", 1)[-1]), [language[1]]
    if kind == "BRAND_LIST":
        brand_list = _area.digits(item.get("brand_list_id"), "brand_list_id")
        return settings.brand_list(cid, brand_list), [f"Brand list {brand_list}"]
    raise ValueError(f"{kind} can't be added; use SET_ADJUSTMENT for devices.")


def _places_on_ad_group(client: Any, cid: str, campaign: str) -> bool:
    """Whether the campaign's ad groups hold their own locations and languages (Demand Gen, per-ad-group targeting)."""
    now = _area.current(client, cid, "campaign", campaign, ["advertising_channel_type", "demand_gen_campaign_settings.upgraded_targeting"])
    return now.get("advertising_channel_type") == "DEMAND_GEN" and bool(now.get("demand_gen_campaign_settings.upgraded_targeting"))


def _device(client: Any, cid: str, item: dict[str, Any], ad_group: str | None, campaign: str) -> ItemChange:
    device = str(item.get("device") or "").upper()
    if device not in DEVICES:
        raise ValueError("device must be MOBILE, DESKTOP, TABLET or CONNECTED_TV.")
    adjustment = _adjustment(item.get("bid_adjustment"), allow_zero=True)
    resource = "ad_group_bid_modifier" if ad_group else "campaign_criterion"
    scope = f"ad_group_bid_modifier.ad_group = '{ad_group}'" if ad_group else (
        f"campaign_criterion.campaign = '{campaign}' AND campaign_criterion.type = 'DEVICE'")
    query = f"SELECT {resource}.resource_name, {resource}.device.type FROM {resource} WHERE {scope}"
    service = client.get_service("GoogleAdsService")
    for row in service.search(customer_id=cid, query=query):
        found = getattr(row, resource)
        kind = getattr(found.device, "type_", None) or getattr(found.device, "type", None)
        if _engine._plain(kind) == device:
            return ItemChange(resource=resource, key=found.resource_name, operation="UPDATE", fields={"bid_modifier": adjustment},
                              entity=f"{device.title()} devices", name=f"{device.title()} devices", labels=LABELS)
    parent = {"ad_group": ad_group} if ad_group else {"campaign": campaign}
    return ItemChange(resource=resource, key=f"{campaign}/device-{device}", operation="CREATE",
                      fields={**parent, "device.type": device, "bid_modifier": adjustment},
                      entity=f"{device.title()} devices", name=f"{device.title()} devices", labels=LABELS)


def _noted(client: Any, cid: str, campaign: str, kind: str, change: ItemChange, seen: dict[str, tuple[str, int]]) -> ItemChange:
    """``change`` with a warning when Google won't use its bid adjustment under the campaign's bid strategy."""
    if "bid_modifier" in change.fields:
        note = _area.adjustment_note(kind, float(change.fields["bid_modifier"]), *_area.bidding_of(client, cid, campaign=campaign, seen=seen))
        if note:
            change.warnings.append(note)
    return change


def _add(client: Any, cid: str, item: dict[str, Any], kind: str, parent: tuple[str, str], index: int,
         pending: list[tuple[ItemChange, _area.Parts]]) -> ItemChange:
    fields, parts = _criterion_fields(client, cid, item, kind)
    word = "A custom segment" if item.get("custom_audience_id") else _word(kind)
    if item.get("exclude") and (kind in TARGET_ONLY or item.get("custom_audience_id")):
        raise ValueError(f"{word} can't be excluded: Google only targets it.")
    negative = kind in EXCLUDE_ONLY or bool(item.get("exclude"))
    fields = {parent[0]: parent[1], **fields, **({"negative": True} if negative else {})}
    if item.get("bid_adjustment") is not None:
        if negative or kind == "LANGUAGE":
            raise ValueError("An excluded item or a language takes no bid adjustment.")
        fields["bid_modifier"] = _adjustment(item["bid_adjustment"])
    change = ItemChange(resource=f"{parent[0]}_criterion", key=f"{parent[1]}/new-{index + 1}", operation="CREATE", fields=fields,
                        entity=_word(kind), labels={**LABELS, **{p: "" for p in fields if p != "bid_modifier"}},
                        write_only=["webpage.conditions"] if "webpage.conditions" in fields else [])
    pending.append((change, [*parts, " (excluded)" if negative else ""]))
    return change


def _mode(client: Any, cid: str, item: dict[str, Any], kind: str, campaign: str, ad_group: str | None) -> ItemChange:
    """Whether the campaign's (or ad group's) audiences narrow who sees the ads or are only watched: the launch's
    ``audience_mode`` setting, other targeting dimensions kept."""
    if kind not in AUDIENCES:
        raise ValueError("SET_MODE sets how audiences count: give kind AUDIENCE and mode TARGETING or OBSERVATION.")
    resource, key = ("ad_group", ad_group) if ad_group else ("campaign", campaign)
    now = _area.current(client, cid, resource, key, [_MODE])
    fields = settings.fields(["audience_mode"], {"audience_mode": item.get("mode"), "current": now}, cid)[0]
    return ItemChange(resource=resource, key=key, operation="UPDATE", fields=fields, entity=resource.replace("_", " ").capitalize(),
                      name_field="name", labels={_MODE: "audience mode"})


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    changes: list[ItemChange] = []
    pending: list[tuple[ItemChange, _area.Parts]] = []
    seen: dict[str, tuple[str, int]] = {}
    for index, item in enumerate(_area.items_of(arguments)):
        campaign_id = _area.digits(item.get("campaign_id"), "campaign_id")
        campaign = f"customers/{cid}/campaigns/{campaign_id}"
        ad_group_id = _area.digits(item["ad_group_id"], "ad_group_id") if item.get("ad_group_id") else None
        ad_group = f"customers/{cid}/adGroups/{ad_group_id}" if ad_group_id else None
        kind, action = str(item.get("kind") or "").upper(), str(item.get("action") or "").upper()
        if kind not in KINDS or action not in ACTIONS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}; action one of {', '.join(ACTIONS)}.")
        if kind == "DEVICE":
            if action != "SET_ADJUSTMENT":
                raise ValueError("Devices are always targeted; use SET_ADJUSTMENT (0 excludes a device).")
            changes.append(_noted(client, cid, campaign, "DEVICE", _device(client, cid, item, ad_group, campaign), seen))
            continue
        if action == "SET_MODE":
            changes.append(_mode(client, cid, item, kind, campaign, ad_group))
            continue
        if ad_group and (kind in CAMPAIGN_ONLY or kind in ("LOCATION", "LANGUAGE") and not _places_on_ad_group(client, cid, campaign)):
            if kind in CAMPAIGN_ONLY:
                raise ValueError(f"{_word(kind)} is set on the campaign, not the ad group: give campaign_id without ad_group_id.")
            raise ValueError(f"{_word(kind)} is set on the campaign here: only a Demand Gen campaign with per-ad-group targeting "
                             "takes locations and languages on an ad group. Give campaign_id without ad_group_id.")
        resource = "ad_group_criterion" if ad_group else "campaign_criterion"
        if action == "ADD":
            parent = ("ad_group", ad_group) if ad_group else ("campaign", campaign)
            changes.append(_noted(client, cid, campaign, kind, _add(client, cid, item, kind, parent, index, pending), seen))
            continue
        criterion_id = _area.digits(item.get("criterion_id"), "criterion_id")
        key = (f"customers/{cid}/adGroupCriteria/{ad_group_id}~{criterion_id}" if ad_group
               else f"customers/{cid}/campaignCriteria/{campaign_id}~{criterion_id}")
        named = {"entity": _word(kind), "name": f"{_word(kind)} {criterion_id}", "name_field": "display_name"}
        if action == "REMOVE":
            change = _area.removal(client, cid, key, _word(kind).lower())
            change.name, change.name_field = named["name"], named["name_field"]
            changes.append(change)
        elif action in ("PAUSE", "ENABLE"):
            changes.append(ItemChange(resource=resource, key=key, operation="UPDATE",
                                      fields={"status": "PAUSED" if action == "PAUSE" else "ENABLED"}, **named))
        elif action == "SET_BID":
            if not ad_group:
                raise ValueError("A bid is set on an ad group's criterion: give ad_group_id and criterion_id.")
            strategy = _area.bidding_of(client, cid, campaign=campaign, seen=seen)[0]
            path = BID_FIELDS.get(strategy, "cpc_bid_micros")
            change = ItemChange(resource=resource, key=key, operation="UPDATE", fields={path: _area.micros(item.get("bid"), "bid")},
                                labels={path: "bid"}, **named)
            note = _area.bid_note(strategy)
            changes.append(change)
            if note:
                change.warnings.append(note)
        else:
            changes.append(_noted(client, cid, campaign, kind,
                                  ItemChange(resource=resource, key=key, operation="UPDATE",
                                             fields={"bid_modifier": _adjustment(item.get("bid_adjustment"))}, labels=LABELS, **named), seen))
    _area.name_all(client, cid, pending)
    return _area.respond(client, arguments, cid, changes)
