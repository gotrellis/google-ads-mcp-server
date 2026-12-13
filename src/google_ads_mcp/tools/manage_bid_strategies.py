"""Tool: manage_bid_strategies — portfolio bid strategies (shared by several campaigns), moving a campaign onto or off
one, seasonality adjustments and data exclusions.

Targets and limits are built by ``settings`` (``portfolio_bidding``, which uses the launch's ``bidding``): Target ROAS is a
percent, money is in the account currency. A change to a portfolio's target shows every campaign it affects by name.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from mcp.types import TextContent, Tool

from .. import settings
from . import _area, _engine, manage_campaigns
from ._engine import ItemChange

_LIMITS = {"cpc_bid_floor_micros": "Lowest CPC bid", "cpc_bid_ceiling_micros": "Highest CPC bid"}
_SCHEMES = ("target_cpa", "target_roas", "maximize_conversions", "maximize_conversion_value")
_EVENT = ("name", "description", "start_date_time", "end_date_time", "devices", "campaigns", "advertising_channel_types")

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {
    "BiddingStrategy": frozenset({
        "name", "target_cpa.target_cpa_micros", "target_cpa.cpc_bid_ceiling_micros", "target_cpa.cpc_bid_floor_micros",
        "target_roas.target_roas", "target_roas.cpc_bid_ceiling_micros", "target_roas.cpc_bid_floor_micros",
        "target_roas.target_roas_tolerance_percent_millis",
        "maximize_conversions.target_cpa_micros", "maximize_conversions.cpc_bid_ceiling_micros", "maximize_conversions.cpc_bid_floor_micros",
        "maximize_conversion_value.target_roas", "maximize_conversion_value.cpc_bid_ceiling_micros",
        "maximize_conversion_value.cpc_bid_floor_micros", "maximize_conversion_value.target_roas_tolerance_percent_millis",
        "target_spend.cpc_bid_ceiling_micros", "target_impression_share.location",
        "target_impression_share.location_fraction_micros", "target_impression_share.cpc_bid_ceiling_micros"}),
    "Campaign": frozenset({"bidding_strategy"}),
    "BiddingSeasonalityAdjustment": frozenset({*_EVENT, "conversion_rate_modifier"}),
    "BiddingDataExclusion": frozenset(_EVENT),
}

_ITEM_PROPERTIES = {
    "kind": {"type": "string", "enum": ["PORTFOLIO", "SEASONALITY", "DATA_EXCLUSION"]},
    "strategy_id": {"type": "string", "description": "PORTFOLIO UPDATE, REMOVE, ATTACH."},
    "campaign_id": {"type": "string", "description": "PORTFOLIO ATTACH, DETACH."},
    "event_id": {"type": "string", "description": "SEASONALITY / DATA_EXCLUSION UPDATE, REMOVE."},
    "name": {"type": "string"},
    "bidding_strategy": {"type": "string", "description": "PORTFOLIO ADD: TARGET_CPA, TARGET_ROAS, MAXIMIZE_CONVERSIONS, "
                         "MAXIMIZE_CONVERSION_VALUE, TARGET_SPEND or TARGET_IMPRESSION_SHARE. DETACH: the campaign's own strategy."},
    "target_cpa": {"type": "number"},
    "target_roas": {"type": "number", "description": "A percent: 400 means 400%."},
    "roas_tolerance": {"type": "number"},
    "min_cpc_limit": {"type": "number", "description": "Lowest CPC bid, portfolio only (0 removes it)."},
    "max_cpc_limit": {"type": "number", "description": "Highest CPC bid, portfolio only (0 removes it)."},
    "impression_share_location": {"type": "string"},
    "impression_share_percent": {"type": "number"},
    "impression_share_max_cpc": {"type": "number"},
    "description": {"type": "string"},
    "start": {"type": "string", "description": "YYYY-MM-DD or YYYY-MM-DD HH:MM."},
    "end": {"type": "string", "description": "YYYY-MM-DD (that whole day is included) or YYYY-MM-DD HH:MM (exclusive)."},
    "devices": {"type": "array", "items": {"type": "string", "enum": ["MOBILE", "DESKTOP", "TABLET"]}, "description": "Default: all."},
    "campaign_ids": {"type": "array", "items": {"type": "string"}, "description": "Scope: these campaigns."},
    "channels": {"type": "array", "items": {"type": "string", "enum": ["SEARCH", "DISPLAY", "SHOPPING"]}, "description": "Scope: every campaign of these types."},
    "conversion_rate_change": {"type": "number", "description": "SEASONALITY: expected change in conversion rate, percent (30 = 30% higher, -20 = 20% lower; -90 to 900)."},
}

TOOL = Tool(
    name="manage_bid_strategies",
    description=(
        "Portfolio bid strategies, seasonality adjustments and data exclusions. operation ADD, UPDATE, REMOVE (permanent), "
        "ATTACH or DETACH; each item has a kind. PORTFOLIO: ADD (name, bidding_strategy, its target in the launch's words and units, "
        "min_cpc_limit / max_cpc_limit and roas_tolerance, which only a portfolio has); UPDATE (strategy_id and what changes; the "
        "preview names every campaign it affects: ask whether they mean all of them); REMOVE a strategy no campaign uses; "
        "ATTACH (campaign_id, strategy_id) moves a campaign onto it; DETACH (campaign_id, bidding_strategy and its target) moves it "
        "back to its own strategy. SEASONALITY (up to 14 days, ahead of a sale: start, end, conversion_rate_change percent) and "
        "DATA_EXCLUSION (past or current days whose data should not train bidding: start, end): scope by campaign_ids or channels, "
        "optional devices; UPDATE and REMOVE by event_id. Money in the account's currency." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["ADD", "UPDATE", "REMOVE", "ATTACH", "DETACH"]},
            "items": {"type": "array", "items": {"type": "object", "properties": _ITEM_PROPERTIES, "required": ["kind"]}},
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "operation", "items"],
    },
)


def _label(path: str) -> str:
    last = path.rsplit(".", 1)[-1]
    return _LIMITS.get(last) or manage_campaigns.LABELS.get(path) or (
        "Target ROAS tolerance" if last == "target_roas_tolerance_percent_millis" else
        {"target_roas": "Target ROAS", "target_cpa_micros": "Target CPA"}.get(last, last.replace("_", " ")))


def _labels(fields: dict[str, Any]) -> dict[str, str]:
    return {p: _label(p) for p in fields}


def _campaigns_on(client: Any, cid: str, strategy: str) -> list[str]:
    query = (f"SELECT campaign.resource_name, campaign.name FROM campaign WHERE campaign.bidding_strategy = '{strategy}' "
             "AND campaign.status != 'REMOVED'")
    return sorted(str(r.campaign.name) for r in client.get_service("GoogleAdsService").search(customer_id=cid, query=query))


def _answers(item: dict[str, Any], strategy: str, allowed: tuple[str, ...]) -> dict[str, Any]:
    given = {k: item[k] for k in (*settings.BID_KEYS, *settings.LIMIT_KEYS) if item.get(k) is not None}
    for key in given:
        if key not in allowed:
            word = manage_campaigns.WORDS.get(key) or key.replace("_", " ")
            raise ValueError(f"{strategy} has no {word}; leave it out." if key not in settings.LIMIT_KEYS else
                             f"{strategy} has no {word}: Google lets only Target CPA, Target ROAS, Maximize conversions and "
                             "Maximize conversion value hold a CPC bid floor and ceiling.")
    return given


def _add(index: int, cid: str, item: dict[str, Any]) -> ItemChange:
    name = str(item.get("name") or "").strip()
    strategy = str(item.get("bidding_strategy") or "").upper()
    if not name or not strategy:
        raise ValueError("A new portfolio strategy needs a name and bidding_strategy.")
    if strategy not in settings.PORTFOLIO_TAKES:
        raise ValueError(f"A portfolio strategy is one of {', '.join(settings.PORTFOLIO_TAKES)}.")
    answers = _answers(item, strategy, settings.PORTFOLIO_TAKES[strategy])
    missing = [k for k in settings.TAKES["TARGET_IMPRESSION_SHARE"] if k not in answers] if strategy == "TARGET_IMPRESSION_SHARE" else []
    if missing:
        raise ValueError(f"Target impression share needs {', '.join(settings.TAKES['TARGET_IMPRESSION_SHARE'])}.")
    fields, hidden = settings.portfolio_bidding({"bidding_strategy": strategy, **answers})
    return ItemChange(resource="bidding_strategy", key=f"customers/{cid}/biddingStrategies/-{index + 1}", operation="CREATE",
                      fields={"name": name, **fields}, entity="Portfolio bid strategy", name=name,
                      labels={"name": "name", **_labels(fields)}, write_only=hidden,
                      warnings=["A portfolio strategy does nothing until campaigns are attached (ATTACH)."])


def _strategy_rn(cid: str, item: dict[str, Any]) -> str:
    return f"customers/{cid}/biddingStrategies/{_area.digits(item.get('strategy_id'), 'strategy_id')}"


def _update(client: Any, cid: str, item: dict[str, Any]) -> ItemChange:
    rn = _strategy_rn(cid, item)
    paths = ["type_", "name", "target_impression_share.location", "target_impression_share.location_fraction_micros",
             "target_impression_share.cpc_bid_ceiling_micros"]
    now = _area.current(client, cid, "bidding_strategy", rn, paths)
    if not now:
        raise ValueError(f"Portfolio strategy {rn} was not found in this account.")
    strategy = str(now.get("type_") or "")
    if strategy not in settings.PORTFOLIO_TAKES:
        raise ValueError(f"This portfolio strategy is {manage_campaigns.strategy_words(strategy)}, which Qore doesn't change.")
    answers = _answers(item, strategy, settings.PORTFOLIO_TAKES[strategy])
    if strategy == "TARGET_IMPRESSION_SHARE" and answers:  # Google takes the three together: keep those not given
        answers.setdefault("impression_share_location", now.get("target_impression_share.location"))
        answers.setdefault("impression_share_percent", (now.get("target_impression_share.location_fraction_micros") or 0) / 10_000)
        answers.setdefault("impression_share_max_cpc", (now.get("target_impression_share.cpc_bid_ceiling_micros") or 0) / 1e6)
    fields: dict[str, Any] = {}
    if answers:
        fields, _ = settings.portfolio_bidding({"bidding_strategy": strategy, **answers}, partial=True)
    if item.get("name") is not None:
        name = str(item["name"]).strip()
        if not name:
            raise ValueError("A portfolio strategy's name can't be empty.")
        fields["name"] = name
    if not fields:
        raise ValueError("Nothing to change: give a name, a target, min_cpc_limit, max_cpc_limit or roas_tolerance.")
    change = ItemChange(resource="bidding_strategy", key=rn, operation="UPDATE", fields=fields, entity="Portfolio bid strategy",
                        name_field="name", labels={"name": "name", **_labels(fields)})
    if set(fields) - {"name"} and (names := _campaigns_on(client, cid, rn)):
        change.warnings.append(f"Shared by {len(names)} campaign{'' if len(names) == 1 else 's'}, all affected: {', '.join(names)}. "
                               "Google may relearn for up to 7 days.")
    return change


def _remove(client: Any, cid: str, item: dict[str, Any]) -> ItemChange:
    rn = _strategy_rn(cid, item)
    if names := _campaigns_on(client, cid, rn):
        raise ValueError(f"Google won't remove a strategy campaigns still use. On it: {', '.join(names)}. Move them off first (DETACH).")
    change = _area.removal(client, cid, rn, "portfolio bid strategy")
    change.name_field = "name"
    return change


def _portfolio_name(client: Any, cid: str, rn: str) -> str:
    return _area.names(client, cid, [rn]).get(rn) or rn.rsplit("/", 1)[-1]


def _campaign_now(client: Any, cid: str, item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    key = f"customers/{cid}/campaigns/{_area.digits(item.get('campaign_id'), 'campaign_id')}"
    now = _area.current(client, cid, "campaign", key, ["name", "advertising_channel_type", *manage_campaigns.BIDDING_READ])
    if not now:
        raise ValueError(f"Campaign {key} was not found in this account.")
    return key, now


#: A portfolio type -> the campaign strategy it stands for, where Google names them apart (a portfolio's target CPA
#: is Maximize conversions with a target on a campaign of its own).
PORTFOLIO_AS = {"TARGET_CPA": "MAXIMIZE_CONVERSIONS", "TARGET_ROAS": "MAXIMIZE_CONVERSION_VALUE"}


def _attach(client: Any, cid: str, item: dict[str, Any]) -> ItemChange:
    key, now = _campaign_now(client, cid, item)
    rn = _strategy_rn(cid, item)
    if now.get("bidding_strategy") == rn:
        raise ValueError("The campaign is on this portfolio strategy already.")
    target = _area.current(client, cid, "bidding_strategy", rn, ["name", "type_"])
    if not target:
        raise ValueError(f"Portfolio strategy {rn} was not found in this account.")
    channel, kind = str(now.get("advertising_channel_type") or ""), str(_engine._plain(target.get("type_")) or "")
    offered = settings.BIDDING.get(channel)
    if offered and kind and kind not in _engine.UNSET_ENUMS and PORTFOLIO_AS.get(kind, kind) not in offered and kind not in offered:
        usable = sorted(k for k in settings.PORTFOLIO_TAKES if PORTFOLIO_AS.get(k, k) in offered or k in offered)
        raise ValueError(f'"{target["name"]}" is a {manage_campaigns.strategy_words(kind)} portfolio, which a '
                         f"{_engine._enum_words(channel).lower()} campaign can't use"
                         + (f"; choose a portfolio of {', '.join(manage_campaigns.strategy_words(k) for k in usable)}"
                            if usable else "") + ", or set the campaign's own strategy with manage_campaigns.")
    own = manage_campaigns.strategy_words(str(now.get("bidding_strategy_type") or ""))
    here = _campaigns_on(client, cid, rn)
    warnings = [f"Moves the campaign from {'another portfolio strategy' if now.get('bidding_strategy') else f'its own {own}'} onto "
                f"\"{target['name']}\"; Google relearns for up to 7 days."]
    if here:
        warnings.append(f"Already on it: {', '.join(here)}.")
    return ItemChange(resource="campaign", key=key, operation="UPDATE", fields={"bidding_strategy": rn}, entity="Campaign",
                      name_field="name", labels={"bidding_strategy": "Portfolio bid strategy"}, warnings=warnings,
                      shown_as={rn: target["name"], "": f"its own {own}",
                                **({now["bidding_strategy"]: _portfolio_name(client, cid, now["bidding_strategy"])}
                                   if now.get("bidding_strategy") else {})})


def _detach(client: Any, cid: str, item: dict[str, Any]) -> ItemChange:
    key, now = _campaign_now(client, cid, item)
    portfolio = str(now.get("bidding_strategy") or "")
    if not portfolio:
        raise ValueError("The campaign is not on a portfolio strategy: change its own strategy with manage_campaigns.")
    if not item.get("bidding_strategy"):
        raise ValueError("A campaign taken off a portfolio needs a strategy of its own: give bidding_strategy (and its target), "
                         "e.g. MAXIMIZE_CONVERSIONS.")
    channel = str(now.get("advertising_channel_type") or "")
    change = manage_campaigns.bidding_change({**item, "bidding_strategy": str(item["bidding_strategy"]).upper()},
                                       {**now, "bidding_strategy": "", "bidding_strategy_type": ""}, channel)
    name = _portfolio_name(client, cid, portfolio)
    others = [n for n in _campaigns_on(client, cid, portfolio) if n != now.get("name")]
    change.key, change.entity, change.name_field = key, "Campaign", "name"
    change.labels = {**manage_campaigns.LABELS, "bidding_strategy": "Portfolio bid strategy"}
    change.expect = {**change.expect, "bidding_strategy": None}
    change.shown_as = {portfolio: name}
    change.warnings = [f"Takes the campaign off portfolio \"{name}\" onto its own "
                       f"{manage_campaigns.strategy_words(str(item['bidding_strategy']).upper())}; Google relearns for up to 7 days."
                       + (f" {len(others)} other campaign{'' if len(others) == 1 else 's'} stay on it." if others else "")]
    return change


def _when(value: Any, what: str, *, end: bool = False) -> datetime:
    text = str(value or "").strip()
    for form, whole_day in (("%Y-%m-%d %H:%M:%S", False), ("%Y-%m-%d %H:%M", False), ("%Y-%m-%d", True)):
        try:
            when = datetime.strptime(text, form)
        except ValueError:
            continue
        return when + timedelta(days=1) if end and whole_day else when
    raise ValueError(f"{what} must be YYYY-MM-DD or YYYY-MM-DD HH:MM.")


def _modifier(percent: Any) -> float:
    try:
        change = float(percent)
    except (TypeError, ValueError):
        raise ValueError("conversion_rate_change is a percent: 30 means 30% higher, -20 means 20% lower.") from None
    if isinstance(percent, bool) or change == 0 or not -90 <= change <= 900:
        raise ValueError("conversion_rate_change is a percent from -90 to 900, not 0: 30 means 30% higher, -20 means 20% lower.")
    return round(1 + change / 100, 6)


def _scope(client: Any, cid: str, item: dict[str, Any]) -> dict[str, Any]:
    ids, channels = item.get("campaign_ids"), item.get("channels")
    if bool(ids) == bool(channels):
        raise ValueError("Give campaign_ids (these campaigns) or channels (every campaign of a type: SEARCH, DISPLAY, SHOPPING), not both and not neither.")
    if ids:
        return {"scope": "CAMPAIGN", "campaigns": [f"customers/{cid}/campaigns/{_area.digits(i, 'campaign id')}" for i in ids]}
    wanted = [str(c).upper() for c in channels]
    if not set(wanted) <= {"SEARCH", "DISPLAY", "SHOPPING"}:
        raise ValueError("channels are SEARCH, DISPLAY or SHOPPING: Google takes no others (v26). For Performance Max "
                         "or other campaigns, give their campaign_ids.")
    return {"scope": "CHANNEL", "advertising_channel_types": wanted}


def _devices(value: Any) -> list[str]:
    devices = [str(d).upper() for d in value]
    if not set(devices) <= {"MOBILE", "DESKTOP", "TABLET"}:
        raise ValueError("devices are MOBILE, DESKTOP or TABLET.")
    return devices


def _span(fields: dict[str, Any], now: dict[str, Any]) -> None:
    start = datetime.strptime(str(fields.get("start_date_time") or now.get("start_date_time")), "%Y-%m-%d %H:%M:%S")
    end = datetime.strptime(str(fields.get("end_date_time") or now.get("end_date_time")), "%Y-%m-%d %H:%M:%S")
    if not timedelta(0) < end - start <= timedelta(days=14):
        raise ValueError("Google takes a period of more than 0 and up to 14 days (the end is not included).")


def _stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%d %H:%M:%S")


def _event_fields(client: Any, cid: str, item: dict[str, Any], seasonality: bool, now: dict[str, Any] | None) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if item.get("name") is not None:
        fields["name"] = settings.text(item["name"], "The name", 255)
    if item.get("description") is not None:
        fields["description"] = settings.text(item["description"], "The description", 2048)
    if item.get("start") is not None:
        fields["start_date_time"] = _stamp(_when(item["start"], "start"))
    if item.get("end") is not None:
        fields["end_date_time"] = _stamp(_when(item["end"], "end", end=True))
    if item.get("devices") is not None:
        fields["devices"] = _devices(item["devices"])
    if now is None or item.get("campaign_ids") or item.get("channels"):
        scope = _scope(client, cid, item)
        if now is not None and scope["scope"] != now.get("scope"):
            raise ValueError("An adjustment's scope can't change (campaigns to channels or back): remove it and add a new one.")
        fields.update(scope if now is None else {k: v for k, v in scope.items() if k != "scope"})
    if item.get("conversion_rate_change") is not None:
        if not seasonality:
            raise ValueError("A data exclusion has no conversion rate change: it leaves the days out of bidding.")
        fields["conversion_rate_modifier"] = _modifier(item["conversion_rate_change"])
    if now is None:
        need = ("start_date_time", "end_date_time", "name") + (("conversion_rate_modifier",) if seasonality else ())
        if lacking := [k for k in need if k not in fields]:
            raise ValueError("A new " + ("seasonality adjustment" if seasonality else "data exclusion") + " needs name, start, end"
                             + (" and conversion_rate_change" if seasonality else "") + f" (missing: {', '.join(lacking)}).")
    if "start_date_time" in fields or "end_date_time" in fields:
        _span(fields, now or {})
    return fields


_EVENT_LABELS = {"start_date_time": "start", "end_date_time": "end (not included)", "conversion_rate_modifier": "conversion rate change",
                 "advertising_channel_types": "campaign types", "campaigns": "campaigns", "devices": "devices", "scope": "applies to"}


def _event(client: Any, cid: str, index: int, item: dict[str, Any], operation: str, seasonality: bool) -> ItemChange:
    resource = "bidding_seasonality_adjustment" if seasonality else "bidding_data_exclusion"
    segment = "biddingSeasonalityAdjustments" if seasonality else "biddingDataExclusions"
    entity, kind = ("Seasonality adjustment", "seasonality adjustment") if seasonality else ("Data exclusion", "data exclusion")
    if operation == "ADD":
        fields = _event_fields(client, cid, item, seasonality, None)
        change = ItemChange(resource=resource, key=f"customers/{cid}/{segment}/-{index + 1}", operation="CREATE", fields=fields,
                            entity=entity, name=fields["name"], labels=_EVENT_LABELS)
        names = _area.names(client, cid, fields.get("campaigns", []))
        change.shown_as = {rn: names.get(rn) or rn.rsplit("/", 1)[-1] for rn in fields.get("campaigns", [])}
        return change
    rn = f"customers/{cid}/{segment}/{_area.digits(item.get('event_id'), 'event_id')}"
    if operation == "REMOVE":
        change = _area.removal(client, cid, rn, kind)
        change.name_field = "name"
        return change
    now = _area.current(client, cid, resource, rn, ["name", "scope", "start_date_time", "end_date_time"])
    if not now:
        raise ValueError(f"The {kind} {rn} was not found in this account.")
    fields = _event_fields(client, cid, item, seasonality, now)
    if not fields:
        raise ValueError("Nothing to change: give name, description, start, end, devices, campaign_ids or channels"
                         + (", conversion_rate_change." if seasonality else "."))
    return ItemChange(resource=resource, key=rn, operation="UPDATE", fields=fields, entity=entity, name_field="name",
                      labels=_EVENT_LABELS)


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "").upper()
    if operation not in ("ADD", "UPDATE", "REMOVE", "ATTACH", "DETACH"):
        raise ValueError("operation must be ADD, UPDATE, REMOVE, ATTACH or DETACH.")
    changes: list[ItemChange] = []
    for index, item in enumerate(_area.items_of(arguments)):
        kind = str(item.get("kind") or "").upper()
        if kind == "PORTFOLIO":
            if operation in ("ATTACH", "DETACH"):
                changes.append((_attach if operation == "ATTACH" else _detach)(client, cid, item))
            else:
                changes.append(_add(index, cid, item) if operation == "ADD" else (_update if operation == "UPDATE" else _remove)(client, cid, item))
        elif kind in ("SEASONALITY", "DATA_EXCLUSION") and operation not in ("ATTACH", "DETACH"):
            changes.append(_event(client, cid, index, item, operation, kind == "SEASONALITY"))
        else:
            raise ValueError("kind is PORTFOLIO (ADD, UPDATE, REMOVE, ATTACH, DETACH), SEASONALITY or DATA_EXCLUSION (ADD, UPDATE, REMOVE).")
    return _area.respond(client, arguments, cid, changes)
