"""A Search launch as the operations of one all-or-nothing request, in Google's order.

The tree is the steps file's answers: ``{"campaign": {...}, "ad_groups": [{..., "keywords", "negative_keywords",
"ads"}]}``, or ``{"campaign_id": "<digits>", "ad_groups": [...]}`` to add ad groups to a campaign that exists. Temporary
ids are given in tree order from -1, so the same tree always gives the same request (and the same checksum).

Rules that always hold (Qore's Google Ads design, D25/D40, D49): a new campaign, its new ad groups and ads are PAUSED,
as TikTok launches are, so nothing serves until a person turns each on; keywords are ENABLED (they serve only with
their ad group); every setting the walkthrough covers is sent explicitly
(no API default is relied on) and a new budget is never shared.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from ..tools import _area
from ..tools._area import micros
from ..tools._engine import ItemChange
from . import steps

MAX_OPERATIONS = 10_000
MATCH_TYPES = ("EXACT", "PHRASE", "BROAD")
HEADLINES, HEADLINE_CHARS = (3, 15), 30
DESCRIPTIONS, DESCRIPTION_CHARS = (2, 4), 90
PATH_CHARS, KEYWORD_CHARS, KEYWORD_WORDS, ADS_PER_GROUP = 15, 80, 10, 3
LINK_TEXT_CHARS, SITELINK_DESCRIPTION_CHARS, CALLOUT_CHARS, SNIPPET_VALUE_CHARS = 25, 35, 25, 25
SNIPPET_VALUES = (3, 10)
DEMOGRAPHICS = {"AGE_RANGE": "age_range", "GENDER": "gender", "INCOME_RANGE": "income_range", "PARENTAL_STATUS": "parental_status"}


def demographic(demo: Any, where: str) -> tuple[str, str]:
    """An excluded demographic's criterion field and value, refused in words when it isn't {type, value}."""
    if not isinstance(demo, dict) or demo.get("type") not in DEMOGRAPHICS or not demo.get("value"):
        raise ValueError(f"{where}: each demographic to exclude is {{type, value}}, type one of "
                         f"{', '.join(DEMOGRAPHICS)}.")
    return f"{DEMOGRAPHICS[demo['type']]}.type_", str(demo["value"])


class LaunchRefusal(ValueError):
    """Parts of a launch tree that break a rule: (ref, reason) for each, ``ref`` being the part's place in the tree
    (``campaign``, ``asset_groups[1]``, ``ad_groups[0].ads[2]``, ``ad_groups[0].product_groups``)."""

    def __init__(self, refusals: list[tuple[str, str]]) -> None:
        self.refusals = refusals
        super().__init__("; ".join(reason for _, reason in refusals))


class Refusals:
    """Collects the refusals of a launch's parts, so one bad part does not hide the next one's."""

    def __init__(self) -> None:
        self.found: list[tuple[str, str]] = []

    @contextmanager
    def part(self, ref: str) -> Iterator[None]:
        """Builds one part; its refusal is kept under ``ref`` (those of its own parts under theirs) and building goes on
        after the block."""
        try:
            yield
        except LaunchRefusal as exc:
            self.found += exc.refusals
        except ValueError as exc:
            self.found.append((ref, str(exc)))

    def check(self) -> None:
        if self.found:
            raise LaunchRefusal(self.found)


def require_object(group: Any, word: str, index: int) -> None:
    """Refuses a child of the tree (an ad group, an asset group) that is not an object of answers, in words."""
    if not isinstance(group, dict):
        raise ValueError(f"{word} {index + 1} must be an object holding its answers.")


class _Ids:
    """Temporary ids in tree order: -1, -2, ..."""

    def __init__(self) -> None:
        self.n = 0

    def next(self) -> int:
        self.n += 1
        return -self.n


def _rn(cid: str, segment: str, ident: int | str) -> str:
    return f"customers/{cid}/{segment}/{ident}"


def _date(value: Any, end: bool) -> str:
    text = str(value).strip()
    return f"{text} {'23:59:59' if end else '00:00:00'}"


def _text(value: Any, what: str, limit: int) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{what} is empty.")
    if len(text) > limit:
        raise ValueError(f"{what} is {len(text)} characters; the most is {limit}.")
    return text


def _urls(value: Any, what: str) -> list[str]:
    urls = [str(u).strip() for u in (value or []) if str(u).strip()]
    if not urls or not all(u.startswith(("http://", "https://")) for u in urls):
        raise ValueError(f"{what} needs a final URL starting with http:// or https://.")
    return urls


def _url_options(answers: dict[str, Any], fields: dict[str, Any], write_only: list[str]) -> None:
    if answers.get("tracking_template"):
        fields["tracking_url_template"] = str(answers["tracking_template"])
    if answers.get("final_url_suffix"):
        fields["final_url_suffix"] = str(answers["final_url_suffix"])
    params = answers.get("custom_parameters")
    if params:
        if len(params) > 8:
            raise ValueError("At most 8 custom parameters.")
        fields["url_custom_parameters"] = [{"key": str(p["key"]), "value": str(p["value"])} for p in params]
        write_only.append("url_custom_parameters")


def _bidding(a: dict[str, Any], allowed: frozenset[str]) -> tuple[dict[str, Any], list[str]]:
    strategy = a["bidding_strategy"]
    if strategy not in allowed:
        raise ValueError(f"Bid strategy {strategy!r} is not offered for this campaign type; choose one of "
                         f"{', '.join(sorted(allowed))}.")
    if strategy == "MAXIMIZE_CONVERSIONS":
        if a.get("target_cpa") is not None:
            return {"maximize_conversions.target_cpa_micros": micros(a["target_cpa"], "target CPA")}, []
        return {"maximize_conversions": {}}, ["maximize_conversions"]
    if strategy == "MAXIMIZE_CONVERSION_VALUE":
        if a.get("target_roas") is not None:
            return {"maximize_conversion_value.target_roas": float(a["target_roas"]) / 100}, []
        return {"maximize_conversion_value": {}}, ["maximize_conversion_value"]
    if strategy == "TARGET_ROAS":  # the campaign's own Target ROAS (Shopping, Demand Gen), not a portfolio strategy
        return {"target_roas.target_roas": float(a["target_roas"]) / 100}, []
    if strategy == "TARGET_CPA":  # Demand Gen's own Target CPA scheme, never maximize_conversions.target_cpa_micros
        return {"target_cpa.target_cpa_micros": micros(a["target_cpa"], "target CPA")}, []
    if strategy == "TARGET_CPC":  # Demand Gen only
        return {"target_cpc.target_cpc_micros": micros(a["target_cpc"], "target CPC")}, []
    if strategy == "TARGET_SPEND":
        if a.get("max_cpc_limit") is not None:
            return {"target_spend.cpc_bid_ceiling_micros": micros(a["max_cpc_limit"], "maximum CPC bid limit")}, []
        return {"target_spend": {}}, ["target_spend"]
    if strategy == "TARGET_IMPRESSION_SHARE":
        return {
            "target_impression_share.location": a["impression_share_location"],
            "target_impression_share.location_fraction_micros": round(float(a["impression_share_percent"]) * 10_000),
            "target_impression_share.cpc_bid_ceiling_micros": micros(a["impression_share_max_cpc"], "maximum CPC"),
        }, []
    if strategy == "MANUAL_CPC":
        return {"manual_cpc": {}}, ["manual_cpc"]
    raise ValueError(f"Bid strategy {strategy!r} is not offered.")


#: A lifecycle answer -> the account goal it needs (Performance Max and Shopping ask both).
LIFECYCLE = {"customer_acquisition": "new-customer", "retention": "retention"}


def refuse_lifecycle(a: dict[str, Any]) -> None:
    """CampaignGoalConfig has no operation in GoogleAdsService.Mutate, so customer acquisition or retention can't ride
    the atomic launch (F9): any answer but Google's default is refused in words."""
    for key, goal in LIFECYCLE.items():
        if a.get(key, "TARGET_ALL") != "TARGET_ALL":
            raise ValueError("Google only sets this on a campaign that already exists: launch with Google's default (bid "
                             "equally for new and existing customers), then change it on the campaign with "
                             f"manage_customer_goals. The account needs its {goal} goal for that.")


def _require(kind: str, answers: dict[str, Any], what: str) -> dict[str, Any]:
    """The answers with Google's defaults, keeping only this kind's questions: an answer another campaign type asks
    (a Search sitelink in a Performance Max tree) is never read."""
    missing = steps.missing_required(kind, answers)
    if missing:
        raise ValueError(f"{what} still needs: " + ", ".join(f"{q.key} ({q.text})" for q in missing))
    known = {q.key for q in steps.load(kind)}
    return {k: v for k, v in steps.with_defaults(kind, answers).items() if k in known}


def _criterion(cid: str, ids: _Ids, parent_key: str, parent: str, fields: dict[str, Any], name: str,
               resource: str) -> ItemChange:
    segment = "campaignCriteria" if resource == "campaign_criterion" else "adGroupCriteria"
    return ItemChange(resource=resource, key=_rn(cid, segment, f"{parent_key}~{ids.next()}"), operation="CREATE",
                      fields={parent: parent_key, **fields}, name=name)


NETWORK_CHANNELS = ("OWNED_AND_OPERATED", "SEARCH_PARTNER", "GOOGLE_DISPLAY")


def _network_settings(prioritization: dict[str, Any], channel_type: str) -> dict[str, Any]:
    """The budget's channel prioritization (API v26.1): channels not named in ``tier2`` are tier 1, and only tier 2
    channels can be capped (as a percent of the budget)."""
    tier2 = [str(c).strip().upper() for c in prioritization.get("tier2") or []]
    caps = {str(c).strip().upper(): v for c, v in (prioritization.get("caps") or {}).items()}
    for channel in [*tier2, *caps]:
        if channel not in NETWORK_CHANNELS:
            raise ValueError(f"Channel prioritization knows the channels {', '.join(NETWORK_CHANNELS)}, not {channel!r}.")
    if (loose := [c for c in caps if c not in tier2]):
        raise ValueError(f"Only secondary (tier 2) channels can be capped; {', '.join(loose)} is not in tier2. "
                         "Put it in tier2 to cap it, or drop its cap.")
    setting: dict[str, Any] = {"advertising_channel_type": channel_type, "channel_priorities": [
        {"priority_tier": "TIER1", "network_channels": [c for c in NETWORK_CHANNELS if c not in tier2]},
        {"priority_tier": "TIER2", "network_channels": tier2}]}
    if caps:
        for channel, percent in caps.items():
            if isinstance(percent, bool) or not isinstance(percent, int | float) or not 0 <= percent <= 100:
                raise ValueError(f"The cap on {channel} must be a percent of the budget from 0 to 100.")
        setting["budget_caps"] = [{"network_channel": c, "cap_percent_millis": round(v * 1000)} for c, v in caps.items()]
    return {"budget_network_settings.settings": [setting]}


SEARCH_BIDDING = frozenset({"MAXIMIZE_CONVERSIONS", "MAXIMIZE_CONVERSION_VALUE", "TARGET_SPEND",
                            "TARGET_IMPRESSION_SHARE", "MANUAL_CPC"})


def campaign_items(cid: str, ids: _Ids, answers: dict[str, Any], *, kind: str, channel_type: str,
                   bidding: frozenset[str], shared_budget_ok: bool) -> tuple[list[ItemChange], str, str]:
    """The budget, campaign, conversion goals, criteria and assets of any campaign type: ``kind`` names its steps file,
    ``bidding`` the strategies it offers. A new budget is never shared; ``shared_budget_ok`` says whether the type may
    use an existing (possibly shared) budget."""
    if answers.get("status") not in (None, "PAUSED"):
        raise ValueError("A new campaign is always created paused; turning it on is its own approval.")
    a = _require(kind, answers, "The campaign")
    name = _text(a["name"], "The campaign name", 255)
    items: list[ItemChange] = []

    if a.get("budget_source", "NEW") == "NEW":  # types without the question always get a new budget
        budget_key = _rn(cid, "campaignBudgets", ids.next())
        amount = micros(a["budget_amount"], "budget")
        budget = {"name": f"{name} budget", "explicitly_shared": False, "delivery_method": a.get("delivery_method", "STANDARD")}
        if a["budget_type"] == "TOTAL":
            budget.update(period="CUSTOM_PERIOD", total_amount_micros=amount)
        else:
            budget.update(period="DAILY", amount_micros=amount)
        prioritization = a.get("channel_prioritization") or {}
        sent = bool(prioritization.get("tier2") or prioritization.get("caps"))  # an empty answer is no answer
        if sent:
            budget.update(_network_settings(a["channel_prioritization"], channel_type))
        # A campaign's own (unshared) budget takes the campaign's name in Google, whatever name is sent: the name is
        # sent but not read back.
        items.append(ItemChange(resource="campaign_budget", key=budget_key, operation="CREATE", fields=budget,
                                name=f"budget for '{name}'", temp_id=True,
                                write_only=["name", *(["budget_network_settings.settings"] if sent else [])]))
    else:
        if (a.get("channel_prioritization") or {}).get("tier2") or (a.get("channel_prioritization") or {}).get("caps"):
            raise ValueError("Channel prioritization can't be set from a launch on an existing budget; "
                             "change it in Google Ads, or create a new budget.")
        if not shared_budget_ok:
            raise ValueError(f"{channel_type.replace('_', ' ').title()} campaigns need their own budget; create a new one.")
        budget_key = _rn(cid, "campaignBudgets", str(a["budget_id"]).strip())

    campaign_id = ids.next()
    campaign_key = _rn(cid, "campaigns", campaign_id)
    bid_fields, write_only = _bidding(a, bidding)
    search = channel_type == "SEARCH"  # network, AI Max and text automation are Search's own settings
    fields: dict[str, Any] = {
        "name": name,
        "status": "PAUSED",
        "advertising_channel_type": channel_type,
        "campaign_budget": budget_key,
        **bid_fields,
        **({"network_settings.target_google_search": True,
            "network_settings.target_search_network": bool(a["search_partners"]),
            "network_settings.target_content_network": bool(a["display_network"])} if search else {}),
        "geo_target_type_setting.positive_geo_target_type": a["location_target_type"],
        "geo_target_type_setting.negative_geo_target_type": a["location_exclude_type"],
        "contains_eu_political_advertising": a["eu_political_ads"],
        **({"ai_max_setting.enable_ai_max": bool(a["ai_max"]),
            "asset_automation_settings": [
                {"asset_automation_type": "TEXT_ASSET_AUTOMATION",
                 "asset_automation_status": a.get("text_customization") or "OPTED_OUT"},
                {"asset_automation_type": "FINAL_URL_EXPANSION_TEXT_ASSET_AUTOMATION",
                 "asset_automation_status": a.get("final_url_expansion") or "OPTED_OUT"},
            ]} if search else {}),
        **({"targeting_setting.target_restrictions": [
            {"targeting_dimension": "AUDIENCE", "bid_only": a["audience_mode"] == "OBSERVATION"}
        ]} if search else {}),
    }
    write_only += ["asset_automation_settings", "targeting_setting.target_restrictions"] if search else []
    if a["budget_type"] == "TOTAL":
        fields["start_date_time"] = _date(a["total_start_date"], end=False)
        fields["end_date_time"] = _date(a["total_end_date"], end=True)
    else:  # TODAY / NONE are Google's own meaning of leaving the dates out
        if a.get("start_date") not in (None, "TODAY"):
            fields["start_date_time"] = _date(a["start_date"], end=False)
        if a.get("end_date") not in (None, "NONE"):
            fields["end_date_time"] = _date(a["end_date"], end=True)
    _url_options(a, fields, write_only)
    if a.get("term_exclusions"):
        fields["text_guidelines.term_exclusions"] = [_text(t, "A term exclusion", 30) for t in a["term_exclusions"]]
    if a.get("messaging_restrictions"):
        fields["text_guidelines.messaging_restrictions"] = [
            {"restriction_text": _text(r, "A messaging restriction", 300), "restriction_type": "RESTRICTION_BASED_EXCLUSION"}
            for r in a["messaging_restrictions"]
        ]
        write_only.append("text_guidelines.messaging_restrictions")
    if a.get("excluded_account_assets"):
        fields["excluded_parent_asset_field_types"] = list(a["excluded_account_assets"])
    items.append(ItemChange(resource="campaign", key=campaign_key, operation="CREATE", fields=fields,
                            name=f"campaign '{name}'", temp_id=True, write_only=write_only))

    goals = a.get("conversion_goals")
    if isinstance(goals, list):
        for goal in goals:
            items.append(ItemChange(
                resource="campaign_conversion_goal", operation="UPDATE", on_new=True,
                key=_rn(cid, "campaignConversionGoals", f"{campaign_id}~{goal['category']}~{goal['origin']}"),
                fields={"biddable": bool(goal["biddable"])},
                name=f"conversion goal {goal['category']} ({goal['origin']}) on '{name}'",
            ))

    items += _campaign_criteria(cid, ids, campaign_key, a, name, bid_adjustments=channel_type in ("SEARCH", "SHOPPING"))
    items += _campaign_assets(cid, ids, campaign_key, a, name)
    for item in items:
        item.ref = "campaign"
    return items, campaign_key, name


def _campaign_criteria(cid: str, ids: _Ids, campaign: str, a: dict[str, Any], name: str, *,
                       bid_adjustments: bool = True) -> list[ItemChange]:
    """``bid_adjustments`` False (Performance Max): no schedule adjustments, and a device can only be opted out."""
    out: list[ItemChange] = []

    def add(fields: dict[str, Any], label: str) -> None:
        out.append(_criterion(cid, ids, campaign, "campaign", fields, f"{label} on '{name}'", "campaign_criterion"))

    for loc in a.get("locations") or []:  # Demand Gen sets them per ad group by default
        if str(loc).upper() != "ALL":
            add({"location.geo_target_constant": f"geoTargetConstants/{loc}", "negative": False}, f"location {loc}")
    for loc in a.get("excluded_locations") or []:
        add({"location.geo_target_constant": f"geoTargetConstants/{loc}", "negative": True}, f"excluded location {loc}")
    for lang in a.get("languages") or []:
        add({"language.language_constant": f"languageConstants/{_area.digits(lang, 'language')}"}, f"language {lang}")
    for radius in a.get("radius_targets") or []:
        proximity = {"proximity.radius": float(radius["radius"]), "proximity.radius_units": radius.get("units", "KILOMETERS")}
        if "address" in radius:
            proximity.update({f"proximity.address.{k}": v for k, v in radius["address"].items()})
        else:
            proximity.update({"proximity.geo_point.latitude_in_micro_degrees": round(float(radius["latitude"]) * 1e6),
                              "proximity.geo_point.longitude_in_micro_degrees": round(float(radius["longitude"]) * 1e6)})
        add(proximity, f"radius {radius['radius']} {radius.get('units', 'KILOMETERS').lower()}")
    for audience in a.get("audiences") or []:
        add(_audience_fields(cid, audience), f"audience {audience.get('user_list') or audience.get('user_interest')}")
    for list_id in a.get("brand_inclusions") or []:
        add({"brand_list.shared_set": _rn(cid, "sharedSets", list_id), "negative": False}, f"brand list {list_id}")
    for list_id in a.get("brand_exclusions") or []:
        add({"brand_list.shared_set": _rn(cid, "sharedSets", list_id), "negative": True}, f"excluded brand list {list_id}")
    for kw in a.get("negative_keywords") or []:
        add({**_keyword_fields(kw, f"negative keyword on '{name}'"), "negative": True}, f"negative keyword '{kw['text']}'")
    for ip in a.get("ip_exclusions") or []:
        add({"ip_block.ip_address": str(ip), "negative": True}, f"excluded IP {ip}")
    for url in a.get("url_exclusions") or []:
        add({"webpage.criterion_name": str(url)[:100],
             "webpage.conditions": [{"operand": "URL", "operator": "CONTAINS", "argument": str(url)}], "negative": True},
            f"URL exclusion {url}")
    for slot in a.get("ad_schedule") if isinstance(a.get("ad_schedule"), list) else []:
        fields = {"ad_schedule.day_of_week": slot["day"], "ad_schedule.start_hour": int(slot["start_hour"]),
                  "ad_schedule.start_minute": slot.get("start_minute", "ZERO"), "ad_schedule.end_hour": int(slot["end_hour"]),
                  "ad_schedule.end_minute": slot.get("end_minute", "ZERO")}
        if slot.get("bid_modifier") is not None:
            if not bid_adjustments:
                raise ValueError("This campaign type takes no ad schedule bid adjustments; give the days and hours only.")
            fields["bid_modifier"] = float(slot["bid_modifier"])
        add(fields, f"ad schedule {slot['day'].title()} {slot['start_hour']}-{slot['end_hour']}")
    for device in a.get("devices") or []:
        modifier = device.get("bid_modifier")
        if not bid_adjustments:  # Performance Max: a device can only be opted out
            if modifier not in (None, 0):
                raise ValueError(f"This campaign type takes no device bid adjustments, only opting a device out; "
                                 f"leave the adjustment out (or 0) to stop showing on {device['device']}.")
            modifier = 0.0
        elif modifier is None:
            raise ValueError(f"Device {device['device']} needs a bid adjustment (0 turns it off).")
        add({"device.type_": device["device"], "bid_modifier": float(modifier)}, f"device {device['device']}")
    for item in out:
        if "webpage.conditions" in item.fields:
            item.write_only.append("webpage.conditions")
    return out


def _audience_fields(cid: str, audience: dict[str, Any]) -> dict[str, Any]:
    if audience.get("user_list"):
        fields = {"user_list.user_list": _rn(cid, "userLists", audience["user_list"])}
    else:
        fields = {"user_interest.user_interest_category": _rn(cid, "userInterests", audience["user_interest"])}
    if audience.get("bid_modifier") is not None:
        fields["bid_modifier"] = float(audience["bid_modifier"])
    return fields


def _campaign_assets(cid: str, ids: _Ids, campaign: str, a: dict[str, Any], name: str) -> list[ItemChange]:
    out: list[ItemChange] = []

    def add(fields: dict[str, Any], field_type: str, label: str) -> None:
        asset_key = _rn(cid, "assets", ids.next())
        out.append(ItemChange(resource="asset", key=asset_key, operation="CREATE", fields=fields, name=label, temp_id=True))
        out.append(ItemChange(resource="campaign_asset", key=_rn(cid, "campaignAssets", f"{campaign}~{asset_key}~{field_type}"),
                              operation="CREATE", fields={"campaign": campaign, "asset": asset_key, "field_type": field_type},
                              name=f"{label} on '{name}'"))

    for s in a.get("sitelinks") or []:
        text = _text(s.get("link_text"), "A sitelink's link text", LINK_TEXT_CHARS)
        fields = {"sitelink_asset.link_text": text, "final_urls": _urls(s.get("final_urls"), f"sitelink '{text}'")}
        d1, d2 = s.get("description1"), s.get("description2")
        if bool(d1) != bool(d2):
            raise ValueError(f"sitelink '{text}' needs both descriptions or neither.")
        if d1:
            fields["sitelink_asset.description1"] = _text(d1, f"sitelink '{text}' description 1", SITELINK_DESCRIPTION_CHARS)
            fields["sitelink_asset.description2"] = _text(d2, f"sitelink '{text}' description 2", SITELINK_DESCRIPTION_CHARS)
        add(fields, "SITELINK", f"sitelink '{text}'")
    for c in a.get("callouts") or []:
        text = _text(c, "A callout", CALLOUT_CHARS)
        add({"callout_asset.callout_text": text}, "CALLOUT", f"callout '{text}'")
    for snippet in a.get("snippets") or []:
        values = [_text(v, f"snippet '{snippet.get('header')}' value", SNIPPET_VALUE_CHARS) for v in snippet.get("values") or []]
        if not SNIPPET_VALUES[0] <= len(values) <= SNIPPET_VALUES[1]:
            raise ValueError(f"snippet '{snippet.get('header')}' needs 3 to 10 values.")
        add({"structured_snippet_asset.header": str(snippet["header"]), "structured_snippet_asset.values": values},
            "STRUCTURED_SNIPPET", f"snippet '{snippet['header']}'")
    return out


def _keyword_fields(kw: dict[str, Any], where: str) -> dict[str, Any]:
    text = str(kw.get("text") or "").strip()
    if not text:
        raise ValueError(f"{where}: a keyword is empty.")
    if len(text) > KEYWORD_CHARS:
        raise ValueError(f"{where}: keyword '{text[:40]}' is {len(text)} characters; the most is {KEYWORD_CHARS}.")
    if len(text.split()) > KEYWORD_WORDS:
        raise ValueError(f"{where}: keyword '{text[:40]}' has {len(text.split())} words; the most is {KEYWORD_WORDS} words.")
    match = str(kw.get("match_type") or "").upper()
    if match not in MATCH_TYPES:
        raise ValueError(f"{where}: keyword '{text}' needs a match type: EXACT, PHRASE or BROAD.")
    return {"keyword.text": text, "keyword.match_type": match}


def _ad_fields(ad: dict[str, Any], where: str) -> dict[str, Any]:
    def assets(values: Any, kind: str, bounds: tuple[int, int], limit: int) -> list[dict[str, Any]]:
        values = list(values or [])
        if not bounds[0] <= len(values) <= bounds[1]:
            raise ValueError(f"{where}: {len(values)} {kind}s; a responsive search ad needs {bounds[0]} to {bounds[1]}.")
        out = []
        for i, value in enumerate(values, 1):
            text, pin = (value.get("text"), value.get("pin")) if isinstance(value, dict) else (value, None)
            entry = {"text": _text(text, f"{where}: {kind} {i}", limit)}
            if pin:
                entry["pinned_field"] = pin
            out.append(entry)
        return out

    fields = {
        "ad.final_urls": _urls(ad.get("final_urls"), where),
        "ad.responsive_search_ad.headlines": assets(ad.get("headlines"), "headline", HEADLINES, HEADLINE_CHARS),
        "ad.responsive_search_ad.descriptions": assets(ad.get("descriptions"), "description", DESCRIPTIONS, DESCRIPTION_CHARS),
    }
    if ad.get("path2") and not ad.get("path1"):
        raise ValueError(f"{where}: path 2 needs path 1.")
    for path in ("path1", "path2"):
        if ad.get(path):
            fields[f"ad.responsive_search_ad.{path}"] = _text(ad[path], f"{where}: {path}", PATH_CHARS)
    return fields


def _ad_group_items(cid: str, ids: _Ids, campaign_key: str, group: dict[str, Any], status: str,
                    index: int = 0) -> list[ItemChange]:
    require_object(group, "Ad group", index)
    a = _require("search_ad_group", group, f"Ad group '{group.get('name', '')}'")
    name = _text(a["name"], "An ad group name", 255)
    where = f"ad group '{name}'"
    key = _rn(cid, "adGroups", ids.next())
    fields: dict[str, Any] = {"name": name, "campaign": campaign_key, "status": status, "type_": "SEARCH_STANDARD",
                              "ad_rotation_mode": a.get("ad_rotation", "OPTIMIZE")}
    write_only: list[str] = []
    if a.get("default_bid") is not None:
        fields["cpc_bid_micros"] = micros(a["default_bid"], f"{where} default bid")
    if a.get("target_cpa_override") is not None:
        fields["target_cpa_micros"] = micros(a["target_cpa_override"], f"{where} target CPA")
    if a.get("target_roas_override") is not None:
        fields["target_roas"] = float(a["target_roas_override"]) / 100
    if "search_term_matching" in group and group["search_term_matching"] is not None:
        fields["ai_max_ad_group_setting.disable_search_term_matching"] = not bool(group["search_term_matching"])
    if a.get("audience_mode"):
        fields["targeting_setting.target_restrictions"] = [
            {"targeting_dimension": "AUDIENCE", "bid_only": a["audience_mode"] == "OBSERVATION"}]
        write_only.append("targeting_setting.target_restrictions")
    if a.get("excluded_account_assets"):
        fields["excluded_parent_asset_field_types"] = list(a["excluded_account_assets"])
    _url_options(a, fields, write_only)
    ref = f"ad_groups[{index}]"
    items = [ItemChange(resource="ad_group", key=key, operation="CREATE", fields=fields, name=where, temp_id=True,
                        write_only=write_only, ref=ref)]

    def criterion(fields: dict[str, Any], label: str, item_ref: str = ref) -> None:
        items.append(_criterion(cid, ids, key, "ad_group", {"status": "ENABLED", **fields}, f"{label} in {where}",
                                "ad_group_criterion"))
        items[-1].ref = item_ref

    for k, kw in enumerate(a["keywords"]):
        kfields = _keyword_fields(kw, where)
        if kw.get("cpc_bid") is not None:
            kfields["cpc_bid_micros"] = micros(kw["cpc_bid"], f"{where} keyword '{kw['text']}' bid")
        if kw.get("final_urls"):
            kfields["final_urls"] = _urls(kw["final_urls"], f"{where} keyword '{kw['text']}'")
        criterion(kfields, f"keyword '{kfields['keyword.text']}' ({kfields['keyword.match_type'].lower()})",
                  f"{ref}.keywords[{k}]")
    for kw in a.get("negative_keywords") or []:
        criterion({**_keyword_fields(kw, where), "negative": True}, f"negative keyword '{kw['text']}'")
    for audience in a.get("audiences") or []:
        criterion(_audience_fields(cid, audience), f"audience {audience.get('user_list') or audience.get('user_interest')}")
    for demo in a.get("demographics") or []:
        field, value = demographic(demo, where)
        criterion({field: value, "negative": True}, f"excluded {value.lower()}")
    for list_id in a.get("brand_inclusions") or []:
        criterion({"brand_list.shared_set": _rn(cid, "sharedSets", list_id)}, f"brand list {list_id}")
    for url in a.get("url_inclusions") or []:
        criterion({"webpage.criterion_name": str(url)[:100],
                   "webpage.conditions": [{"operand": "URL", "operator": "CONTAINS", "argument": str(url)}]},
                  f"URL inclusion {url}")
        items[-1].write_only.append("webpage.conditions")
    for loc in a.get("locations_of_interest") or []:
        criterion({"location.geo_target_constant": f"geoTargetConstants/{loc}"}, f"location of interest {loc}")

    ads = list(a["ads"])
    if len(ads) > ADS_PER_GROUP:
        raise ValueError(f"{where}: {len(ads)} responsive search ads; at most {ADS_PER_GROUP} can be enabled.")
    for i, ad in enumerate(ads, 1):
        items.append(ItemChange(
            resource="ad_group_ad", key=_rn(cid, "adGroupAds", f"{key}~{ids.next()}"), operation="CREATE",
            fields={"ad_group": key, "status": "PAUSED", **_ad_fields(ad, f"{where}, ad {i}")},
            name=f"ad {i} in {where}", ref=f"{ref}.ads[{i - 1}]",
        ))
    return items


def build_search_tree(cid: str, tree: dict[str, Any], *, check_cap: bool = True) -> list[ItemChange]:
    """The operations of a Search launch, in Google's order (budget, campaign, its criteria and assets, then each ad
    group with its criteria and ads)."""
    ids = _Ids()
    groups = tree.get("ad_groups") or []
    if tree.get("campaign_id"):
        campaign_key = _rn(cid, "campaigns", str(tree["campaign_id"]).strip())
        items: list[ItemChange] = []
        group_status = "PAUSED"
    else:
        if not isinstance(tree.get("campaign"), dict):
            raise ValueError("Give the campaign's answers, or campaign_id to add ad groups to a campaign that exists.")
        refused = Refusals()
        with refused.part("campaign"):
            items, campaign_key, _name = campaign_items(
                cid, ids, tree["campaign"], kind="search_campaign", channel_type="SEARCH", bidding=SEARCH_BIDDING,
                shared_budget_ok=True)
        refused.check()
        group_status = "PAUSED"
        if not groups:
            raise ValueError("A new Search campaign needs at least one ad group with keywords and an ad.")
    refused = Refusals()
    for index, group in enumerate(groups):
        with refused.part(f"ad_groups[{index}]"):
            items += _ad_group_items(cid, ids, campaign_key, group, group_status, index)
    refused.check()
    if check_cap and operation_count(items) > MAX_OPERATIONS:
        raise ValueError(f"This launch is {operation_count(items):,} operations; Google takes at most 10,000 in one request.")
    return items


def _performance_max(cid: str, tree: dict[str, Any], *, check_cap: bool = True) -> list[ItemChange]:
    from . import performance_max  # it builds on this module

    return performance_max.build(cid, tree, check_cap)


def _shopping(cid: str, tree: dict[str, Any], *, check_cap: bool = True) -> list[ItemChange]:
    from . import shopping  # it builds on this module

    return shopping.build(cid, tree, check_cap)


def _demand_gen(cid: str, tree: dict[str, Any], *, check_cap: bool = True) -> list[ItemChange]:
    from . import demand_gen  # it builds on this module

    return demand_gen.build(cid, tree, check_cap)


#: The builder of each campaign type: (customer id, tree, check_cap) -> the launch's operations.
BUILDERS: dict[str, Callable[..., list[ItemChange]]] = {"SEARCH": build_search_tree, "PERFORMANCE_MAX": _performance_max,
                                                        "SHOPPING": _shopping, "DEMAND_GEN": _demand_gen}
#: The tree key that holds each type's children (ad groups, or Performance Max's asset groups).
CHILD_KEY = {"SEARCH": "ad_groups", "PERFORMANCE_MAX": "asset_groups", "SHOPPING": "ad_groups", "DEMAND_GEN": "ad_groups"}


def check_children(campaign_type: str, tree: dict[str, Any]) -> None:
    """Refuses a tree that holds another type's children (``ad_groups`` in a Performance Max launch)."""
    if campaign_type not in CHILD_KEY:
        raise ValueError(f"campaign_type must be one of {', '.join(CHILD_KEY)}.")
    wrong = sorted(k for k in CHILD_KEY.values() if k != CHILD_KEY[campaign_type] and k in tree)
    if wrong:
        raise ValueError(f"A {campaign_type} launch holds {CHILD_KEY[campaign_type]!r}, not {wrong[0]!r}.")


def build_tree(campaign_type: str, cid: str, tree: dict[str, Any], *, check_cap: bool = True) -> list[ItemChange]:
    """The operations of a launch of ``campaign_type``, by that type's builder."""
    check_children(campaign_type, tree)
    return BUILDERS[campaign_type](cid, tree, check_cap=check_cap)


def operation_count(items: list[ItemChange]) -> int:
    return len(items)
