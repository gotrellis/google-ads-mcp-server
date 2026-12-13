"""One definition per setting: how a launch answer becomes Google's fields, shared by the launch tree
(``launch/tree.py``) and the ``manage_*`` change tools, so a setting means the same words and units wherever it is
set. Keys are the launch questions' keys (``launch/steps/*.yaml``).

``SETTINGS`` holds the settings that are fields of one item (a campaign's bidding, URL options, a budget's channel
prioritization); the criteria and asset builders below make the fields of one criterion or asset each.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

LINK_TEXT_CHARS, SITELINK_DESCRIPTION_CHARS, CALLOUT_CHARS, SNIPPET_VALUE_CHARS = 25, 35, 25, 25
SNIPPET_VALUES = (3, 10)
MATCH_TYPES = ("EXACT", "PHRASE", "BROAD")
KEYWORD_CHARS, KEYWORD_WORDS = 80, 10
NETWORK_CHANNELS = ("OWNED_AND_OPERATED", "SEARCH_PARTNER", "GOOGLE_DISPLAY")
DEMOGRAPHICS = {"AGE_RANGE": "age_range", "GENDER": "gender", "INCOME_RANGE": "income_range", "PARENTAL_STATUS": "parental_status"}
#: Under this, a Target ROAS is taken for a ratio sent by mistake (4.0 for 400%) and refused (D77).
MIN_TARGET_ROAS_PERCENT = 10

Built = tuple[dict[str, Any], list[str]]


@dataclass(frozen=True)
class Setting:
    """``build(answers, cid)`` -> (fields relative to ``resource``, the paths Google never returns). ``resource`` is
    where the launch first asks it; the fields are relative, so URL options build the same on an ad group."""

    key: str
    resource: str
    paths: tuple[str, ...]
    build: Callable[[dict[str, Any], str], Built]


def micros(amount: Any, what: str = "amount") -> int:
    """An amount in the account's currency (e.g. 25.50) as micros; must be more than 0."""
    try:
        value = float(amount)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number in the account's currency.") from None
    if value <= 0:
        raise ValueError(f"{what} must be more than 0.")
    return round(value * 1_000_000)


def digits(value: Any, what: str) -> str:
    text = str(value or "").replace("-", "").strip()
    if not text.isdigit():
        raise ValueError(f"{what} must be digits.")
    return text


def text(value: Any, what: str, limit: int) -> str:
    out = str(value or "").strip()
    if not out:
        raise ValueError(f"{what} is empty.")
    if len(out) > limit:
        raise ValueError(f"{what} is {len(out)} characters; the most is {limit}.")
    return out


def urls(value: Any, what: str) -> list[str]:
    out = [str(u).strip() for u in (value or []) if str(u).strip()]
    if not out or not all(u.startswith(("http://", "https://")) for u in out):
        raise ValueError(f"{what} needs a final URL starting with http:// or https://.")
    return out


def target_roas(value: Any) -> float:
    """A Target ROAS in percent (350 = 350%, as Google's interface shows it) as Google's ratio (3.5)."""
    try:
        percent = float(value)
    except (TypeError, ValueError):
        percent = 0.0
    if percent < MIN_TARGET_ROAS_PERCENT:
        raise ValueError("Target ROAS is a percent: 400 means 400%.")
    return percent / 100


def bidding(a: dict[str, Any], allowed: Iterable[str] | None = None) -> Built:
    """The campaign's own bid strategy and its target (``bidding_strategy`` and the answers it takes)."""
    strategy = a["bidding_strategy"]
    if allowed is not None and strategy not in allowed:
        raise ValueError(f"Bid strategy {strategy!r} is not offered for this campaign type; choose one of "
                         f"{', '.join(sorted(allowed))}.")
    if strategy == "MAXIMIZE_CONVERSIONS":
        if a.get("target_cpa") is not None:
            return {"maximize_conversions.target_cpa_micros": micros(a["target_cpa"], "target CPA")}, []
        return {"maximize_conversions": {}}, ["maximize_conversions"]
    if strategy == "MAXIMIZE_CONVERSION_VALUE":
        if a.get("target_roas") is not None:
            return {"maximize_conversion_value.target_roas": target_roas(a["target_roas"])}, []
        return {"maximize_conversion_value": {}}, ["maximize_conversion_value"]
    if strategy == "TARGET_ROAS":  # the campaign's own Target ROAS (Shopping, Demand Gen), not a portfolio strategy
        return {"target_roas.target_roas": target_roas(a["target_roas"])}, []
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


def _tracking_template(a: dict[str, Any], cid: str = "") -> Built:
    return ({"tracking_url_template": str(a["tracking_template"])}, []) if a.get("tracking_template") else ({}, [])


def _final_url_suffix(a: dict[str, Any], cid: str = "") -> Built:
    return ({"final_url_suffix": str(a["final_url_suffix"])}, []) if a.get("final_url_suffix") else ({}, [])


def _custom_parameters(a: dict[str, Any], cid: str = "") -> Built:
    params = a.get("custom_parameters")
    if not params:
        return {}, []
    if len(params) > 8:
        raise ValueError("At most 8 custom parameters.")
    return {"url_custom_parameters": [{"key": str(p["key"]), "value": str(p["value"])} for p in params]}, ["url_custom_parameters"]


URL_OPTIONS = ("tracking_template", "final_url_suffix", "custom_parameters")


def url_options(a: dict[str, Any]) -> Built:
    """Tracking template, final URL suffix and custom parameters, on any item that has them."""
    return fields(URL_OPTIONS, a, "")


def network_settings(prioritization: dict[str, Any], channel_type: str) -> dict[str, Any]:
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


def channel_prioritization(prioritization: dict[str, Any] | None, channel_type: str) -> Built:
    """The budget's channel prioritization; an empty answer (no tier 2 channel, no cap) sends nothing."""
    prioritization = prioritization or {}
    if not (prioritization.get("tier2") or prioritization.get("caps")):
        return {}, []
    return network_settings(prioritization, channel_type), ["budget_network_settings.settings"]


# Criteria: the fields of one criterion, on a campaign or an ad group (the caller adds the parent and ``negative``).

def location(geo: Any) -> dict[str, Any]:
    return {"location.geo_target_constant": f"geoTargetConstants/{digits(geo, 'A location')}"}


def language(lang: Any) -> dict[str, Any]:
    return {"language.language_constant": f"languageConstants/{digits(lang, 'A language')}"}


def radius(target: dict[str, Any]) -> dict[str, Any]:
    fields = {"proximity.radius": float(target["radius"]), "proximity.radius_units": target.get("units", "KILOMETERS")}
    if "address" in target:
        fields.update({f"proximity.address.{k}": v for k, v in target["address"].items()})
    else:
        fields.update({"proximity.geo_point.latitude_in_micro_degrees": round(float(target["latitude"]) * 1e6),
                       "proximity.geo_point.longitude_in_micro_degrees": round(float(target["longitude"]) * 1e6)})
    return fields


def audience(cid: str, answer: dict[str, Any]) -> dict[str, Any]:
    if answer.get("user_list"):
        fields = {"user_list.user_list": f"customers/{cid}/userLists/{answer['user_list']}"}
    else:
        fields = {"user_interest.user_interest_category": f"customers/{cid}/userInterests/{answer['user_interest']}"}
    if answer.get("bid_modifier") is not None:
        fields["bid_modifier"] = float(answer["bid_modifier"])
    return fields


def brand_list(cid: str, list_id: Any) -> dict[str, Any]:
    return {"brand_list.shared_set": f"customers/{cid}/sharedSets/{list_id}"}


def ip_block(ip: Any) -> dict[str, Any]:
    return {"ip_block.ip_address": str(ip)}


def webpage(url: Any) -> dict[str, Any]:
    """A page by its address (``webpage.conditions`` is never read back: write-only)."""
    return {"webpage.criterion_name": str(url)[:100],
            "webpage.conditions": [{"operand": "URL", "operator": "CONTAINS", "argument": str(url)}]}


def ad_schedule(slot: dict[str, Any], bid_adjustments: bool = True) -> dict[str, Any]:
    fields = {"ad_schedule.day_of_week": slot["day"], "ad_schedule.start_hour": int(slot["start_hour"]),
              "ad_schedule.start_minute": slot.get("start_minute", "ZERO"), "ad_schedule.end_hour": int(slot["end_hour"]),
              "ad_schedule.end_minute": slot.get("end_minute", "ZERO")}
    if slot.get("bid_modifier") is not None:
        if not bid_adjustments:
            raise ValueError("This campaign type takes no ad schedule bid adjustments; give the days and hours only.")
        fields["bid_modifier"] = float(slot["bid_modifier"])
    return fields


def device(answer: dict[str, Any], bid_adjustments: bool = True) -> dict[str, Any]:
    """``bid_adjustments`` False (Performance Max): a device can only be opted out."""
    modifier = answer.get("bid_modifier")
    if not bid_adjustments:
        if modifier not in (None, 0):
            raise ValueError(f"This campaign type takes no device bid adjustments, only opting a device out; "
                             f"leave the adjustment out (or 0) to stop showing on {answer['device']}.")
        modifier = 0.0
    elif modifier is None:
        raise ValueError(f"Device {answer['device']} needs a bid adjustment (0 turns it off).")
    return {"device.type_": answer["device"], "bid_modifier": float(modifier)}


def keyword(kw: dict[str, Any], where: str) -> dict[str, Any]:
    """A keyword's text and match type (a keyword in an ad group, a negative on a campaign or ad group)."""
    kw_text = str(kw.get("text") or "").strip()
    if not kw_text:
        raise ValueError(f"{where}: a keyword is empty.")
    if len(kw_text) > KEYWORD_CHARS:
        raise ValueError(f"{where}: keyword '{kw_text[:40]}' is {len(kw_text)} characters; the most is {KEYWORD_CHARS}.")
    if len(kw_text.split()) > KEYWORD_WORDS:
        raise ValueError(f"{where}: keyword '{kw_text[:40]}' has {len(kw_text.split())} words; the most is {KEYWORD_WORDS} words.")
    match = str(kw.get("match_type") or "").upper()
    if match not in MATCH_TYPES:
        raise ValueError(f"{where}: keyword '{kw_text}' needs a match type: EXACT, PHRASE or BROAD.")
    return {"keyword.text": kw_text, "keyword.match_type": match}


def demographic(demo: Any, where: str) -> tuple[str, str]:
    """An excluded demographic's criterion field and value, refused in words when it isn't {type, value}."""
    if not isinstance(demo, dict) or demo.get("type") not in DEMOGRAPHICS or not demo.get("value"):
        raise ValueError(f"{where}: each demographic to exclude is {{type, value}}, type one of "
                         f"{', '.join(DEMOGRAPHICS)}.")
    return f"{DEMOGRAPHICS[demo['type']]}.type_", str(demo["value"])


# Assets: the fields of one asset.

def sitelink(answer: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """A sitelink's fields and its link text."""
    link = text(answer.get("link_text"), "A sitelink's link text", LINK_TEXT_CHARS)
    fields = {"sitelink_asset.link_text": link, "final_urls": urls(answer.get("final_urls"), f"sitelink '{link}'")}
    d1, d2 = answer.get("description1"), answer.get("description2")
    if bool(d1) != bool(d2):
        raise ValueError(f"sitelink '{link}' needs both descriptions or neither.")
    if d1:
        fields["sitelink_asset.description1"] = text(d1, f"sitelink '{link}' description 1", SITELINK_DESCRIPTION_CHARS)
        fields["sitelink_asset.description2"] = text(d2, f"sitelink '{link}' description 2", SITELINK_DESCRIPTION_CHARS)
    return fields, link


def callout(answer: Any) -> tuple[dict[str, Any], str]:
    callout_text = text(answer, "A callout", CALLOUT_CHARS)
    return {"callout_asset.callout_text": callout_text}, callout_text


def snippet(answer: dict[str, Any]) -> dict[str, Any]:
    values = [text(v, f"snippet '{answer.get('header')}' value", SNIPPET_VALUE_CHARS) for v in answer.get("values") or []]
    if not SNIPPET_VALUES[0] <= len(values) <= SNIPPET_VALUES[1]:
        raise ValueError(f"snippet '{answer.get('header')}' needs 3 to 10 values.")
    return {"structured_snippet_asset.header": str(answer["header"]), "structured_snippet_asset.values": values}


def _bidding_setting(a: dict[str, Any], cid: str) -> Built:
    if not a.get("bidding_strategy"):
        raise ValueError("Give bidding_strategy with its target: a target means something different under each strategy.")
    return bidding(a)


def _channel_prioritization(a: dict[str, Any], cid: str) -> Built:
    """The campaign's channel type rides in the answers as ``advertising_channel_type``."""
    return channel_prioritization(a.get("channel_prioritization"), a["advertising_channel_type"])


def _target_roas_override(a: dict[str, Any], cid: str) -> Built:
    return ({"target_roas": target_roas(a["target_roas_override"])}, []) if a.get("target_roas_override") is not None else ({}, [])


SETTINGS: dict[str, Setting] = {s.key: s for s in (
    Setting("bidding_strategy", "Campaign", (
        "manual_cpc", "maximize_conversions", "maximize_conversion_value", "target_spend", "target_impression_share",
        "target_roas", "target_cpa", "target_cpc"), _bidding_setting),
    Setting("target_cpa", "Campaign", ("maximize_conversions.target_cpa_micros", "target_cpa.target_cpa_micros"),
            _bidding_setting),
    Setting("target_roas", "Campaign", ("maximize_conversion_value.target_roas", "target_roas.target_roas"), _bidding_setting),
    Setting("target_cpc", "Campaign", ("target_cpc.target_cpc_micros",), _bidding_setting),
    Setting("max_cpc_limit", "Campaign", ("target_spend.cpc_bid_ceiling_micros",), _bidding_setting),
    Setting("impression_share_location", "Campaign", ("target_impression_share.location",), _bidding_setting),
    Setting("impression_share_percent", "Campaign", ("target_impression_share.location_fraction_micros",), _bidding_setting),
    Setting("impression_share_max_cpc", "Campaign", ("target_impression_share.cpc_bid_ceiling_micros",), _bidding_setting),
    Setting("tracking_template", "Campaign", ("tracking_url_template",), _tracking_template),
    Setting("final_url_suffix", "Campaign", ("final_url_suffix",), _final_url_suffix),
    Setting("custom_parameters", "Campaign", ("url_custom_parameters",), _custom_parameters),
    Setting("channel_prioritization", "CampaignBudget", ("budget_network_settings.settings",), _channel_prioritization),
    Setting("target_roas_override", "AdGroup", ("target_roas",), _target_roas_override),
)}


def fields(keys: Iterable[str], answers: dict[str, Any], cid: str) -> Built:
    """The merged builds of every key in ``keys`` that ``answers`` holds."""
    out: dict[str, Any] = {}
    write_only: list[str] = []
    for key in keys:
        if key in answers:
            built, hidden = SETTINGS[key].build(answers, cid)
            out.update(built)
            write_only += [p for p in hidden if p not in write_only]
    return out, write_only
