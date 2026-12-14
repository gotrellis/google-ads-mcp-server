"""Tool: manage_campaigns — every setting a campaign launch sets, changed after launch with the launch's own keys,
words and units (``settings``), plus removing a campaign.

Bidding: a target given without ``bidding_strategy`` goes to the strategy the campaign already uses; a switch is held to
the strategies the campaign's type can hold, and never silently drops an existing target (refused unless the call gives
the new value or ``clear_existing_targets``). Criteria (locations, languages, audiences, brand lists) are
``manage_targeting``; the budget is ``manage_budgets``.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from mcp.types import TextContent, Tool

from .. import settings
from ..launch import listing_groups
from . import _area, _engine, _planning
from ._engine import ItemChange

STATUSES = ("ENABLED", "PAUSED", "REMOVED")
#: Where each strategy keeps its target: (target CPA path, target ROAS path) (manage_recommendations reads it too).
TARGET_PATHS = {
    "MAXIMIZE_CONVERSIONS": ("maximize_conversions.target_cpa_micros", None),
    "TARGET_CPA": ("target_cpa.target_cpa_micros", None),
    "MAXIMIZE_CONVERSION_VALUE": (None, "maximize_conversion_value.target_roas"),
    "TARGET_ROAS": (None, "target_roas.target_roas"),
}
LABELS = {
    "start_date_time": "start date",
    "end_date_time": "end date",
    "campaign_budget": "budget",
    "contains_eu_political_advertising": "EU political ads declaration",
    "network_settings.target_search_network": "search partners",
    "network_settings.target_content_network": "Display network",
    "network_settings.target_youtube": "YouTube",
    "network_settings.target_google_tv_network": "Google TV",
    "bidding_strategy_type": "Bid strategy",
    "manual_cpc.enhanced_cpc_enabled": "Enhanced CPC",
    "maximize_conversions.target_cpa_micros": "Target CPA",
    "target_cpa.target_cpa_micros": "Target CPA",
    "maximize_conversion_value.target_roas": "Target ROAS",
    "target_roas.target_roas": "Target ROAS",
    "maximize_conversion_value.target_roas_tolerance_percent_millis": "Target ROAS tolerance",
    "target_cpc.target_cpc_micros": "Target CPC",
    "target_spend.cpc_bid_ceiling_micros": "Maximum CPC bid limit",
    "target_impression_share.location": "Impression share location",
    "target_impression_share.location_fraction_micros": "Impression share target",
    "target_impression_share.cpc_bid_ceiling_micros": "Impression share maximum CPC",
    "target_cpm.target_frequency_goal.target_count": "Target frequency",
    "target_cpm.target_frequency_goal.time_unit": "Target frequency per",
    "geo_target_type_setting.positive_geo_target_type": "Location option",
    "geo_target_type_setting.negative_geo_target_type": "Location option for exclusions",
    "tracking_url_template": "Tracking template",
    "final_url_suffix": "Final URL suffix",
    "url_custom_parameters": "Custom parameters",
    "ai_max_setting.enable_ai_max": "AI Max",
    "asset_automation_settings": "Asset optimization",
    "targeting_setting.target_restrictions": "Audience mode",
    "text_guidelines.term_exclusions": "Term exclusions",
    "text_guidelines.messaging_restrictions": "Messaging restrictions",
    "excluded_parent_asset_field_types": "Account-level assets not used",
    "brand_guidelines_enabled": "Brand guidelines",
    "brand_guidelines.main_color": "Brand main colour",
    "brand_guidelines.accent_color": "Brand accent colour",
    "brand_guidelines.predefined_font_family": "Brand font",
    "shopping_setting.campaign_priority": "Campaign priority",
    "shopping_setting.feed_label": "Feed label",
    "shopping_setting.enable_local": "Local products",
    "shopping_setting.ignore_brand_exclusion_in_shopping_ads": "Shopping ads on excluded brands",
    "pmax_campaign_settings.brand_targeting_overrides.ignore_exclusions_for_shopping_ads": "Shopping ads on excluded brands",
    "shopping_setting.disable_product_feed": "Product feed",
    "frequency_caps": "Frequency caps",
    "view_through_conversion_optimization_enabled": "View-through conversion optimization",
    "goal_config_level": "Conversion goals used",
    "custom_conversion_goal": "Custom conversion goal",
}
#: An existing target a switch would drop: (where the campaign holds it, what it is called).
TARGETS = (
    ("maximize_conversions.target_cpa_micros", "target CPA"), ("target_cpa.target_cpa_micros", "target CPA"),
    ("maximize_conversion_value.target_roas", "target ROAS"), ("target_roas.target_roas", "target ROAS"),
    ("target_spend.cpc_bid_ceiling_micros", "max CPC limit"), ("target_cpc.target_cpc_micros", "target CPC"),
    ("target_impression_share.location_fraction_micros", "target impression share"),
)
#: What each bidding answer is called (for the target it sets).
WORDS = {"target_cpa": "target CPA", "target_roas": "target ROAS", "roas_tolerance": "target ROAS tolerance",
         "max_cpc_limit": "max CPC limit", "target_cpc": "target CPC", "enhanced_cpc": "enhanced CPC",
         "target_frequency": "target frequency", **dict.fromkeys(settings.TAKES["TARGET_IMPRESSION_SHARE"], "target impression share")}
BRAND_COLOURS = ("brand_guidelines.main_color", "brand_guidelines.accent_color")
BIDDING_READ = ["bidding_strategy_type", "bidding_strategy", *(path for path, _ in TARGETS),
                 "target_impression_share.location", "target_impression_share.cpc_bid_ceiling_micros",
                 "maximize_conversion_value.target_roas_tolerance_percent_millis", "manual_cpc.enhanced_cpc_enabled",
                 "target_cpm.target_frequency_goal.target_count", "target_cpm.target_frequency_goal.time_unit"]
#: Strategies that are an empty message: a switch to one sends it, a person sees ``bidding_strategy_type`` change.
EMPTY_STRATEGIES = ("manual_cpm", "manual_cpv", "target_cpv")
#: A strategy message with fields, sent with none set -> the field an update names instead (left empty).
EMPTY_LEAF = {"maximize_conversions": "maximize_conversions.target_cpa_micros",
              "maximize_conversion_value": "maximize_conversion_value.target_roas",
              "target_spend": "target_spend.cpc_bid_ceiling_micros",
              "manual_cpc": "manual_cpc.enhanced_cpc_enabled"}
_SETTING_PATHS = {p for key in (*settings.CAMPAIGN_KEYS, *settings.BID_KEYS) for p in settings.SETTINGS[key].paths}
OWN_KEYS = ("campaign_id", "status", "name", "start_date", "end_date", "campaign_budget_id", "bidding_strategy",
            "clear_existing_targets", "conversion_goals", "custom_conversion_goal_id", "brand_guidelines", "inventory_filter",
            "brand_inclusions")
KEYS = frozenset({*OWN_KEYS, *settings.BID_KEYS, *settings.CAMPAIGN_KEYS})

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {
    "Campaign": frozenset({"status", "name", "start_date_time", "end_date_time", "campaign_budget", *EMPTY_STRATEGIES,
                           "pmax_campaign_settings.brand_targeting_overrides",  # holds only the switch below
                           # The automation list goes whole, but only each type's status is set; a video crawl setting
                           # goes back as Google holds it (excluded in change_exclusions.yaml).
                           *(_SETTING_PATHS - {"asset_automation_settings"}),
                           "asset_automation_settings.asset_automation_type",
                           "asset_automation_settings.asset_automation_status"}),
    "CampaignConversionGoal": frozenset({"biddable"}),
    "ConversionGoalCampaignConfig": frozenset({"goal_config_level", "custom_conversion_goal"}),
}

TOOL = Tool(
    name="manage_campaigns",
    description=(
        "Change campaigns that exist. Keys and units are the launch questions' (same words): status (ENABLED, PAUSED, or "
        "REMOVED: permanent), name, start_date / end_date (YYYY-MM-DD; end_date null runs with no end). Bidding: "
        "bidding_strategy (only those the campaign's type can hold) with target_cpa, target_roas (a percent: 400 = 400%), "
        "roas_tolerance (percent), target_cpc, max_cpc_limit (0 removes it), impression_share_location / _percent / "
        "_max_cpc, enhanced_cpc, target_frequency {count, time_unit} (Target CPM); a target alone goes to the strategy the "
        "campaign uses. Other settings: search_partners, display_network, youtube, google_tv, location_target_type, "
        "location_exclude_type, eu_political_ads, ai_max, text_customization, final_url_expansion, video_enhancement, "
        "image_enhancement, landing_page_images, sourced_videos, audience_mode, tracking_template, final_url_suffix, "
        "custom_parameters, term_exclusions, messaging_restrictions, excluded_account_assets, main_color, accent_color, "
        "font, brand_inclusions (AI Max: the whole list of brand list ids to show for), brand_guidelines (true only, alone in its call: can't be turned off), campaign_priority, feed_label, "
        "local_products, shopping_ads_on_excluded_brands, product_feed, inventory_filter (Shopping: [{dimension, value}], "
        "the whole filter), frequency_caps, view_through_optimization, campaign_budget_id (move onto another budget of the same kind, daily or total), "
        "conversion_goals (biddable on/off), custom_conversion_goal_id (null: the account's goals). Only the keys given "
        "change; money in the account's currency. A started campaign's start date can't move. A campaign on a portfolio bid "
        "strategy changes it with manage_bid_strategies, not here."
        " A campaign without an EU political ads declaration takes no location change: ask the person whether it has EU "
        "political ads, set eu_political_ads (manage_campaigns), then add the location." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["UPDATE"], "description": "Default UPDATE."},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "description": "campaign_id and the keys to change (see the tool description).",
                    "properties": {
                        "campaign_id": {"type": "string"},
                        "status": {"type": "string", "enum": list(STATUSES)},
                        "bidding_strategy": {"type": "string"},
                        "target_roas": {"type": "number", "description": "A percent: 400 means 400%."},
                        "end_date": {"type": ["string", "null"]},
                        "conversion_goals": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "category": {"type": "string"},
                                    "origin": {"type": "string"},
                                    "biddable": {"type": "boolean"},
                                },
                                "required": ["category", "origin", "biddable"],
                            },
                        },
                    },
                    "required": ["campaign_id"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _day(value: Any, what: str) -> str:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ValueError(f"{what} must be YYYY-MM-DD.") from None


def strategy_words(strategy: str) -> str:
    return _engine._enum_words(strategy) if strategy else "no strategy"


def bidding_change(item: dict[str, Any], now: dict[str, Any], channel: str) -> ItemChange:
    """The bidding part of one campaign's change: its fields, the strategy it expects and its warnings."""
    if channel not in settings.BIDDING:
        raise ValueError(f"Qore changes the bid strategy of {', '.join(settings.BIDDING)} campaigns; this campaign is "
                         f"{channel or 'of no known type'}.")
    if now.get("bidding_strategy"):
        raise ValueError("This campaign uses a portfolio bid strategy shared with other campaigns: change its target with "
                         "manage_bid_strategies (UPDATE the portfolio, which changes every campaign on it), or take the campaign "
                         "off it (DETACH) and then change its own strategy here.")
    kind = str(now.get("bidding_strategy_type") or "")
    strategy = str(item.get("bidding_strategy") or kind).upper()
    if strategy != kind and strategy not in settings.BIDDING[channel] and settings.STANDS_FOR.get(strategy) in settings.BIDDING[channel]:
        strategy = settings.STANDS_FOR[strategy]  # the same target, where this type keeps it
    switch = strategy != kind
    given = [k for k in settings.BID_KEYS if item.get(k) is not None]
    for key in given:
        if key not in settings.TAKES.get(strategy, ()):
            raise ValueError(f"{strategy} has no {WORDS[key]}; leave it out, or pick the strategy that takes it." if switch
                             else f"This campaign bids with {strategy_words(kind)}, which has no {WORDS[key]}; switch bidding_strategy.")
    answers: dict[str, Any] = {"bidding_strategy": strategy, **{k: item[k] for k in given}}
    if not switch and strategy == "TARGET_IMPRESSION_SHARE":  # Google takes the three together: keep those not given
        answers.setdefault("impression_share_location", now.get("target_impression_share.location"))
        answers.setdefault("impression_share_percent", (now.get("target_impression_share.location_fraction_micros") or 0) / 10_000)
        answers.setdefault("impression_share_max_cpc", (now.get("target_impression_share.cpc_bid_ceiling_micros") or 0) / 1e6)
    # The channel's set limits a switch only: a campaign keeps a strategy Google no longer offers for new ones.
    fields, empty = settings.bidding(answers, settings.BIDDING[channel] if switch else None)
    if len(fields) == 1 and (leaf := EMPTY_LEAF.get(next(iter(fields)))) and not next(iter(fields.values())):
        # A strategy with nothing set: Google refuses a mask naming its message ("a field with subfields") and takes one
        # of its fields named and left empty (proven live). A new campaign keeps the message (the launch builds it).
        fields, empty = {leaf: None}, [leaf]
    if not switch:  # only what was asked: not the strategy's own message, not the inputs kept
        asked = {p for k in given for p in settings.SETTINGS[k].paths}
        return ItemChange(resource="campaign", key="", operation="UPDATE",
                          fields={p: v for p, v in fields.items() if p not in empty and (p in asked or p.rsplit(".", 1)[0] in asked)})
    dropped = sorted({word for path, word in TARGETS if now.get(path)} - {WORDS[k] for k in given})
    if dropped and not item.get("clear_existing_targets"):
        raise ValueError(f"Switching to {strategy} would drop the campaign's {', '.join(dropped)}; give the new value or "
                         "clear_existing_targets=true.")
    warnings = [f"Switches the bid strategy from {strategy_words(kind)} to {strategy_words(strategy)}; Google relearns for up to 7 days."]
    if dropped:
        warnings.append(f"Removes the campaign's {', '.join(dropped)}.")
    return ItemChange(resource="campaign", key="", operation="UPDATE", fields=fields, write_only=empty,
                      expect={"bidding_strategy_type": strategy}, warnings=warnings)


def _inventory_filter(client: Any, cid: str, campaign_id: str, key: str, filters: Any) -> list[ItemChange]:
    """The campaign's product scope, replaced whole: the filter there now is removed and the new one created (an empty
    list removes the filter: the campaign then advertises every product)."""
    if not isinstance(filters, list) or len(filters) > 7:
        raise ValueError("inventory_filter is a list of up to 7 {dimension, value} (dimensions as in product groups).")
    built = [listing_groups.scope_dimension(f) for f in filters]
    dimensions, named = [d for d, _ in built], [n for _, n in built]
    service = client.get_service("GoogleAdsService")
    query = (f"SELECT campaign_criterion.resource_name FROM campaign_criterion WHERE campaign_criterion.campaign = '{key}' "
             "AND campaign_criterion.type = 'LISTING_SCOPE'")
    rows = _planning.with_retry(lambda: list(service.search(customer_id=cid, query=query)))
    out = [ItemChange(resource="campaign_criterion", key=row.campaign_criterion.resource_name, operation="REMOVE",
                      entity="Inventory filter", name="inventory filter", reads=["status"]) for row in rows]
    if dimensions:
        out.append(ItemChange(resource="campaign_criterion", key=f"customers/{cid}/campaignCriteria/{campaign_id}~-1",
                              operation="CREATE", fields={"campaign": key, "listing_scope.dimensions": dimensions},
                              entity="Inventory filter", name=f"inventory filter: {', '.join(named)}",
                              labels={"listing_scope.dimensions": ""}, write_only=["listing_scope.dimensions"]))
    return out


def _brand_guidelines(client: Any, arguments: dict[str, Any], cid: str, items: list[dict[str, Any]]) -> list[TextContent]:
    """Turning brand guidelines on: Google's own call (EnablePMaxBrandGuidelines), not an update, and it has no preview,
    so the preview is Qore's reads. Google picks the campaign's top brand assets (business name, logos)."""
    item = items[0]
    if len(items) > 1 or set(item) - {"campaign_id", "brand_guidelines", "main_color", "accent_color", "font"}:
        raise ValueError("Turning brand guidelines on is its own call: send it alone, with main_color, accent_color and "
                         "font if wanted.")
    if item["brand_guidelines"] is not True:
        raise ValueError("Google can't turn brand guidelines off once they are on.")
    key = f"customers/{cid}/campaigns/{_area.digits(item['campaign_id'], 'campaign_id')}"
    brand, _ = settings.fields(["main_color", "accent_color", "font"], item, cid)
    warning = ("Brand guidelines can't be turned off once on. Google moves the business name and logos to the campaign, "
               "picking its top-performing brand assets. Google has no preview for this change.")
    change = ItemChange(resource="campaign", key=key, operation="UPDATE", fields={"brand_guidelines_enabled": True, **brand},
                        entity="Campaign", name_field="name", labels=LABELS, warnings=[warning])
    operation = {"campaign": key, "auto_populate_brand_assets": True, "main_color": brand.get("brand_guidelines.main_color"),
                 "accent_color": brand.get("brand_guidelines.accent_color"),
                 "font_family": brand.get("brand_guidelines.predefined_font_family")}

    def send() -> tuple[dict[int, str], list[Any]]:
        response = client.get_service("CampaignService").enable_p_max_brand_guidelines(
            request={"customer_id": cid, "operations": [{k: v for k, v in operation.items() if v is not None}]})
        results = list(response.results)
        error = getattr(results[0], "enablement_error", None) if results else None
        return ({0: error.message} if error is not None and error.code else {}), results

    answer = _engine.run(client, cid, [change], validate_only=arguments.get("validate_only", True) is not False,
                         checksum=arguments.get("checksum"), currency=str(arguments.get("_account_currency") or ""),
                         send=send)
    return [TextContent(type="text", text=json.dumps(_engine.compact(answer) if arguments.get("compact") else answer))]


def _custom_goal(client: Any, cid: str, campaign_id: str, goal_id: Any) -> ItemChange:
    """The campaign bids for one custom conversion goal, or (``None``) for the account's goals; goals by their names."""
    key = f"customers/{cid}/conversionGoalCampaignConfigs/{campaign_id}"
    goal = {"goal_config_level": "CUSTOMER", "custom_conversion_goal": None} if goal_id is None else {
        "goal_config_level": "CAMPAIGN",
        "custom_conversion_goal": f"customers/{cid}/customConversionGoals/{_area.digits(goal_id, 'custom_conversion_goal_id')}"}
    now = _area.current(client, cid, "conversion_goal_campaign_config", key, ["custom_conversion_goal"])
    goals = [rn for rn in (goal["custom_conversion_goal"], now.get("custom_conversion_goal")) if rn]
    found = _area.names(client, cid, goals)
    return ItemChange(resource="conversion_goal_campaign_config", key=key, operation="UPDATE", fields=goal,
                      entity="Campaign conversion goals", name=f"campaign {campaign_id}", labels=LABELS,
                      shown_as={rn: _area.called(found, rn, "custom goal") for rn in goals},
                      warnings=["Changes what the bid strategy optimises for; Google may relearn for up to 7 days."])


def _brand_inclusions(client: Any, cid: str, campaign_id: str, key: str, lists: Any) -> list[ItemChange]:
    """The brand lists the campaign's ads show for (AI Max brand inclusions), as the whole set: lists not given are
    detached, new ones attached; an empty list detaches every one. Exclusions stay ``manage_targeting``'s."""
    if not isinstance(lists, list) or len(lists) > 10:
        raise ValueError("brand_inclusions is the whole list of brand list ids to show ads for (up to 10; [] removes them).")
    wanted = {settings.brand_list(cid, _area.digits(i, "A brand list id"))["brand_list.shared_set"] for i in lists}
    service = client.get_service("GoogleAdsService")
    query = ("SELECT campaign_criterion.resource_name, campaign_criterion.brand_list.shared_set FROM campaign_criterion "
             f"WHERE campaign_criterion.campaign = '{key}' AND campaign_criterion.type = 'BRAND_LIST' "
             "AND campaign_criterion.negative = FALSE")
    rows = _planning.with_retry(lambda: list(service.search(customer_id=cid, query=query)))
    there = {row.campaign_criterion.brand_list.shared_set: row.campaign_criterion.resource_name for row in rows}
    found = _area.names(client, cid, sorted(wanted | set(there)))
    out = [ItemChange(resource="campaign_criterion", key=rn, operation="REMOVE", entity="Brand inclusion",
                      name=_area.called(found, shared_set, "brand list"), reads=["status"])
           for shared_set, rn in sorted(there.items()) if shared_set not in wanted]
    for n, shared_set in enumerate(sorted(wanted - set(there)), 1):
        out.append(ItemChange(resource="campaign_criterion", key=f"customers/{cid}/campaignCriteria/{campaign_id}~-{n}",
                              operation="CREATE", fields={"campaign": key, **settings.brand_list(cid, shared_set.rsplit("/", 1)[-1]),
                                                          "negative": False},
                              entity="Brand inclusion", name=_area.called(found, shared_set, "brand list"),
                              labels={"negative": ""}))
    return out


def _campaign(client: Any, cid: str, item: dict[str, Any]) -> list[ItemChange]:
    """One item's changes: the campaign's own, then its conversion goals and inventory filter."""
    campaign_id = _area.digits(item.get("campaign_id"), "campaign_id")
    key = f"customers/{cid}/campaigns/{campaign_id}"
    unknown = sorted(set(item) - KEYS)
    if unknown:
        raise ValueError(f"Campaign {campaign_id}: {', '.join(unknown)} is not a campaign setting this tool changes; the "
                         "keys are the launch questions' (see the tool description).")
    if item.get("status") is not None and _area.status(item["status"], STATUSES) == "REMOVED":
        if {k for k, v in item.items() if v is not None} - {"campaign_id", "status"}:
            raise ValueError(f"Campaign {campaign_id}: a campaign being removed takes no other change.")
        return [_area.removal(client, cid, key, "campaign")]
    if item.get("brand_guidelines") is not None:
        raise ValueError("Turning brand guidelines on is its own call: send it alone.")

    bidding = item.get("bidding_strategy") is not None or any(item.get(k) is not None for k in settings.BID_KEYS)
    if item.get("feed_label") == "":
        raise ValueError(f"Campaign {campaign_id}: a feed label can't be emptied; give the feed label (up to 20 "
                         "characters) or leave feed_label out.")
    given = [k for k in settings.CAMPAIGN_KEYS if item.get(k) is not None]  # null is "not given": nothing turned off
    now: dict[str, Any] = {}
    channel = ""
    if bidding or given:
        colours = BRAND_COLOURS if {"main_color", "accent_color"} & set(given) else ()  # the one not given is kept
        paths = ["advertising_channel_type", *(BIDDING_READ if bidding else []),
                 *(p for k in given for p in settings.SETTINGS[k].paths), *colours]
        now = _area.current(client, cid, "campaign", key, list(dict.fromkeys(paths)))
        if not now:
            raise ValueError(f"Campaign {campaign_id} was not found in this account.")
        channel = str(now.get("advertising_channel_type") or "")

    change = bidding_change(item, now, channel) if bidding else ItemChange(resource="campaign", key=key, operation="UPDATE")
    change.key, change.entity, change.name_field, change.labels = key, "Campaign", "name", LABELS
    fields = change.fields
    if item.get("status") is not None:
        fields["status"] = _area.status(item["status"], STATUSES)
    if item.get("name"):
        fields["name"] = str(item["name"]).strip()
    if item.get("start_date"):
        fields["start_date_time"] = f"{_day(item['start_date'], 'start_date')} 00:00:00"
    if "end_date" in item:  # null (or NONE, the launch's word) runs the campaign with no end
        end = item["end_date"]
        fields["end_date_time"] = None if end in (None, "NONE") else f"{_day(end, 'end_date')} 23:59:59"
    own, _ = settings.fields(given, {**item, "advertising_channel_type": channel, "current": now}, cid)
    fields.update(own)
    # Google takes both brand colours together: the one kept as it is goes in the request without a line of its own.
    change.write_only += [p for p in BRAND_COLOURS if p in fields and str(fields[p]).lower() == str(now.get(p) or "").lower()]
    if fields and all(p in change.write_only and p in BRAND_COLOURS for p in fields):
        raise ValueError(f"Campaign {campaign_id}: nothing to change; the brand colours are already those.")
    if item.get("campaign_budget_id"):
        fields["campaign_budget"] = f"customers/{cid}/campaignBudgets/{_area.digits(item['campaign_budget_id'], 'campaign_budget_id')}"
        change.warnings.append("Moves the campaign onto another budget; check who else uses it with manage_budgets.")

    out = [change] if fields else []
    for goal in item.get("conversion_goals") or []:
        category, origin = str(goal["category"]).upper(), str(goal["origin"]).upper()
        if not (category.replace("_", "").isalpha() and origin.replace("_", "").isalpha()):
            raise ValueError("conversion goal category and origin must be Google's names, e.g. PURCHASE / WEBSITE.")
        out.append(ItemChange(
            resource="campaign_conversion_goal", key=f"customers/{cid}/campaignConversionGoals/{campaign_id}~{category}~{origin}",
            operation="UPDATE", fields={"biddable": settings.switch(goal["biddable"], "biddable")}, entity="Campaign conversion goal",
            name=f"{category} / {origin}",
            warnings=["Changes what the bid strategy optimises for; Google may relearn for up to 7 days."]))
    if "custom_conversion_goal_id" in item:
        out.append(_custom_goal(client, cid, campaign_id, item["custom_conversion_goal_id"]))
    if item.get("inventory_filter") is not None:
        out += _inventory_filter(client, cid, campaign_id, key, item["inventory_filter"])
    if item.get("brand_inclusions") is not None:
        out += _brand_inclusions(client, cid, campaign_id, key, item["brand_inclusions"])
    if not out:
        raise ValueError(f"Campaign {campaign_id}: nothing to change.")
    return out


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    if str(arguments.get("operation") or "UPDATE").upper() != "UPDATE":
        raise ValueError("This tool changes campaigns that exist; launch a new campaign with stage_google_structure.")
    items = _area.items_of(arguments)
    if any(item.get("brand_guidelines") is not None for item in items):
        return _brand_guidelines(client, arguments, cid, items)
    changes = [change for item in items for change in _campaign(client, cid, item)]
    # A filter (or set of brand inclusions) is replaced by removing the old and creating the new: both or neither, or
    # the campaign would advertise every product (or for every brand) in between.
    return _area.respond(client, arguments, cid, changes, atomic=any(c.resource == "campaign_criterion" for c in changes))
