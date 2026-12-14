"""One definition per setting: how a launch answer becomes Google's fields, shared by the launch tree
(``launch/tree.py``) and the ``manage_*`` change tools, so a setting means the same words and units wherever it is
set. Keys are the launch questions' keys (``launch/steps/*.yaml``).

``SETTINGS`` holds the settings that are fields of one item (a campaign's bidding, URL options, a budget's channel
prioritization); the criteria and asset builders below make the fields of one criterion or asset each.
"""

from __future__ import annotations

import datetime
import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from google.ads.googleads.v26.enums.types.call_conversion_reporting_state import CallConversionReportingStateEnum
from google.ads.googleads.v26.enums.types.lead_form_call_to_action_type import LeadFormCallToActionTypeEnum
from google.ads.googleads.v26.enums.types.lead_form_desired_intent import LeadFormDesiredIntentEnum
from google.ads.googleads.v26.enums.types.lead_form_field_user_input_type import LeadFormFieldUserInputTypeEnum
from google.ads.googleads.v26.enums.types.lead_form_post_submit_call_to_action_type import (
    LeadFormPostSubmitCallToActionTypeEnum,
)
from google.ads.googleads.v26.enums.types.price_extension_price_qualifier import PriceExtensionPriceQualifierEnum
from google.ads.googleads.v26.enums.types.price_extension_price_unit import PriceExtensionPriceUnitEnum
from google.ads.googleads.v26.enums.types.price_extension_type import PriceExtensionTypeEnum
from google.ads.googleads.v26.enums.types.promotion_extension_occasion import PromotionExtensionOccasionEnum

LINK_TEXT_CHARS, SITELINK_DESCRIPTION_CHARS, CALLOUT_CHARS, SNIPPET_VALUE_CHARS = 25, 35, 25, 25
SNIPPET_VALUES = (3, 10)
PROMOTION_TARGET_CHARS, PROMOTION_CODE_CHARS, PRICE_TEXT_CHARS, BUSINESS_NAME_CHARS, PHONE_CHARS = 20, 15, 25, 25, 25
PRICE_OFFERS, MAX_ASSET_SCHEDULES, MAX_LEAD_FORM_QUESTIONS = (3, 8), 42, 5
LEAD_FORM_CHARS = {"business_name": 25, "call_to_action_description": 30, "headline": 30, "description": 200,
                   "post_submit_headline": 30, "post_submit_description": 200}
LEAD_FORM_REQUIRED = ("business_name", "call_to_action_description", "headline", "description")
MATCH_TYPES = ("EXACT", "PHRASE", "BROAD")
KEYWORD_CHARS, KEYWORD_WORDS = 80, 10
NETWORK_CHANNELS = ("OWNED_AND_OPERATED", "SEARCH_PARTNER", "GOOGLE_DISPLAY")
DEMOGRAPHICS = {"AGE_RANGE": "age_range", "GENDER": "gender", "INCOME_RANGE": "income_range", "PARENTAL_STATUS": "parental_status"}
#: Each demographic value in words (also the values Google takes).
DEMOGRAPHIC_WORDS = {
    "AGE_RANGE_18_24": "Ages 18-24", "AGE_RANGE_25_34": "Ages 25-34", "AGE_RANGE_35_44": "Ages 35-44",
    "AGE_RANGE_45_54": "Ages 45-54", "AGE_RANGE_55_64": "Ages 55-64", "AGE_RANGE_65_UP": "Ages 65 and over",
    "AGE_RANGE_UNDETERMINED": "Age unknown", "MALE": "Men", "FEMALE": "Women", "UNDETERMINED": "Unknown",
    "PARENT": "Parents", "NOT_A_PARENT": "Not parents", "INCOME_RANGE_90_UP": "Household income: top 10%",
    "INCOME_RANGE_80_90": "Household income: 11-20%", "INCOME_RANGE_70_80": "Household income: 21-30%",
    "INCOME_RANGE_60_70": "Household income: 31-40%", "INCOME_RANGE_50_60": "Household income: 41-50%",
    "INCOME_RANGE_0_50": "Household income: lower 50%", "INCOME_RANGE_UNDETERMINED": "Household income unknown",
}
#: The values each demographic takes (UNDETERMINED is gender's and parental status's "unknown").
_DEMOGRAPHIC_VALUES = {
    "AGE_RANGE": [v for v in DEMOGRAPHIC_WORDS if v.startswith("AGE_RANGE_")],
    "GENDER": ["MALE", "FEMALE", "UNDETERMINED"],
    "PARENTAL_STATUS": ["PARENT", "NOT_A_PARENT", "UNDETERMINED"],
    "INCOME_RANGE": [v for v in DEMOGRAPHIC_WORDS if v.startswith("INCOME_RANGE_")],
}
#: An audience answer's segment -> (criterion field, resource-name segment of its id).
SEGMENTS = {"user_list": ("user_list.user_list", "userLists"),
            "user_interest": ("user_interest.user_interest_category", "userInterests"),
            "combined_audience": ("combined_audience.combined_audience", "combinedAudiences"),
            "custom_audience": ("custom_audience.custom_audience", "customAudiences")}
#: A placement answer's key -> (criterion field, what it is called).
PLACEMENTS = {"url": ("placement.url", "website"), "app_id": ("mobile_application.app_id", "app"),
              "youtube_channel_id": ("youtube_channel.channel_id", "YouTube channel"),
              "youtube_video_id": ("youtube_video.video_id", "YouTube video")}
DAYS = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")
#: Minutes past the hour an ad schedule takes -> Google's value.
MINUTES = {0: "ZERO", 15: "FIFTEEN", 30: "THIRTY", 45: "FORTY_FIVE"}
#: Under this, a Target ROAS is taken for a ratio sent by mistake (4.0 for 400%) and refused (D77); over the maximum,
#: Google's ratio (1000.0) is exceeded.
MIN_TARGET_ROAS_PERCENT, MAX_TARGET_ROAS_PERCENT = 10, 100_000
#: The bid strategies a campaign of each channel type can hold (the launch offers the first four). Display and Video
#: can't be launched from Qore but their campaigns can be changed.
# ponytail: Display and Video sets are unproven live (Part L); Google's preview has the last word on them.
BIDDING: dict[str, frozenset[str]] = {
    "SEARCH": frozenset({"MAXIMIZE_CONVERSIONS", "MAXIMIZE_CONVERSION_VALUE", "TARGET_SPEND", "TARGET_IMPRESSION_SHARE",
                         "MANUAL_CPC"}),
    "PERFORMANCE_MAX": frozenset({"MAXIMIZE_CONVERSIONS", "MAXIMIZE_CONVERSION_VALUE"}),
    "SHOPPING": frozenset({"MANUAL_CPC", "TARGET_SPEND", "TARGET_ROAS", "MAXIMIZE_CONVERSION_VALUE"}),
    "DEMAND_GEN": frozenset({"MAXIMIZE_CONVERSIONS", "TARGET_CPA", "MAXIMIZE_CONVERSION_VALUE", "TARGET_ROAS",
                             "TARGET_SPEND", "TARGET_CPC"}),
    "DISPLAY": frozenset({"MANUAL_CPC", "TARGET_SPEND", "MAXIMIZE_CONVERSIONS", "MAXIMIZE_CONVERSION_VALUE", "MANUAL_CPM"}),
    "VIDEO": frozenset({"MANUAL_CPV", "TARGET_CPV", "MANUAL_CPM", "TARGET_CPM", "MAXIMIZE_CONVERSIONS", "TARGET_CPA"}),
}
#: A target strategy -> what Google holds it as where the target sits on the smart strategy instead (a Search
#: campaign's target ROAS is Maximize conversion value with a target; a portfolio's target CPA, Maximize conversions).
STANDS_FOR = {"TARGET_CPA": "MAXIMIZE_CONVERSIONS", "TARGET_ROAS": "MAXIMIZE_CONVERSION_VALUE"}
#: The answers each bid strategy takes beside ``bidding_strategy``. CPM and CPV amounts are set per ad group.
TAKES: dict[str, tuple[str, ...]] = {
    "MANUAL_CPC": ("enhanced_cpc",),
    "MAXIMIZE_CONVERSIONS": ("target_cpa",),
    "TARGET_CPA": ("target_cpa",),
    "MAXIMIZE_CONVERSION_VALUE": ("target_roas", "roas_tolerance"),
    "TARGET_ROAS": ("target_roas",),
    "TARGET_CPC": ("target_cpc",),
    "TARGET_SPEND": ("max_cpc_limit",),
    "TARGET_IMPRESSION_SHARE": ("impression_share_location", "impression_share_percent", "impression_share_max_cpc"),
    "TARGET_CPM": ("target_frequency",),
    "MANUAL_CPM": (), "MANUAL_CPV": (), "TARGET_CPV": (),
}
#: The strategy's own message: what a switch to a strategy with none of its answers given sends (empty).
STRATEGY_FIELD = {s: s.lower() for s in TAKES}
#: answer -> Google's asset automation type (research/02 §2.3); the answer is OPTED_IN or OPTED_OUT.
AUTOMATION = {
    "text_customization": "TEXT_ASSET_AUTOMATION",
    "final_url_expansion": "FINAL_URL_EXPANSION_TEXT_ASSET_AUTOMATION",
    "video_enhancement": "GENERATE_ENHANCED_YOUTUBE_VIDEOS",
    "image_enhancement": "GENERATE_IMAGE_ENHANCEMENT",
    "landing_page_images": "GENERATE_IMAGE_EXTRACTION",
    "sourced_videos": "AUTOMATED_VIDEO_CRAWL",
}
#: answer -> Google's asset automation type on one ad (ad_group_ad_asset_automation_settings; Demand Gen image and
#: video ads, v26); the answer is OPTED_IN or OPTED_OUT, as on a campaign.
AD_AUTOMATION = {
    "vertical_videos": "GENERATE_VERTICAL_YOUTUBE_VIDEOS",
    "shorter_videos": "GENERATE_SHORTER_YOUTUBE_VIDEOS",
    "landing_page_preview": "GENERATE_LANDING_PAGE_PREVIEW",
    "landing_page_text": "GENERATE_LANDING_PAGE_TEXT",
    "text_on_videos": "OVERLAY_TEXT_ON_VIDEOS",
    "image_design_versions": "GENERATE_DESIGN_VERSIONS_FOR_IMAGES",
    "videos_from_assets": "GENERATE_VIDEOS_FROM_OTHER_ASSETS",
    "animated_images": "GENERATE_ANIMATED_IMAGES_FROM_OTHER_ASSETS",
}
_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")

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
        # A resource path ('customers/1/adGroupCriteria/2~3'): name the number to send, never take it silently.
        last = re.findall(r"\d+", text.rsplit("/", 1)[-1].rsplit("~", 1)[-1]) if "/" in text or "~" in text else []
        hint = f": give {last[-1]}, the last number of {value!r}, not the path" if last else ""
        raise ValueError(f"{what} must be digits{hint}.")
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
        raise ValueError("Target ROAS must be a number, in percent: 400 means 400%.") from None
    if isinstance(value, bool) or not math.isfinite(percent):
        raise ValueError("Target ROAS must be a number, in percent: 400 means 400%.")
    if percent < MIN_TARGET_ROAS_PERCENT:
        raise ValueError("Target ROAS is a percent: 400 means 400%.")
    if percent > MAX_TARGET_ROAS_PERCENT:
        raise ValueError(f"Target ROAS is at most {MAX_TARGET_ROAS_PERCENT}%.")
    return percent / 100


def _percent(value: Any, what: str, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = math.nan
    if isinstance(value, bool) or not math.isfinite(number) or not low <= number <= high:
        raise ValueError(f"{what} is a percent from {low:g} to {high:g}.")
    return number


def _optional(a: dict[str, Any], key: str, build: Callable[[Any], Any]) -> Any:
    """An optional target: 0 removes it (``None`` clears the field), anything else is built."""
    return None if a[key] == 0 else build(a[key])


def bidding(a: dict[str, Any], allowed: Iterable[str] | None = None) -> Built:
    """The campaign's own bid strategy and its target (``bidding_strategy`` and the answers it takes, ``TAKES``). An
    optional target (target CPA or ROAS on the Maximize strategies, the max CPC limit) of 0 removes it."""
    from .tools._engine import _enum_words  # the engine imports settings

    strategy = a["bidding_strategy"]
    if allowed is not None and strategy not in allowed:
        raise ValueError(f"{_enum_words(str(strategy))} bidding isn't offered for this campaign type; choose one of "
                         f"{', '.join(f'{_enum_words(s)} ({s})' for s in sorted(allowed))}.")
    if strategy not in TAKES:
        raise ValueError(f"{_enum_words(str(strategy))} bidding isn't offered; choose one of "
                         f"{', '.join(f'{_enum_words(s)} ({s})' for s in sorted(TAKES))}.")
    fields: dict[str, Any] = {}
    if strategy == "MAXIMIZE_CONVERSIONS" and a.get("target_cpa") is not None:
        fields["maximize_conversions.target_cpa_micros"] = _optional(a, "target_cpa", lambda v: micros(v, "target CPA"))
    elif strategy == "MAXIMIZE_CONVERSION_VALUE":
        if a.get("target_roas") is not None:
            fields["maximize_conversion_value.target_roas"] = _optional(a, "target_roas", target_roas)
        if a.get("roas_tolerance") is not None:
            fields["maximize_conversion_value.target_roas_tolerance_percent_millis"] = round(
                _percent(a["roas_tolerance"], "The target ROAS tolerance", 0, 100) * 1000)
    elif strategy == "TARGET_ROAS":  # the campaign's own Target ROAS (Shopping, Demand Gen), not a portfolio strategy
        fields["target_roas.target_roas"] = target_roas(a.get("target_roas"))
    elif strategy == "TARGET_CPA":  # Demand Gen's own Target CPA scheme, never maximize_conversions.target_cpa_micros
        fields["target_cpa.target_cpa_micros"] = micros(a.get("target_cpa"), "target CPA")
    elif strategy == "TARGET_CPC":  # Demand Gen only
        fields["target_cpc.target_cpc_micros"] = micros(a.get("target_cpc"), "target CPC")
    elif strategy == "TARGET_SPEND" and a.get("max_cpc_limit") is not None:
        fields["target_spend.cpc_bid_ceiling_micros"] = _optional(a, "max_cpc_limit", lambda v: micros(v, "maximum CPC bid limit"))
    elif strategy == "TARGET_IMPRESSION_SHARE":
        fields = {
            "target_impression_share.location": a["impression_share_location"],
            "target_impression_share.location_fraction_micros": round(
                _percent(a["impression_share_percent"], "The impression share target", 1, 100) * 10_000),
            "target_impression_share.cpc_bid_ceiling_micros": micros(a["impression_share_max_cpc"], "maximum CPC"),
        }
    elif strategy == "MANUAL_CPC" and a.get("enhanced_cpc") is not None:
        fields["manual_cpc.enhanced_cpc_enabled"] = switch(a["enhanced_cpc"], "enhanced_cpc")
    elif strategy == "TARGET_CPM" and a.get("target_frequency"):
        goal = a["target_frequency"]
        if not isinstance(goal, dict) or not str(goal.get("count", "")).isdigit() or goal.get("time_unit") not in ("WEEK", "MONTH"):
            raise ValueError("target_frequency is {count, time_unit}: how many times to reach one person per WEEK or MONTH.")
        fields = {"target_cpm.target_frequency_goal.target_count": int(goal["count"]),
                  "target_cpm.target_frequency_goal.time_unit": goal["time_unit"]}
    if fields:
        return fields, []
    return {STRATEGY_FIELD[strategy]: {}}, [STRATEGY_FIELD[strategy]]


#: Bid limits only a portfolio strategy holds (v26: "mutable for portfolio bidding strategies only"): the lowest and highest
#: CPC bid Google may set under these strategies. 0 removes one.
LIMIT_KEYS = ("min_cpc_limit", "max_cpc_limit")
LIMIT_STRATEGIES = ("TARGET_CPA", "TARGET_ROAS", "MAXIMIZE_CONVERSIONS", "MAXIMIZE_CONVERSION_VALUE")
PORTFOLIO_TAKES: dict[str, tuple[str, ...]] = {
    "TARGET_CPA": ("target_cpa", *LIMIT_KEYS),
    "TARGET_ROAS": ("target_roas", "roas_tolerance", *LIMIT_KEYS),
    "MAXIMIZE_CONVERSIONS": ("target_cpa", *LIMIT_KEYS),
    "MAXIMIZE_CONVERSION_VALUE": ("target_roas", "roas_tolerance", *LIMIT_KEYS),
    "TARGET_SPEND": ("max_cpc_limit",),
    "TARGET_IMPRESSION_SHARE": TAKES["TARGET_IMPRESSION_SHARE"],
}


def portfolio_bidding(a: dict[str, Any], partial: bool = False) -> Built:
    """A portfolio strategy's scheme and targets: ``bidding`` for the target (the one definition of Target ROAS as a percent,
    money in the account currency) plus what only a portfolio holds: the CPC bid floor and ceiling, and the Target ROAS
    tolerance on Target ROAS. ``partial`` builds only the answers given (a change to a strategy that exists)."""
    strategy = a["bidding_strategy"]
    if strategy not in PORTFOLIO_TAKES:
        raise ValueError(f"A portfolio strategy is one of {', '.join(PORTFOLIO_TAKES)}; {strategy!r} is not.")
    prefix = STRATEGY_FIELD[strategy]
    base: dict[str, Any] = {}
    if not partial or any(a.get(k) is not None for k in TAKES[strategy]):
        built, empty = bidding(a)
        base = {} if empty else built
    if strategy == "TARGET_ROAS" and a.get("roas_tolerance") is not None:
        base[f"{prefix}.target_roas_tolerance_percent_millis"] = round(_percent(a["roas_tolerance"], "The target ROAS tolerance", 0, 100) * 1000)
    if strategy in LIMIT_STRATEGIES:
        for key, field_ in (("min_cpc_limit", "cpc_bid_floor_micros"), ("max_cpc_limit", "cpc_bid_ceiling_micros")):
            if a.get(key) is not None:
                base[f"{prefix}.{field_}"] = _optional(a, key, lambda v, k=key: micros(v, k.replace("_", " ")))
    low, high = base.get(f"{prefix}.cpc_bid_floor_micros"), base.get(f"{prefix}.cpc_bid_ceiling_micros")
    if low and high and low > high:
        raise ValueError("The lowest CPC bid is more than the highest.")
    return (base, []) if base else ({prefix: {}}, [prefix])


def _url_text(key: str, path: str) -> Callable[[dict[str, Any], str], Built]:
    """A URL option's text; an empty one ("") removes it, a skipped one (None) sends nothing."""
    def build(a: dict[str, Any], cid: str = "") -> Built:
        if a.get(key) is None:
            return {}, []
        return {path: str(a[key]) if a[key] != "" else None}, []
    return build


_tracking_template = _url_text("tracking_template", "tracking_url_template")
_final_url_suffix = _url_text("final_url_suffix", "final_url_suffix")


def _custom_parameters(a: dict[str, Any], cid: str = "") -> Built:
    """The whole list; an empty one removes them all."""
    params = a.get("custom_parameters")
    if params is None:
        return {}, []
    if not isinstance(params, list) or not all(isinstance(p, dict) and p.get("key") and p.get("value") is not None for p in params):
        raise ValueError("custom_parameters is a list of {key, value}.")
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
    try:
        distance = float(target["radius"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("A radius needs radius: a number of miles or kilometers.") from None
    units = str(target.get("units") or "KILOMETERS").upper()
    if distance <= 0 or units not in ("MILES", "KILOMETERS"):
        raise ValueError("A radius is more than 0, in MILES or KILOMETERS.")
    fields: dict[str, Any] = {"proximity.radius": distance, "proximity.radius_units": units}
    if isinstance(target.get("address"), dict) and target["address"]:
        from google.ads.googleads.v26.common.types.criteria import AddressInfo

        known = list(AddressInfo.meta.fields)
        if (unknown := sorted(set(target["address"]) - set(known))):
            raise ValueError(f"An address takes {', '.join(known)}; not {', '.join(unknown)}.")
        fields.update({f"proximity.address.{k}": v for k, v in target["address"].items()})
    elif target.get("latitude") is not None and target.get("longitude") is not None:
        fields.update({"proximity.geo_point.latitude_in_micro_degrees": round(float(target["latitude"]) * 1e6),
                       "proximity.geo_point.longitude_in_micro_degrees": round(float(target["longitude"]) * 1e6)})
    else:
        raise ValueError("A radius needs a place: an address or latitude and longitude.")
    return fields


def audience(cid: str, answer: Any, segments: Iterable[str] = ("user_list", "user_interest", "combined_audience"),
             label: str | None = None) -> dict[str, Any]:
    """One audience segment of ``segments`` ({user_list | user_interest | combined_audience: id}, bid_modifier?).
    ``label`` names the id in a refusal as the caller's input calls it (``audience_id``); else the segment's key."""
    segments = tuple(segments)
    given = [k for k in segments if isinstance(answer, dict) and answer.get(k)]
    if len(given) != 1:
        raise ValueError(f"An audience names one segment: {', '.join(segments)} (with its id).")
    field, segment = SEGMENTS[given[0]]
    fields: dict[str, Any] = {field: f"customers/{cid}/{segment}/{digits(answer[given[0]], label or given[0])}"}
    if answer.get("bid_modifier") is not None:
        fields["bid_modifier"] = float(answer["bid_modifier"])
    return fields


def audience_label(answer: dict[str, Any]) -> str:
    """The id of the segment an audience answer names, for a launch line."""
    return next((str(answer[k]) for k in SEGMENTS if answer.get(k)), "")


def lookalike(entry: Any, where: str) -> dict[str, Any]:
    """A new lookalike user list's fields (Demand Gen serves them): {name, seed_user_list_ids, expansion_level,
    country_codes}, at launch or on its own (``manage_audiences``)."""
    if not isinstance(entry, dict):
        raise ValueError(f"{where}: a lookalike is {{name, seed_user_list_ids, expansion_level, country_codes}}.")
    name = str(entry.get("name") or "").strip()
    if not name:
        raise ValueError(f"{where}: a lookalike needs a name.")
    seeds = [digits(s, "A seed user list id") for s in entry.get("seed_user_list_ids") or []]
    if not seeds:
        raise ValueError(f"{where}: a lookalike needs at least one seed user list id.")
    level = str(entry.get("expansion_level") or "").upper()
    if level not in ("NARROW", "BALANCED", "BROAD"):
        raise ValueError(f"{where}: expansion_level is NARROW, BALANCED or BROAD.")
    countries = [str(c).strip().upper() for c in entry.get("country_codes") or []]
    if not countries or not all(len(c) == 2 and c.isalpha() for c in countries):
        raise ValueError(f"{where}: a lookalike needs country_codes, two-letter ISO country codes like US.")
    return {"name": name, "lookalike_user_list.seed_user_list_ids": [int(s) for s in seeds],
            "lookalike_user_list.expansion_level": level, "lookalike_user_list.country_codes": countries}


def life_event(event: Any) -> dict[str, Any]:
    return {"life_event.life_event_id": int(digits(event, "A life event"))}


def topic(topic_id: Any) -> dict[str, Any]:
    return {"topic.topic_constant": f"topicConstants/{digits(topic_id, 'A topic')}"}


def placement(key: str, value: Any) -> dict[str, Any]:
    """A website, app, YouTube channel or video (``key`` one of ``PLACEMENTS``)."""
    out = str(value or "").strip()
    if not out:
        raise ValueError(f"A placement needs its {key}.")
    if key == "app_id" and not re.fullmatch(r"[12]-.+", out):
        raise ValueError("An app id is 1-<App Store id> for iOS or 2-<package name> for Android, e.g. 2-com.example.app.")
    return {PLACEMENTS[key][0]: out}


#: What a content exclusion is called (v26 ContentLabelType), on its change line.
CONTENT_LABELS = {
    "SEXUALLY_SUGGESTIVE": "sexually suggestive content", "BELOW_THE_FOLD": "below-the-fold placements",
    "PARKED_DOMAIN": "parked domains", "JUVENILE": "juvenile, gross and bizarre content",
    "PROFANITY": "profanity and rough language", "TRAGEDY": "tragedy and conflict", "VIDEO": "videos",
    "VIDEO_RATING_DV_G": "videos rated G (general audiences)", "VIDEO_RATING_DV_PG": "videos rated PG (parental guidance)",
    "VIDEO_RATING_DV_T": "videos rated T (teens)", "VIDEO_RATING_DV_MA": "videos rated MA (mature audiences)",
    "VIDEO_NOT_YET_RATED": "videos not yet rated", "EMBEDDED_VIDEO": "embedded videos",
    "LIVE_STREAMING_VIDEO": "live streaming videos", "SOCIAL_ISSUES": "sensitive social issues",
    "BRAND_SUITABILITY_CONTENT_FOR_FAMILIES": "content for families", "BRAND_SUITABILITY_GAMES_FIGHTING": "fighting games",
    "BRAND_SUITABILITY_GAMES_MATURE": "mature games", "BRAND_SUITABILITY_HEALTH_SENSITIVE": "sensitive health content",
    "BRAND_SUITABILITY_HEALTH_SOURCE_UNDETERMINED": "health content from unconfirmed sources",
    "BRAND_SUITABILITY_NEWS_RECENT": "recent news", "BRAND_SUITABILITY_NEWS_SENSITIVE": "sensitive news",
    "BRAND_SUITABILITY_NEWS_SOURCE_NOT_FEATURED": "news from sources not featured by Google",
    "BRAND_SUITABILITY_POLITICS": "politics", "BRAND_SUITABILITY_RELIGION": "religion",
}


def content_label(label: Any) -> dict[str, Any]:
    from google.ads.googleads.v26.enums.types.content_label_type import ContentLabelTypeEnum

    value = str(label or "").upper()
    allowed = [e.name for e in ContentLabelTypeEnum.ContentLabelType if e.value > 1]
    if value not in allowed:
        raise ValueError(f"content_label is one of {', '.join(allowed)}.")
    return {"content_label.type_": value}


def brand_list(cid: str, list_id: Any) -> dict[str, Any]:
    return {"brand_list.shared_set": f"customers/{cid}/sharedSets/{list_id}"}


def ip_block(ip: Any) -> dict[str, Any]:
    out = str(ip or "").strip()
    if not out:
        raise ValueError("An IP exclusion needs its IP address, e.g. 203.0.113.7.")
    return {"ip_block.ip_address": out}


def webpage(url: Any) -> dict[str, Any]:
    """A page by its address (``webpage.conditions`` is never read back: write-only)."""
    out = str(url or "").strip()
    if not out:
        raise ValueError("A page needs its URL.")
    return {"webpage.criterion_name": out[:100],
            "webpage.conditions": [{"operand": "URL", "operator": "CONTAINS", "argument": out}]}


def _minute(value: Any) -> str:
    if value is None:
        return "ZERO"
    if str(value).upper() in MINUTES.values():
        return str(value).upper()
    if isinstance(value, int) and not isinstance(value, bool) and value in MINUTES:
        return MINUTES[value]
    raise ValueError("An ad schedule's minutes are 0, 15, 30 or 45.")


def ad_schedule(slot: dict[str, Any], bid_adjustments: bool = True) -> dict[str, Any]:
    day = str(slot.get("day") or "").upper()
    if day not in DAYS:
        raise ValueError("An ad schedule's day is MONDAY to SUNDAY.")
    try:
        if any(isinstance(slot[k], float) and not slot[k].is_integer() for k in ("start_hour", "end_hour")):
            raise ValueError  # int(9.5) would be 9: a half hour is start_minute 30
        start, end = int(slot["start_hour"]), int(slot["end_hour"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("An ad schedule needs start_hour and end_hour: whole hours 0-24, e.g. 9 and 17.") from None
    start_minute, end_minute = _minute(slot.get("start_minute")), _minute(slot.get("end_minute"))
    order = list(MINUTES.values())
    if not (0 <= start and end <= 24 and (start, order.index(start_minute)) < (end, order.index(end_minute))
            and (end < 24 or end_minute == "ZERO")):
        raise ValueError("start_hour and end_hour must be 0-24 with the end after the start.")
    fields = {"ad_schedule.day_of_week": day, "ad_schedule.start_hour": start, "ad_schedule.start_minute": start_minute,
              "ad_schedule.end_hour": end, "ad_schedule.end_minute": end_minute}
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
    """A demographic's criterion field and value, refused in words when it isn't {type, value} with a value Google takes."""
    if not isinstance(demo, dict) or demo.get("type") not in DEMOGRAPHICS or not demo.get("value"):
        raise ValueError(f"{where}: each demographic to exclude is {{type, value}}, type one of {', '.join(DEMOGRAPHICS)}.")
    value, allowed = str(demo["value"]).upper(), _DEMOGRAPHIC_VALUES[demo["type"]]
    if value not in allowed:
        raise ValueError(f"{where}: {demo['type'].lower().replace('_', ' ')} is one of {', '.join(allowed)}.")
    return f"{DEMOGRAPHICS[demo['type']]}.type_", value


# Assets: the fields of one asset. ``partial`` (a change to an asset that exists) builds only the answers given, and an
# optional one given as "" clears it; a new asset (``partial`` False) needs every required answer.

_Spec = dict[str, tuple[str, Callable[[Any], Any], bool]]


def _asset(answer: dict[str, Any], partial: bool, what: str, spec: _Spec) -> dict[str, Any]:
    """``spec``: answer key -> (field path, build, required)."""
    out: dict[str, Any] = {}
    for key, (path, build, required) in spec.items():
        value = answer.get(key)
        if value is None or (value == "" and not partial):
            if required and not partial:
                raise ValueError(f"{what} needs {key}.")
            continue
        out[path] = None if value == "" and not required else build(value)
    return out


def _enum(options: Iterable[str], what: str) -> Callable[[Any], str]:
    options = tuple(options)

    def build(value: Any) -> str:
        out = str(value or "").strip().upper()
        if out not in options:
            raise ValueError(f"{what} is one of {', '.join(options)}.")
        return out
    return build


def _names(enum_type: Any) -> tuple[str, ...]:
    return tuple(e.name for e in enum_type if e.name not in ("UNSPECIFIED", "UNKNOWN"))


PROMOTION_OCCASIONS = _names(PromotionExtensionOccasionEnum.PromotionExtensionOccasion)
PRICE_TYPES = _names(PriceExtensionTypeEnum.PriceExtensionType)
PRICE_QUALIFIERS = _names(PriceExtensionPriceQualifierEnum.PriceExtensionPriceQualifier)
PRICE_UNITS = _names(PriceExtensionPriceUnitEnum.PriceExtensionPriceUnit)
CALL_CONVERSIONS = _names(CallConversionReportingStateEnum.CallConversionReportingState)
LEAD_FORM_ACTIONS = _names(LeadFormCallToActionTypeEnum.LeadFormCallToActionType)
LEAD_FORM_AFTER = _names(LeadFormPostSubmitCallToActionTypeEnum.LeadFormPostSubmitCallToActionType)
LEAD_FORM_INTENTS = _names(LeadFormDesiredIntentEnum.LeadFormDesiredIntent)
LEAD_FORM_INPUTS = _names(LeadFormFieldUserInputTypeEnum.LeadFormFieldUserInputType)


def _said(value: Any, what: str) -> str:
    """Text whose length Google checks itself."""
    out = str(value or "").strip()
    if not out:
        raise ValueError(f"{what} is empty.")
    return out


def date(value: Any, what: str) -> str:
    """A date as Google takes it on an asset: YYYY-MM-DD."""
    out = str(value or "").strip()
    try:
        datetime.date.fromisoformat(out)
    except ValueError:
        raise ValueError(f"{what} is a date, YYYY-MM-DD.") from None
    if len(out) != 10:
        raise ValueError(f"{what} is a date, YYYY-MM-DD.")
    return out


def asset_schedule(slots: Any) -> list[dict[str, Any]]:
    """The days and hours an asset may show (an ad schedule's slots, without bid adjustments)."""
    if not isinstance(slots, list) or len(slots) > MAX_ASSET_SCHEDULES:
        raise ValueError(f"schedule is a list of up to {MAX_ASSET_SCHEDULES} slots: day, start_hour, end_hour.")
    out = []
    for slot in slots:
        if not isinstance(slot, dict):
            raise ValueError("A schedule slot is {day, start_hour, end_hour, start_minute?, end_minute?}.")
        out.append({k.removeprefix("ad_schedule."): v for k, v in ad_schedule(slot, bid_adjustments=False).items()})
    return out


def _scheduled(prefix: str) -> _Spec:
    """Start date, end date, and days and hours: on sitelinks, callouts and promotions."""
    return {"start_date": (f"{prefix}.start_date", lambda v: date(v, "start_date"), False),
            "end_date": (f"{prefix}.end_date", lambda v: date(v, "end_date"), False),
            "schedule": (f"{prefix}.ad_schedule_targets", asset_schedule, False)}


def _asset_urls(answer: dict[str, Any], partial: bool, what: str) -> dict[str, Any]:
    """An asset's landing page (required), mobile page and URL options."""
    out = _asset(answer, partial, what, {"final_urls": ("final_urls", lambda v: urls(v, what), True),
                                         "final_mobile_urls": ("final_mobile_urls", lambda v: urls(v, what), False)})
    return {**out, **url_options(answer)[0]}


def _money(currency: str, what: str) -> Callable[[Any], dict[str, Any]]:
    def build(value: Any) -> dict[str, Any]:
        if not currency:
            raise ValueError("The account's currency is not known, so an amount can't be set.")
        return {"currency_code": currency, "amount_micros": micros(value, what)}
    return build


def _flat(fields: dict[str, Any]) -> dict[str, Any]:
    """Money as its two leaf fields (``...money_amount_off.amount_micros``), so a change line reads as money."""
    out = {}
    for path, value in fields.items():
        if isinstance(value, dict) and "amount_micros" in value:
            out |= {f"{path}.{k}": v for k, v in value.items()}
        else:
            out[path] = value
    return out


def sitelink(answer: dict[str, Any], partial: bool = False) -> tuple[dict[str, Any], str]:
    """A sitelink's fields and its link text."""
    link = str(answer.get("link_text") or "").strip()
    what = f"sitelink '{link}'" if link else "The sitelink"
    fields = _asset(answer, partial, what, {
        "link_text": ("sitelink_asset.link_text", lambda v: text(v, "A sitelink's link text", LINK_TEXT_CHARS), True),
        "description1": ("sitelink_asset.description1", lambda v: text(v, f"{what} description 1", SITELINK_DESCRIPTION_CHARS), False),
        "description2": ("sitelink_asset.description2", lambda v: text(v, f"{what} description 2", SITELINK_DESCRIPTION_CHARS), False),
        **_scheduled("sitelink_asset")})
    if not partial and bool(answer.get("description1")) != bool(answer.get("description2")):
        raise ValueError(f"{what} needs both descriptions or neither.")
    return {**fields, **_asset_urls(answer, partial, what)}, link


def callout(answer: Any, partial: bool = False) -> tuple[dict[str, Any], str]:
    """A callout's fields and text; the answer is the text alone, or {callout_text, start_date, end_date, schedule}."""
    answer = answer if isinstance(answer, dict) else {"callout_text": answer}
    fields = _asset(answer, partial, "The callout", {
        "callout_text": ("callout_asset.callout_text", lambda v: text(v, "A callout", CALLOUT_CHARS), True),
        **_scheduled("callout_asset")})
    return fields, str(answer.get("callout_text") or "").strip()


def _snippet_values(values: Any, header: Any) -> list[str]:
    out = [text(v, f"snippet '{header}' value", SNIPPET_VALUE_CHARS) for v in values or []]
    if not SNIPPET_VALUES[0] <= len(out) <= SNIPPET_VALUES[1]:
        raise ValueError(f"snippet '{header}' needs 3 to 10 values.")
    return out


def snippet(answer: dict[str, Any], partial: bool = False) -> dict[str, Any]:
    header = answer.get("header")
    return _asset(answer, partial, f"snippet '{header}'", {
        "header": ("structured_snippet_asset.header", lambda v: text(v, "A snippet's header", SNIPPET_VALUE_CHARS), True),
        "values": ("structured_snippet_asset.values", lambda v: _snippet_values(v, header), True)})


def promotion(answer: dict[str, Any], currency: str, partial: bool = False) -> tuple[dict[str, Any], str]:
    """A promotion: what is on offer, a percent or an amount off, an optional code or minimum order, its occasion and
    dates. Percent 20 means 20% (Google's 200,000)."""
    target = str(answer.get("promotion_target") or "").strip()
    what = f"promotion '{target}'" if target else "The promotion"
    if answer.get("up_to") is False:  # "up to" off: cleared on a change, left out of a new one
        answer = {**answer, "up_to": ""}
    for pair in (("percent_off", "money_amount_off"), ("promotion_code", "orders_over_amount")):
        given = [k for k in pair if answer.get(k) not in (None, "")]
        if len(given) > 1:
            raise ValueError(f"{what}: give {pair[0]} or {pair[1]}, not both.")
        if pair[0] == "percent_off" and not partial and not given:
            raise ValueError(f"{what} needs percent_off or money_amount_off.")
    fields = _asset(answer, partial, what, {
        "promotion_target": ("promotion_asset.promotion_target", lambda v: text(v, "A promotion's item", PROMOTION_TARGET_CHARS), True),
        "percent_off": ("promotion_asset.percent_off", lambda v: round(_percent(v, f"{what} percent_off", 1, 100) * 10_000), False),
        "money_amount_off": ("promotion_asset.money_amount_off", _money(currency, f"{what} money_amount_off"), False),
        "up_to": ("promotion_asset.discount_modifier", lambda v: "UP_TO", False),
        "occasion": ("promotion_asset.occasion", _enum(PROMOTION_OCCASIONS, "occasion"), False),
        "promotion_code": ("promotion_asset.promotion_code", lambda v: text(v, f"{what} code", PROMOTION_CODE_CHARS), False),
        "orders_over_amount": ("promotion_asset.orders_over_amount", _money(currency, f"{what} orders_over_amount"), False),
        "language_code": ("promotion_asset.language_code", lambda v: text(v, "language_code", 10), False),
        "redemption_start_date": ("promotion_asset.redemption_start_date", lambda v: date(v, "redemption_start_date"), False),
        "redemption_end_date": ("promotion_asset.redemption_end_date", lambda v: date(v, "redemption_end_date"), False),
        "terms_and_conditions_text": ("promotion_asset.terms_and_conditions_text", str, False),
        "terms_and_conditions_url": ("promotion_asset.terms_and_conditions_uri", lambda v: urls([v], what)[0], False),
        **_scheduled("promotion_asset")})
    fields = {**_flat(fields), **_asset_urls(answer, partial, what)}
    off = (f"{float(answer['percent_off']):g}% off" if answer.get("percent_off") not in (None, "")
           else f"{answer['money_amount_off']} {currency} off" if answer.get("money_amount_off") else "")
    return fields, " ".join(p for p in (off, target) if p)


def _offer(offer: Any, currency: str, i: int) -> dict[str, Any]:
    what = f"price offer {i}"
    if not isinstance(offer, dict):
        raise ValueError(f"{what} is {{header, description, price, unit?, final_url}}.")
    out = _asset(offer, False, what, {
        "header": ("header", lambda v: text(v, f"{what} header", PRICE_TEXT_CHARS), True),
        "description": ("description", lambda v: text(v, f"{what} description", PRICE_TEXT_CHARS), True),
        "price": ("price", _money(currency, f"{what} price"), True),
        "unit": ("unit", _enum(PRICE_UNITS, f"{what} unit"), False),
        "final_url": ("final_url", lambda v: urls([v], what)[0], True),
        "final_mobile_url": ("final_mobile_url", lambda v: urls([v], what)[0], False)})
    return out


def price(answer: dict[str, Any], currency: str, partial: bool = False) -> tuple[dict[str, Any], str]:
    """A price list: its type, qualifier, language and 3 to 8 offers (header, description, price, unit, page)."""

    def offers(values: Any) -> list[dict[str, Any]]:
        if not isinstance(values, list) or not PRICE_OFFERS[0] <= len(values) <= PRICE_OFFERS[1]:
            raise ValueError(f"A price list needs {PRICE_OFFERS[0]} to {PRICE_OFFERS[1]} offers.")
        return [_offer(o, currency, i) for i, o in enumerate(values, 1)]

    fields = _asset(answer, partial, "The price list", {
        "price_type": ("price_asset.type_", _enum(PRICE_TYPES, "price_type"), True),
        "price_qualifier": ("price_asset.price_qualifier", _enum(PRICE_QUALIFIERS, "price_qualifier"), False),
        "language_code": ("price_asset.language_code", lambda v: text(v, "language_code", 10), True),
        "offers": ("price_asset.price_offerings", offers, True)})
    headers = [str(o.get("header")) for o in answer.get("offers") or [] if isinstance(o, dict)]
    return fields, ", ".join(headers)


def call(answer: dict[str, Any], cid: str, partial: bool = False) -> tuple[dict[str, Any], str]:
    """A phone number to call, its country, how calls count as conversions, and when it shows."""
    fields = _asset(answer, partial, "The call asset", {
        "country_code": ("call_asset.country_code", _country, True),
        "phone_number": ("call_asset.phone_number", lambda v: text(v, "phone_number", PHONE_CHARS), True),
        "call_conversions": ("call_asset.call_conversion_reporting_state", _enum(CALL_CONVERSIONS, "call_conversions"), False),
        "conversion_action_id": ("call_asset.call_conversion_action",
                                 lambda v: f"customers/{cid}/conversionActions/{digits(v, 'conversion_action_id')}", False),
        "schedule": ("call_asset.ad_schedule_targets", asset_schedule, False)})
    if fields.get("call_asset.call_conversion_action"):  # Google uses the action only in this reporting state
        state = fields.setdefault("call_asset.call_conversion_reporting_state", "USE_RESOURCE_LEVEL_CALL_CONVERSION_ACTION")
        if state != "USE_RESOURCE_LEVEL_CALL_CONVERSION_ACTION":
            raise ValueError("A conversion action counts calls only with call_conversions "
                             "USE_RESOURCE_LEVEL_CALL_CONVERSION_ACTION.")
    return fields, str(answer.get("phone_number") or "").strip()


def _country(value: Any) -> str:
    out = str(value or "").strip().upper()
    if len(out) != 2 or not out.isalpha():
        raise ValueError("country_code is the two-letter country code, e.g. US.")
    return out


def _lead_fields(values: Any) -> list[dict[str, Any]]:
    """What the form asks, in order: Google's input types (FULL_NAME, EMAIL...), or {input_type, answers} for one a
    person picks from a list."""
    if not isinstance(values, list) or not values:
        raise ValueError("fields is the list of what the form asks, e.g. FULL_NAME, EMAIL, PHONE_NUMBER.")
    out = []
    for value in values:
        value = value if isinstance(value, dict) else {"input_type": value}
        entry: dict[str, Any] = {"input_type": _enum(LEAD_FORM_INPUTS, "A lead form field")(value.get("input_type"))}
        if value.get("answers"):
            entry["single_choice_answers"] = {"answers": [_said(a, "An answer") for a in value["answers"]]}
        out.append(entry)
    return out


def _questions(values: Any) -> list[dict[str, Any]]:
    if not isinstance(values, list) or len(values) > MAX_LEAD_FORM_QUESTIONS:
        raise ValueError(f"custom_questions is a list of up to {MAX_LEAD_FORM_QUESTIONS} {{question, answers?}}.")
    out = []
    for q in values:
        q = q if isinstance(q, dict) else {"question": q}
        entry: dict[str, Any] = {"custom_question_text": _said(q.get("question"), "A custom question")}
        if q.get("answers"):
            entry["single_choice_answers"] = {"answers": [_said(a, "An answer") for a in q["answers"]]}
        out.append(entry)
    return out


def lead_form(answer: dict[str, Any], cid: str, partial: bool = False) -> tuple[dict[str, Any], str]:
    """A lead form: what it says before and after it is sent, and the details it asks for. Leads are downloaded in
    Google Ads (no webhook)."""
    chars = LEAD_FORM_CHARS
    fields = _asset(answer, partial, "The lead form", {
        **{key: (f"lead_form_asset.{key}", lambda v, k=key: text(v, k, chars[k]), key in LEAD_FORM_REQUIRED) for key in chars},
        "call_to_action_type": ("lead_form_asset.call_to_action_type", _enum(LEAD_FORM_ACTIONS, "call_to_action_type"), True),
        "privacy_policy_url": ("lead_form_asset.privacy_policy_url", lambda v: urls([v], "The lead form")[0], True),
        "fields": ("lead_form_asset.fields", _lead_fields, True),
        "custom_questions": ("lead_form_asset.custom_question_fields", _questions, False),
        "post_submit_call_to_action_type": ("lead_form_asset.post_submit_call_to_action_type",
                                            _enum(LEAD_FORM_AFTER, "post_submit_call_to_action_type"), False),
        "desired_intent": ("lead_form_asset.desired_intent", _enum(LEAD_FORM_INTENTS, "desired_intent"), False),
        "background_image_asset_id": ("lead_form_asset.background_image_asset",
                                      lambda v: f"customers/{cid}/assets/{digits(v, 'background_image_asset_id')}", False),
        "final_urls": ("final_urls", lambda v: urls(v, "The lead form"), False)})
    return fields, str(answer.get("headline") or "").strip()


def business_name(value: Any) -> tuple[dict[str, Any], str]:
    name = text(value, "A business name", BUSINESS_NAME_CHARS)
    return {"text_asset.text": name}, name


def page_feed(answer: dict[str, Any], partial: bool = False) -> dict[str, Any]:
    """One page of a page feed (a Performance Max URL list): its address and labels."""
    def labels(values: Any) -> list[str]:
        if not isinstance(values, list):
            raise ValueError("labels is a list of words that group the pages.")
        return [_said(v, "A page label") for v in values]

    return _asset(answer, partial, "A page feed URL", {
        "page_url": ("page_feed_asset.page_url", lambda v: urls([v], "A page feed URL")[0], True),
        "labels": ("page_feed_asset.labels", labels, False)})


def _bidding_setting(a: dict[str, Any], cid: str) -> Built:
    """``advertising_channel_type`` in the answers (a change tool reads it from the campaign) limits the strategies to
    those that type of campaign can hold."""
    if not a.get("bidding_strategy"):
        raise ValueError("Give bidding_strategy with its target: a target means something different under each strategy.")
    channel = a.get("advertising_channel_type")
    return bidding(a, BIDDING.get(channel, frozenset()) if channel else None)


def _channel_prioritization(a: dict[str, Any], cid: str) -> Built:
    """The campaign's channel type rides in the answers as ``advertising_channel_type``."""
    return channel_prioritization(a.get("channel_prioritization"), a["advertising_channel_type"])


def _target_roas_override(a: dict[str, Any], cid: str) -> Built:
    return ({"target_roas": target_roas(a["target_roas_override"])}, []) if a.get("target_roas_override") is not None else ({}, [])


def _current(a: dict[str, Any], path: str) -> Any:
    """A change tool passes the item's current values as ``answers["current"]`` (paths as Google returns them)."""
    return (a.get("current") or {}).get(path)


def switch(value: Any, what: str) -> bool:
    """A yes/no input: JSON true/false or the strings "true"/"false" (any case). Anything else is refused, so a sheet's
    "false" or "no" never turns a setting on. An absent switch (None) reads as off, as it did before."""
    if value is None or isinstance(value, bool):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    raise ValueError(f"{what} must be true or false, not {str(value)[:40]!r}.")


def _flag(key: str, path: str) -> Setting:
    """A yes/no campaign setting that is one field."""
    return Setting(key, "Campaign", (path,), lambda a, cid: ({path: switch(a[key], key)}, []))


def _choice(key: str, path: str, options: tuple[str, ...]) -> Setting:
    """A campaign setting that is one of Google's values."""
    def build(a: dict[str, Any], cid: str) -> Built:
        value = str(a[key] or "").upper()
        if value not in options:
            raise ValueError(f"{key} must be one of {', '.join(options)}.")
        return {path: value}, []
    return Setting(key, "Campaign", (path,), build)


EU = ("CONTAINS_EU_POLITICAL_ADVERTISING", "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING")


def _eu_political_ads(a: dict[str, Any], cid: str) -> Built:
    """Google's choice, or yes/no (true: the campaign has EU political ads)."""
    value = a["eu_political_ads"]
    if isinstance(value, bool):
        value = EU[0] if value else EU[1]
    if value not in EU:
        raise ValueError(f"eu_political_ads must be one of {', '.join(EU)} (or true / false).")
    return {"contains_eu_political_advertising": value}, []


def asset_automation(a: dict[str, Any], current: Iterable[dict[str, Any]] = (),
                     types: dict[str, str] = AUTOMATION) -> list[dict[str, Any]]:
    """The asset automation settings of a campaign (``types`` AUTOMATION) or an ad (AD_AUTOMATION): ``current`` (as
    Google holds them) with each answered type set, in ``types`` order for a type not there yet. Google sends the list
    whole."""
    out = [dict(s) for s in current]
    for key, kind in types.items():
        if a.get(key):
            status = str(a[key]).upper()
            if status not in ("OPTED_IN", "OPTED_OUT"):
                raise ValueError(f"{key} is OPTED_IN or OPTED_OUT.")
            setting = next((s for s in out if s.get("asset_automation_type") == kind), None)
            if setting is None:
                out.append({"asset_automation_type": kind, "asset_automation_status": status})
            else:
                setting["asset_automation_status"] = status
    status = {s.get("asset_automation_type"): s.get("asset_automation_status") for s in out}
    if status.get(AUTOMATION["text_customization"]) == "OPTED_OUT" and status.get(AUTOMATION["final_url_expansion"]) == "OPTED_IN":
        raise ValueError("Google can't turn text customization off while final URL expansion is on: turn final URL "
                         "expansion off too, or keep text customization on.")
    return out


def _asset_automation(a: dict[str, Any], cid: str) -> Built:
    if a.get("advertising_channel_type") == "DEMAND_GEN":  # Google refuses every campaign-level switch there
        raise ValueError("A Demand Gen campaign's asset automation is set on each ad: manage_ads UPDATE with "
                         f"{', '.join(AD_AUTOMATION)} (OPTED_IN or OPTED_OUT).")
    return {"asset_automation_settings": asset_automation(a, _current(a, "asset_automation_settings") or ())}, [
        "asset_automation_settings"]


def _audience_mode(a: dict[str, Any], cid: str) -> Built:
    """Audiences narrow who sees the ads (TARGETING) or are only watched (OBSERVATION); other dimensions are kept."""
    mode = str(a["audience_mode"] or "").upper()
    if mode not in ("OBSERVATION", "TARGETING"):
        raise ValueError("audience_mode is OBSERVATION or TARGETING.")
    kept = [r for r in _current(a, "targeting_setting.target_restrictions") or [] if r.get("targeting_dimension") != "AUDIENCE"]
    return {"targeting_setting.target_restrictions": [
        *kept, {"targeting_dimension": "AUDIENCE", "bid_only": mode == "OBSERVATION"}]}, ["targeting_setting.target_restrictions"]


def _term_exclusions(a: dict[str, Any], cid: str) -> Built:
    """The whole list (an empty one removes them all)."""
    terms = list(a["term_exclusions"] or [])
    if len(terms) > 25:
        raise ValueError(f"{len(terms)} term exclusions; the most is 25.")
    return {"text_guidelines.term_exclusions": [text(t, "A term exclusion", 30) for t in terms]}, []


def _messaging_restrictions(a: dict[str, Any], cid: str) -> Built:
    restrictions = list(a["messaging_restrictions"] or [])
    if len(restrictions) > 40:
        raise ValueError(f"{len(restrictions)} messaging restrictions; the most is 40.")
    return {"text_guidelines.messaging_restrictions": [
        {"restriction_text": text(r, "A messaging restriction", 300), "restriction_type": "RESTRICTION_BASED_EXCLUSION"}
        for r in restrictions]}, ["text_guidelines.messaging_restrictions"]


def _excluded_account_assets(a: dict[str, Any], cid: str) -> Built:
    return {"excluded_parent_asset_field_types": [str(t).upper() for t in a["excluded_account_assets"] or []]}, []


FONT_QUESTION = ("pmax_campaign", "font")


def _brand(a: dict[str, Any], cid: str) -> Built:
    """Brand colours (both or neither; a change tool keeps the one not given) and the font (one of Google's)."""
    fields: dict[str, Any] = {}
    if a.get("main_color") or a.get("accent_color"):
        colours = [a.get("main_color") or _current(a, "brand_guidelines.main_color"),
                   a.get("accent_color") or _current(a, "brand_guidelines.accent_color")]
        if not all(colours):
            raise ValueError("Brand colours: give both the main and the accent colour, or neither.")
        for colour in colours:
            if not _COLOUR.fullmatch(str(colour).strip()):
                raise ValueError(f"Brand colour {colour!r} must be #rrggbb (six hexadecimal digits).")
        fields["brand_guidelines.main_color"], fields["brand_guidelines.accent_color"] = (str(c).strip() for c in colours)
    if a.get("font"):
        from .launch import steps  # the launch's own list of Google's fonts

        fonts = [value for value, _ in steps.question(*FONT_QUESTION).options]
        if a["font"] not in fonts:
            raise ValueError(f"The brand font must be one of Google's: {', '.join(fonts)}.")
        fields["brand_guidelines.predefined_font_family"] = a["font"]
    return fields, []


def _campaign_priority(a: dict[str, Any], cid: str) -> Built:
    if str(a["campaign_priority"]) not in ("0", "1", "2"):
        raise ValueError("Campaign priority is 0 (Low), 1 (Medium) or 2 (High).")
    return {"shopping_setting.campaign_priority": int(a["campaign_priority"])}, []


def _feed_label(a: dict[str, Any], cid: str) -> Built:
    return ({"shopping_setting.feed_label": text(a["feed_label"], "The feed label", 20)}, []) if a.get("feed_label") else ({}, [])


def _ads_on_excluded_brands(a: dict[str, Any], cid: str) -> Built:
    """Performance Max keeps the switch in its own settings, Shopping in its Shopping setting (``advertising_channel_type``
    rides in the answers; a launch of Performance Max is the default)."""
    if a.get("advertising_channel_type", "PERFORMANCE_MAX") == "SHOPPING":
        return {"shopping_setting.ignore_brand_exclusion_in_shopping_ads": switch(a["shopping_ads_on_excluded_brands"], "shopping_ads_on_excluded_brands")}, []
    return {"pmax_campaign_settings.brand_targeting_overrides.ignore_exclusions_for_shopping_ads":
            switch(a["shopping_ads_on_excluded_brands"], "shopping_ads_on_excluded_brands")}, []


def _product_feed(a: dict[str, Any], cid: str) -> Built:
    return {"shopping_setting.disable_product_feed": not switch(a["product_feed"], "product_feed")}, []


CAP_EVENTS, CAP_UNITS, CAP_LEVELS = ("IMPRESSION", "VIDEO_VIEW"), ("DAY", "WEEK", "MONTH"), ("CAMPAIGN", "AD_GROUP", "AD_GROUP_AD")


def _frequency_caps(a: dict[str, Any], cid: str) -> Built:
    """[{cap, event_type, time_unit, level, time_length}] (level CAMPAIGN and time_length 1 by default): the whole list,
    an empty one removes every cap."""
    if a.get("advertising_channel_type") == "DEMAND_GEN":
        raise ValueError("Google doesn't let Qore set a frequency cap on a Demand Gen campaign: it refuses one at the "
                         "campaign, ad group and ad level.")
    out = []
    for cap in a["frequency_caps"] or []:
        if not isinstance(cap, dict) or not str(cap.get("cap", "")).isdigit() or int(cap["cap"]) < 1:
            raise ValueError("Each frequency cap is {cap, event_type, time_unit}: cap a whole number of 1 or more.")
        key = {"level": cap.get("level", "CAMPAIGN"), "event_type": cap.get("event_type", "IMPRESSION"),
               "time_unit": cap.get("time_unit"), "time_length": int(cap.get("time_length", 1))}
        for field, options in (("level", CAP_LEVELS), ("event_type", CAP_EVENTS), ("time_unit", CAP_UNITS)):
            if key[field] not in options:
                raise ValueError(f"A frequency cap's {field} is one of {', '.join(options)}.")
        out.append({"key": key, "cap": int(cap["cap"])})
    return {"frequency_caps": out}, []


SETTINGS: dict[str, Setting] = {s.key: s for s in (
    Setting("bidding_strategy", "Campaign", (
        "manual_cpc", "maximize_conversions", "maximize_conversion_value", "target_spend", "target_impression_share",
        "target_roas", "target_cpa", "target_cpc", "manual_cpm", "target_cpm", "manual_cpv", "target_cpv"), _bidding_setting),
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
    Setting("roas_tolerance", "Campaign", ("maximize_conversion_value.target_roas_tolerance_percent_millis",), _bidding_setting),
    Setting("enhanced_cpc", "Campaign", ("manual_cpc.enhanced_cpc_enabled",), _bidding_setting),
    Setting("target_frequency", "Campaign", ("target_cpm.target_frequency_goal",), _bidding_setting),
    _flag("search_partners", "network_settings.target_search_network"),
    _flag("display_network", "network_settings.target_content_network"),
    _flag("youtube", "network_settings.target_youtube"),
    _flag("google_tv", "network_settings.target_google_tv_network"),
    _choice("location_target_type", "geo_target_type_setting.positive_geo_target_type", ("PRESENCE_OR_INTEREST", "PRESENCE")),
    _choice("location_exclude_type", "geo_target_type_setting.negative_geo_target_type", ("PRESENCE",)),
    Setting("eu_political_ads", "Campaign", ("contains_eu_political_advertising",), _eu_political_ads),
    _flag("ai_max", "ai_max_setting.enable_ai_max"),
    *(Setting(key, "Campaign", ("asset_automation_settings",), _asset_automation) for key in AUTOMATION),
    Setting("audience_mode", "Campaign", ("targeting_setting.target_restrictions",), _audience_mode),
    Setting("term_exclusions", "Campaign", ("text_guidelines.term_exclusions",), _term_exclusions),
    Setting("messaging_restrictions", "Campaign", ("text_guidelines.messaging_restrictions",), _messaging_restrictions),
    Setting("excluded_account_assets", "Campaign", ("excluded_parent_asset_field_types",), _excluded_account_assets),
    Setting("main_color", "Campaign", ("brand_guidelines.main_color",), _brand),
    Setting("accent_color", "Campaign", ("brand_guidelines.accent_color",), _brand),
    Setting("font", "Campaign", ("brand_guidelines.predefined_font_family",), _brand),
    Setting("campaign_priority", "Campaign", ("shopping_setting.campaign_priority",), _campaign_priority),
    Setting("feed_label", "Campaign", ("shopping_setting.feed_label",), _feed_label),
    _flag("local_products", "shopping_setting.enable_local"),
    Setting("shopping_ads_on_excluded_brands", "Campaign", (
        "pmax_campaign_settings.brand_targeting_overrides.ignore_exclusions_for_shopping_ads",
        "shopping_setting.ignore_brand_exclusion_in_shopping_ads"), _ads_on_excluded_brands),
    Setting("product_feed", "Campaign", ("shopping_setting.disable_product_feed",), _product_feed),
    Setting("frequency_caps", "Campaign", ("frequency_caps",), _frequency_caps),
    _flag("view_through_optimization", "view_through_conversion_optimization_enabled"),
)}
#: The campaign settings a change tool sets through ``fields`` (bidding keys go through ``bidding`` with the campaign's
#: strategy; dates, name, status and the budget link are the tool's own).
CAMPAIGN_KEYS = tuple(k for k, s in SETTINGS.items() if s.resource == "Campaign" and s.build is not _bidding_setting)
BID_KEYS = tuple(dict.fromkeys(k for keys in TAKES.values() for k in keys))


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
