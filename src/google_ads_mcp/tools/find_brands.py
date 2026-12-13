"""Tool: find_brands — Google's brand suggestions for a name prefix, to build brand lists (manage_shared_negative_lists)."""

from __future__ import annotations

from typing import Any

from google.ads.googleads.errors import GoogleAdsException
from mcp.types import TextContent, Tool

from ._errors import google_ads_error_message
from .find_locations import _text

TOOL = Tool(
    name="find_brands",
    description=(
        "Google's brand suggestions for `prefix` (the start of a brand name): each brand's id, name, url and state. Use the "
        "answer's brands (id and name) as `brands` when creating a brand list or adding to one with "
        "manage_shared_negative_lists. `selected_brands` (ids) narrows suggestions to related brands. Read-only."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "customer_id": {"type": "string", "description": "Account id, digits, from list_accessible_customers."},
            "prefix": {"type": "string", "description": "The start of a brand name."},
            "selected_brands": {"type": "array", "items": {"type": "string"}, "description": "Brand ids already picked."},
        },
        "required": ["customer_id", "prefix"],
    },
)


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    import json

    customer_id = str(arguments["customer_id"]).replace("-", "").strip()
    prefix = str(arguments.get("prefix") or "").strip()
    if not customer_id.isdigit() or not prefix:
        raise ValueError("Give customer_id (digits) and a brand name prefix.")
    request = {"customer_id": customer_id, "brand_prefix": prefix,
               "selected_brands": [str(b) for b in arguments.get("selected_brands") or []]}
    try:
        response = client.get_service("BrandSuggestionService").suggest_brands(request=request)
    except GoogleAdsException as exc:
        raise RuntimeError(google_ads_error_message(exc)) from exc
    brands = [{"id": str(b.entity_id), "name": b.display_name, "url": b.primary_url, "state": _text(b.status)}
              for b in response.brands]
    return [TextContent(type="text", text=json.dumps({"prefix": prefix, "brands": brands}))]
