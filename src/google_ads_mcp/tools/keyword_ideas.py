"""Tool: keyword_ideas — Google Keyword Planner ideas (KeywordPlanIdeaService.GenerateKeywordIdeas).

Read-only. From seed words, a page or a whole site, returns related keywords with their monthly searches,
trend, advertiser competition and top-of-page bid range in the account's currency, plus Google's concept
labels (brand, other brands, size...). Settings used come back with the ideas so the answer can state them.
"""

from __future__ import annotations

import json
from itertools import islice
from typing import Any

from mcp.types import TextContent, Tool

from .. import settings
from . import _planning

# ponytail: 50 keeps one answer under chat's 80,000-character tool limit; Q asks for more when it needs them.
DEFAULT_LIMIT = 50
MAX_LIMIT = 1000
MAX_SEEDS = 20

TOOL = Tool(
    name="keyword_ideas",
    description=(
        "Google Keyword Planner: keyword ideas for one account, from seed `keywords` (1-20), a page `url`, "
        "keywords and a url together, or a whole `site`. Each idea has average monthly searches, the monthly "
        "trend, competition (advertisers bidding), the top-of-page bid range in the account's currency and "
        "Google's concept labels (BRAND / OTHER_BRANDS / NON_BRAND groups). `locations` are Google location ids "
        "(use find_locations for place names); `language` is a name or code (English, en). Defaults: Google "
        "search only, last 12 months, 50 ideas (`limit` up to 1000). `monthly_searches` lists counts in the order of `settings.trend_months`. Read-only. Allows about one call per second per account: put up to 20 seeds in one call rather than one call per keyword."
        " Settle the country and language first: find_locations for place names; when the person named neither and the account's campaigns serve one country, use it and say so. Show one settings line (locations, language, network, months, from the answer's `settings`) with every answer. Include search partners only when asked, and say the numbers then differ from Google search alone. Set brand terms apart (the account's own brand and other companies' brands), judged from the "
        "keyword text: `concepts` labels help group ideas but are sparse. Never recommend bidding on another company's "
        "brand unless asked. avg_monthly_searches is a rounded average; the bid range is what advertisers paid for the top of the page, not a price; competition means advertisers bidding, not ranking difficulty."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "customer_id": {"type": "string", "description": "Account id, digits, from list_accessible_customers."},
            "keywords": {"type": "array", "items": {"type": "string"}, "description": "1-20 seed words or phrases."},
            "url": {"type": "string", "description": "A page to take ideas from (alone, or with keywords)."},
            "site": {"type": "string", "description": "A whole domain to take ideas from (alone)."},
            "locations": {"type": "array", "items": {"type": "string"}, "description": "Up to 10 Google location ids; empty = worldwide."},
            "language": {"type": "string", "description": "Searchers' language, name or code; empty = all."},
            "network": {"type": "string", "enum": list(_planning.NETWORKS), "description": "Default google_search."},
            "limit": {"type": "integer", "description": f"Most ideas to return (default {DEFAULT_LIMIT}, max {MAX_LIMIT})."},
            "include_adult": {"type": "boolean", "description": "Include adult ideas (default false)."},
        },
        "required": ["customer_id"],
    },
)


def _seed(arguments: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    keywords = [str(k).strip() for k in arguments.get("keywords") or [] if str(k).strip()]
    url = str(arguments.get("url") or "").strip()
    site = str(arguments.get("site") or "").strip()
    if site and (keywords or url):
        raise ValueError("Give a site on its own, or keywords and/or a url.")
    if not (keywords or url or site):
        raise ValueError("Give seed keywords, url or site.")
    if keywords and not 1 <= len(keywords) <= MAX_SEEDS:
        raise ValueError(f"Give 1 to {MAX_SEEDS} seed keywords per call.")
    for keyword in keywords:
        if len(keyword) > 80:
            raise ValueError(f"'{keyword[:40]}...' is longer than 80 characters.")
        if len(keyword.split()) > 10:
            raise ValueError(f"'{keyword}' has more than 10 words.")
    if site:
        return "site_seed", {"site": site}
    if keywords and url:
        return "keyword_and_url_seed", {"keywords": keywords, "url": url}
    if url:
        return "url_seed", {"url": url}
    return "keyword_seed", {"keywords": keywords}


def _concepts(idea: Any) -> list[dict[str, str]]:
    annotations = getattr(idea, "keyword_annotations", None)
    return [
        {"name": c.name, "group": c.concept_group.name, "group_type": c.concept_group.type_.name}
        for c in getattr(annotations, "concepts", None) or []
    ]


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    customer_id = str(arguments["customer_id"]).replace("-", "").strip()
    seed_kind, seed = _seed(arguments)
    try:
        limit = int(arguments.get("limit") or DEFAULT_LIMIT)
    except (TypeError, ValueError):
        limit = 0
    if not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be a whole number from 1 to {MAX_LIMIT}.")
    locations = _planning.location_resources(arguments.get("locations"))
    network, network_name = _planning.network_enum(client, arguments.get("network"))
    language = _planning.language_resource(client, customer_id, arguments.get("language"))
    currency = str(arguments.get("_account_currency") or "")

    request: dict[str, Any] = {
        "customer_id": customer_id,
        "geo_target_constants": locations,
        "keyword_plan_network": network,
        "include_adult_keywords": settings.switch(arguments.get("include_adult"), "include_adult"),
        "keyword_annotation": [client.enums.KeywordPlanKeywordAnnotationEnum.KEYWORD_CONCEPT],
        "page_size": limit,
        seed_kind: seed,
    }
    if language:
        request["language"] = language[0]

    service = client.get_service("KeywordPlanIdeaService")
    _planning.pace(customer_id)
    ideas = _planning.with_retry(lambda: list(islice(service.generate_keyword_ideas(request=request), limit)))

    payload = {
        "settings": {
            "account": customer_id,
            "locations": [loc.split("/")[-1] for loc in locations],
            "language": language[1] if language else "all languages",
            "network": network_name,
            "months": "last 12 months (Google's default)",
            "trend_months": _planning.month_labels(ideas[0].keyword_idea_metrics) if ideas else [],
            "seed": seed,
        },
        "currency": currency,
        "ideas": [
            {**_planning.metrics_row(idea.text, idea.keyword_idea_metrics, currency), "concepts": _concepts(idea)}
            for idea in ideas
        ],
    }
    return [TextContent(type="text", text=json.dumps(payload))]
