"""Tool: manage_targeting — who and when a campaign reaches: locations, ad schedule, devices, audiences, languages,
brand exclusions, and their bid adjustments.

A bid adjustment is a plain multiplier (1.2 = +20%, 0.8 = -20%); Q works out percentages. Device adjustments go on the
device criteria Google already keeps for each campaign (read, never assumed). Location ids come from find_locations.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area, _engine, _planning
from ._engine import ItemChange

KINDS = ("LOCATION", "AD_SCHEDULE", "DEVICE", "AUDIENCE", "LANGUAGE", "BRAND_LIST")
ACTIONS = ("ADD", "REMOVE", "SET_ADJUSTMENT")
DAYS = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")
DEVICES = ("MOBILE", "DESKTOP", "TABLET", "CONNECTED_TV")
LABELS = {"bid_modifier": "bid adjustment", "negative": "excluded"}
#: Fields a targeting line names in its title instead of showing one by one.
_TITLED = ("location.", "ad_schedule.", "user_list.", "custom_audience.", "language.", "brand_list.")

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {name: frozenset({"bid_modifier"}) for name in ("CampaignCriterion", "AdGroupCriterion", "AdGroupBidModifier")}

TOOL = Tool(
    name="manage_targeting",
    description=(
        "Campaign (or ad group) targeting. items: [{campaign_id, ad_group_id?, kind, action, ...}]. kind LOCATION "
        "(location_id from find_locations, exclude?), AD_SCHEDULE (day MONDAY..SUNDAY, start_hour, end_hour 0-24), "
        "DEVICE (device MOBILE/DESKTOP/TABLET/CONNECTED_TV; SET_ADJUSTMENT only, 0 excludes the device), AUDIENCE "
        "(audience_id = a user list id, added in observation; or custom_audience_id = a custom segment id from "
        "manage_custom_segments, e.g. on a Demand Gen ad group), LANGUAGE (language name or code), BRAND_LIST "
        "(brand_list_id: excludes those brands). action ADD, REMOVE (criterion_id) or SET_ADJUSTMENT (criterion_id, or "
        "device). bid_adjustment is a multiplier 0.1-10 (1.2 = +20%)."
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
                        "criterion_id": {"type": "string"},
                        "location_id": {"type": "string"},
                        "exclude": {"type": "boolean"},
                        "day": {"type": "string"},
                        "start_hour": {"type": "integer"},
                        "end_hour": {"type": "integer"},
                        "device": {"type": "string", "enum": list(DEVICES)},
                        "audience_id": {"type": "string"},
                        "custom_audience_id": {"type": "string"},
                        "language": {"type": "string"},
                        "brand_list_id": {"type": "string"},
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


def _criterion_fields(client: Any, cid: str, item: dict[str, Any], kind: str) -> dict[str, Any]:
    if kind == "LOCATION":
        location = _area.digits(item.get("location_id"), "location_id")
        fields: dict[str, Any] = {"location.geo_target_constant": f"geoTargetConstants/{location}"}
        item["_title"] = f"Location {location}" + (" (excluded)" if item.get("exclude") else "")
        if item.get("exclude"):
            fields["negative"] = True
        return fields
    if kind == "AD_SCHEDULE":
        day = str(item.get("day") or "").upper()
        if day not in DAYS:
            raise ValueError("day must be MONDAY to SUNDAY.")
        start, end = int(item.get("start_hour", -1)), int(item.get("end_hour", -1))
        if not 0 <= start < end <= 24:
            raise ValueError("start_hour and end_hour must be 0-24 with end_hour after start_hour.")
        item["_title"] = f"{day.title()} {start:02d}:00-{end:02d}:00"
        return {"ad_schedule.day_of_week": day, "ad_schedule.start_hour": start, "ad_schedule.end_hour": end,
                "ad_schedule.start_minute": "ZERO", "ad_schedule.end_minute": "ZERO"}
    if kind == "AUDIENCE":
        if item.get("audience_id") and item.get("custom_audience_id"):
            raise ValueError("An audience is one segment: give audience_id or custom_audience_id (a user list or a custom "
                             "segment), not both.")
        if item.get("custom_audience_id"):
            segment = _area.digits(item["custom_audience_id"], "custom_audience_id")
            item["_title"] = f"Custom segment {segment}"
            return {"custom_audience.custom_audience": f"customers/{cid}/customAudiences/{segment}"}
        audience = _area.digits(item.get("audience_id"), "audience_id")
        item["_title"] = f"Audience {audience} (observation)"
        return {"user_list.user_list": f"customers/{cid}/userLists/{audience}"}
    if kind == "LANGUAGE":
        language = _planning.language_resource(client, cid, item.get("language"))
        if language is None:
            raise ValueError("Give the language, e.g. English or en.")
        item["_title"] = language[1]
        return {"language.language_constant": language[0]}
    if kind == "BRAND_LIST":
        brand_list = _area.digits(item.get("brand_list_id"), "brand_list_id")
        item["_title"] = f"Brand list {brand_list} (excluded)"
        return {"brand_list.shared_set": f"customers/{cid}/sharedSets/{brand_list}", "negative": True}
    raise ValueError(f"{kind} can't be added; use SET_ADJUSTMENT for devices.")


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


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    changes: list[ItemChange] = []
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
        if ad_group and kind != "AUDIENCE":
            raise ValueError(f"{kind} is set on the campaign, not the ad group: give campaign_id without ad_group_id.")
        resource = "ad_group_criterion" if ad_group else "campaign_criterion"
        if action == "ADD":
            fields = {("ad_group" if ad_group else "campaign"): ad_group or campaign, **_criterion_fields(client, cid, item, kind)}
            if item.get("bid_adjustment") is not None:
                if kind in ("LANGUAGE", "BRAND_LIST") or fields.get("negative"):
                    raise ValueError("An excluded item or a language takes no bid adjustment.")
                fields["bid_modifier"] = _adjustment(item["bid_adjustment"])
            hidden = {path: "" for path in fields if path.startswith(_TITLED) or path == "negative"}
            changes.append(_noted(client, cid, campaign, kind,
                                  ItemChange(resource=resource, key=f"{campaign}/new-{index + 1}", operation="CREATE", fields=fields,
                                             entity=kind.replace("_", " ").title(), name=item.pop("_title"),
                                             labels={**LABELS, **hidden}), seen))
            continue
        criterion_id = _area.digits(item.get("criterion_id"), "criterion_id")
        key = (f"customers/{cid}/adGroupCriteria/{ad_group_id}~{criterion_id}" if ad_group
               else f"customers/{cid}/campaignCriteria/{campaign_id}~{criterion_id}")
        if action == "REMOVE":
            changes.append(ItemChange(resource=resource, key=key, operation="REMOVE", entity=kind.replace("_", " ").title(),
                                      name=f"{kind.replace('_', ' ').title()} {criterion_id}", name_field="display_name", reads=["status"]))
        else:
            changes.append(_noted(client, cid, campaign, kind,
                                  ItemChange(resource=resource, key=key, operation="UPDATE",
                                             fields={"bid_modifier": _adjustment(item.get("bid_adjustment"))},
                                             entity=kind.replace("_", " ").title(), name=f"{kind.replace('_', ' ').title()} {criterion_id}",
                                             name_field="display_name", labels=LABELS), seen))
    return _area.respond(client, arguments, cid, changes)
