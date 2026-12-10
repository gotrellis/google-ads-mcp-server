"""Tool: find_locations — Google location ids for place names (GeoTargetConstantService.SuggestGeoTargetConstants).

Read-only and needs no account. The keyword research tools take Google location ids; this turns
"United States" or "Toronto" into them, with the full name and type so the right place can be picked.
"""

from __future__ import annotations

import json
from typing import Any

from google.ads.googleads.errors import GoogleAdsException
from mcp.types import TextContent, Tool

from ._errors import google_ads_error_message

TOOL = Tool(
    name="find_locations",
    description=(
        "Google location ids for place `names` (1-10, e.g. 'United States', 'Toronto'), for keyword_ideas and "
        "keyword_volumes. Returns each match's id, full name, type (Country, State, City...) and country. "
        "Optional `country_code` (e.g. US) narrows the matches. Needs no customer_id. Read-only. Pick the match whose "
        "type and country fit what the person meant."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "names": {"type": "array", "items": {"type": "string"}, "description": "Place names, 1-10."},
            "country_code": {"type": "string", "description": "Two-letter country code to narrow the matches."},
            "locale": {"type": "string", "description": "Language of the returned names (default en)."},
        },
        "required": ["names"],
    },
)


def _text(value: Any) -> str:
    return str(getattr(value, "name", value))


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    names = [str(n).strip() for n in arguments.get("names") or [] if str(n).strip()]
    if not 1 <= len(names) <= 10:
        raise ValueError("Give 1 to 10 place names.")
    request: dict[str, Any] = {"locale": str(arguments.get("locale") or "en"), "location_names": {"names": names}}
    if arguments.get("country_code"):
        request = {"locale": request["locale"], "country_code": str(arguments["country_code"]).upper(), "location_names": request["location_names"]}
    service = client.get_service("GeoTargetConstantService")
    try:
        response = service.suggest_geo_target_constants(request=request)
    except GoogleAdsException as exc:
        raise RuntimeError(google_ads_error_message(exc)) from exc
    locations = [
        {
            "query": s.search_term,
            "id": str(s.geo_target_constant.id),
            "name": s.geo_target_constant.canonical_name or s.geo_target_constant.name,
            "type": _text(s.geo_target_constant.target_type),
            "country_code": s.geo_target_constant.country_code,
            "reach": s.reach,
        }
        for s in response.geo_target_constant_suggestions
    ]
    return [TextContent(type="text", text=json.dumps({"locations": locations}))]
