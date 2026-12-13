"""Tool: keyword_forecast — Google Keyword Planner forecast for a list of keywords (GenerateKeywordForecastMetrics).

Read-only. One forecast for the whole list as a campaign: clicks, cost, conversions and the averages Google expects.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

from mcp.types import TextContent, Tool

from .. import settings
from . import _planning

MAX_KEYWORDS = 200
MATCH_TYPES = ("BROAD", "PHRASE", "EXACT")

TOOL = Tool(
    name="keyword_forecast",
    description=(
        "Google Keyword Planner forecast: what `keywords` (up to 200, one `match_type`, default BROAD) could earn as "
        "one campaign at `max_cpc` and a daily `budget` (account currency): clicks, cost, conversions, average CPC and "
        "CPA for the whole list (Google gives no per-keyword split or impressions). `locations` are Google location ids "
        "(find_locations); `languages` names or codes. Google search only. `date_range` {start_date, end_date} "
        "(YYYY-MM-DD, future, within a year; default the next 30 days). Read-only; an estimate, not a promise. "
        "Allows about one call per second per account. Say the settings (locations, language, dates, bid, budget) with the numbers."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "customer_id": {
                "type": "string",
                "description": "Account id, digits, from list_accessible_customers.",
            },
            "keywords": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Keywords to forecast.",
            },
            "match_type": {
                "type": "string",
                "enum": [m.lower() for m in MATCH_TYPES],
                "description": "Default broad.",
            },
            "max_cpc": {
                "type": "number",
                "description": "Highest bid per click, account currency.",
            },
            "budget": {
                "type": "number",
                "description": "Daily budget, account currency.",
            },
            "locations": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Up to 10 Google location ids; empty = worldwide.",
            },
            "languages": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Language names or codes; empty = all.",
            },
            "date_range": {
                "type": "object",
                "properties": {
                    "start_date": {"type": "string"},
                    "end_date": {"type": "string"},
                },
                "description": "Forecast window, YYYY-MM-DD.",
            },
        },
        "required": ["customer_id", "keywords", "max_cpc"],
    },
)


def _money(micros: Any) -> float:
    return round((micros or 0) / 1_000_000, 2)


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    customer_id = str(arguments["customer_id"]).replace("-", "").strip()
    keywords = [
        str(k).strip() for k in arguments.get("keywords") or [] if str(k).strip()
    ]
    if not 1 <= len(keywords) <= MAX_KEYWORDS:
        raise ValueError(f"Give 1 to {MAX_KEYWORDS} keywords per call.")
    match_type = str(arguments.get("match_type") or "broad").upper()
    if match_type not in MATCH_TYPES:
        raise ValueError("match_type must be broad, phrase or exact.")
    locations = _planning.location_resources(arguments.get("locations"))
    languages = [
        r
        for r in (
            _planning.language_resource(client, customer_id, name)
            for name in arguments.get("languages") or []
        )
        if r
    ]

    window = arguments.get("date_range") or {}
    start = str(
        window.get("start_date") or (date.today() + timedelta(days=1)).isoformat()
    )
    end = str(
        window.get("end_date")
        or (date.fromisoformat(start) + timedelta(days=29)).isoformat()
    )
    strategy: dict[str, Any] = {
        "max_cpc_bid_micros": settings.micros(arguments.get("max_cpc"), "max_cpc")
    }
    if arguments.get("budget"):
        strategy["daily_budget_micros"] = settings.micros(arguments["budget"], "budget")
    request: dict[str, Any] = {
        "customer_id": customer_id,
        "forecast_period": {"start_date": start, "end_date": end},
        "campaign": {
            "geo_target_constants": locations,
            "language_constants": [lang[0] for lang in languages],
            "bidding_strategy": {"manual_cpc_bidding_strategy": strategy},
            "ad_groups": [
                {"keywords": [{"text": k, "match_type": match_type} for k in keywords]}
            ],
        },
    }
    # Without the account map's currency (an account not in it), the account's own: money is never unlabelled.
    currency = str(arguments.get("_account_currency") or "") or _planning.account_currency(client, customer_id)
    if currency:
        request["currency_code"] = currency

    service = client.get_service("KeywordPlanIdeaService")
    _planning.pace(customer_id)
    response = _planning.with_retry(
        lambda: service.generate_keyword_forecast_metrics(request=request)
    )
    m = response.campaign_forecast_metrics
    payload = {
        "settings": {
            "account": customer_id,
            "keywords": len(keywords),
            "match_type": match_type.lower(),
            "locations": _planning.location_names(client, customer_id, locations)
            or "worldwide",
            "languages": [lang[1] for lang in languages] or "all languages",
            "dates": f"{start} to {end}",
            "max_cpc": arguments.get("max_cpc"),
            "daily_budget": arguments.get("budget"),
            "network": "google_search",
        },
        "currency": currency,
        "clicks": round(m.clicks or 0, 1),
        "cost": _money(m.cost_micros),
        "conversions": round(m.conversions or 0, 1),
        "average_cpc": _money(m.average_cpc_micros),
        "average_cpa": _money(m.average_cpa_micros),
    }
    return [TextContent(type="text", text=json.dumps(payload))]
