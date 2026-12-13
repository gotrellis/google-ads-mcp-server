"""Tool: audience_insights — who an account's market is (AudienceInsightsService.GenerateAudienceCompositionInsights).

Read-only. Chosen over the insights finder (which only lists attributes) because composition says how much more
likely a country's online audience is to be in each group than the average, so a seller sees who buys and what they like.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.types import TextContent, Tool

from . import _planning

MAX_PER_DIMENSION = 10
#: Words a person uses -> Google's dimension names.
DIMENSIONS = {
    "age": "AGE_RANGE",
    "gender": "GENDER",
    "parental_status": "PARENTAL_STATUS",
    "income": "INCOME_RANGE",
    "interests": "AFFINITY_USER_INTEREST",
    "in_market": "IN_MARKET_USER_INTEREST",
}
_DEMOGRAPHIC = ("age_range", "gender", "parental_status", "income_range")
_LABELS = {v: k for k, v in DIMENSIONS.items()}
# Google's household income bands are percentile ranks of the country: 90_UP is the top tenth.
_INCOME = {
    "INCOME_RANGE_0_50": "Lower 50% of household incomes",
    "INCOME_RANGE_50_60": "41-50% (middle)",
    "INCOME_RANGE_60_70": "31-40%",
    "INCOME_RANGE_70_80": "21-30%",
    "INCOME_RANGE_80_90": "11-20%",
    "INCOME_RANGE_90_UP": "Top 10% of household incomes",
}


def _word(enum_name: str) -> str:
    if enum_name in _INCOME:
        return _INCOME[enum_name]
    if enum_name.startswith("AGE_RANGE_"):
        age = enum_name[len("AGE_RANGE_") :]
        if age.endswith("_UP"):
            return age[:-3] + "+"
        if age.replace("_", "").isdigit():
            return age.replace("_", "-")
    return enum_name.replace("_", " ").capitalize()


TOOL = Tool(
    name="audience_insights",
    description=(
        "Google audience insights for one country: who is more likely than average to be online there, by `dimensions` "
        "(age, gender, parental_status, income, interests = what they like, in_market = what they are shopping for; "
        "default age, gender, interests, in_market). Each group has its share of the audience and an index: 100 is "
        "average, 150 means 1.5 times as likely as the average person. Top 10 per dimension, ranked by Google. "
        "`location` is a country's Google location id (find_locations). Read-only. Country level, not the seller's own "
        "customers: say so. Index is a ratio, not a count of people."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "customer_id": {
                "type": "string",
                "description": "Account id, digits, from list_accessible_customers.",
            },
            "dimensions": {
                "type": "array",
                "items": {"type": "string", "enum": list(DIMENSIONS)},
            },
            "location": {
                "type": "string",
                "description": "Country Google location id, e.g. 2840.",
            },
        },
        "required": ["customer_id", "location"],
    },
)


def _name(meta: Any) -> str:
    if meta.display_name:
        return meta.display_name
    for field in _DEMOGRAPHIC:
        value = getattr(meta.attribute, field, None)
        kind = getattr(value, "type_", None)
        if kind is not None and getattr(kind, "name", "") not in ("", "UNSPECIFIED"):
            return _word(kind.name)
    return "(unnamed)"


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    customer_id = str(arguments["customer_id"]).replace("-", "").strip()
    if arguments.get("location") in (None, ""):
        raise ValueError("Audience insights need a location: a country's Google location id (find_locations), e.g. 2840.")
    (location,) = _planning.location_resources([arguments.get("location")])
    words = [
        str(d).lower()
        for d in arguments.get("dimensions")
        or ["age", "gender", "interests", "in_market"]
    ]
    for word in words:
        if word not in DIMENSIONS:
            raise ValueError(f"dimensions must be from: {', '.join(DIMENSIONS)}.")
    request = {
        "customer_id": customer_id,
        "audience": {"country_locations": [{"geo_target_constant": location}]},
        "dimensions": [DIMENSIONS[w] for w in words],
    }
    service = client.get_service("AudienceInsightsService")
    response = _planning.with_retry(
        lambda: service.generate_audience_composition_insights(request=request)
    )
    sections = []
    for section in response.sections:
        attrs = list(section.top_attributes)
        sections.append(
            {
                "dimension": _LABELS.get(
                    section.dimension.name,
                    section.dimension.name.replace("_", " ").lower(),
                ),
                "groups": [
                    {
                        "name": _name(a.attribute_metadata),
                        "share_of_audience_pct": round(
                            a.metrics.audience_share * 100, 1
                        ),
                        "index": round(a.metrics.index),
                    }
                    for a in attrs[:MAX_PER_DIMENSION]
                ],
                **(
                    {"note": f"Top {MAX_PER_DIMENSION} of {len(attrs)} shown."}
                    if len(attrs) > MAX_PER_DIMENSION
                    else {}
                ),
            }
        )
    payload = {
        "settings": {
            "account": customer_id,
            "country": _planning.location_names(client, customer_id, [location])[0],
            "level": "country-wide online audience",
        },
        "sections": sections,
    }
    return [TextContent(type="text", text=json.dumps(payload))]
