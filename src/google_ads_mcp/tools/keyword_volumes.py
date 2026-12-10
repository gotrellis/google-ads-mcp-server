"""Tool: keyword_volumes — Google Keyword Planner numbers for exact keywords (GenerateKeywordHistoricalMetrics).

Read-only. For a list of keywords: average monthly searches, the monthly trend, advertiser competition and the
top-of-page bid range in the account's currency, plus the close variants Google counts with each keyword.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.types import TextContent, Tool

from . import _planning

MAX_KEYWORDS = 10_000

TOOL = Tool(
    name="keyword_volumes",
    description=(
        "Google Keyword Planner: search volume for exact `keywords` (up to 10,000) on one account: average "
        "monthly searches, monthly trend, competition and the top-of-page bid range in the account's currency, "
        "with the close variants Google counts together. `locations` are Google location ids (find_locations); "
        "`language` is a name or code. Default network Google search only, last 12 months. `monthly_searches` lists counts in the order of `settings.trend_months`. Read-only. Measure a whole list in one call rather than one call per keyword."
        " Settle the country and language first: find_locations for place names; when the person named neither and the account's campaigns serve one country, use it and say so. Show one settings line (locations, language, network, months, from the answer's `settings`) with every answer. Include search partners only when asked, and say the numbers then differ from Google search alone. avg_monthly_searches is a rounded average; the bid range is what advertisers paid for the top of the page, not a price; competition means advertisers bidding, not ranking difficulty."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "customer_id": {"type": "string", "description": "Account id, digits, from list_accessible_customers."},
            "keywords": {"type": "array", "items": {"type": "string"}, "description": "Exact keywords to measure."},
            "locations": {"type": "array", "items": {"type": "string"}, "description": "Up to 10 Google location ids; empty = worldwide."},
            "language": {"type": "string", "description": "Searchers' language, name or code; empty = all."},
            "network": {"type": "string", "enum": list(_planning.NETWORKS), "description": "Default google_search."},
        },
        "required": ["customer_id", "keywords"],
    },
)


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    customer_id = str(arguments["customer_id"]).replace("-", "").strip()
    keywords = [str(k).strip() for k in arguments.get("keywords") or [] if str(k).strip()]
    if not 1 <= len(keywords) <= MAX_KEYWORDS:
        raise ValueError("Give 1 to 10,000 keywords per call.")
    locations = _planning.location_resources(arguments.get("locations"))
    network, network_name = _planning.network_enum(client, arguments.get("network"))
    language = _planning.language_resource(client, customer_id, arguments.get("language"))
    currency = str(arguments.get("_account_currency") or "")

    request: dict[str, Any] = {
        "customer_id": customer_id,
        "keywords": keywords,
        "geo_target_constants": locations,
        "keyword_plan_network": network,
    }
    if language:
        request["language"] = language[0]

    service = client.get_service("KeywordPlanIdeaService")
    _planning.pace(customer_id)
    response = _planning.with_retry(lambda: service.generate_keyword_historical_metrics(request=request))

    payload = {
        "settings": {
            "account": customer_id,
            "locations": [loc.split("/")[-1] for loc in locations],
            "language": language[1] if language else "all languages",
            "network": network_name,
            "months": "last 12 months (Google's default)",
            "trend_months": _planning.month_labels(response.results[0].keyword_metrics) if response.results else [],
        },
        "currency": currency,
        "keywords": [
            {**_planning.metrics_row(r.text, r.keyword_metrics, currency), "close_variants": list(r.close_variants)}
            for r in response.results
        ],
    }
    return [TextContent(type="text", text=json.dumps(payload))]
