"""Tool modules exposed by the MCP server.

Each tool module exports ``TOOL`` (an ``mcp.types.Tool``) and
``call(client, arguments) -> list[TextContent]``. ``server.py`` wires them up
by listing them in ``TOOL_MODULES``; they are imported here too so the package
surfaces every tool in one place. (``_errors`` is a shared helper, not a tool.)
"""

from . import (
    check_fields,
    create_campaign_structure,
    find_brands,
    find_locations,
    gaql_search,
    keyword_ideas,
    keyword_volumes,
    list_customers,
    list_media,
    manage_ad_groups,
    manage_ads,
    manage_asset_groups,
    manage_assets,
    manage_audiences,
    manage_budgets,
    manage_campaigns,
    manage_conversions,
    manage_customer_goals,
    manage_experiments,
    manage_keywords,
    manage_label_associations,
    manage_labels,
    manage_negative_keywords,
    manage_product_groups,
    manage_recommendations,
    manage_shared_negative_lists,
    manage_targeting,
    search,
)

__all__ = [
    "check_fields",
    "create_campaign_structure",
    "find_brands",
    "find_locations",
    "gaql_search",
    "keyword_ideas",
    "keyword_volumes",
    "list_customers",
    "list_media",
    "manage_ad_groups",
    "manage_ads",
    "manage_asset_groups",
    "manage_assets",
    "manage_audiences",
    "manage_budgets",
    "manage_campaigns",
    "manage_conversions",
    "manage_customer_goals",
    "manage_experiments",
    "manage_keywords",
    "manage_label_associations",
    "manage_labels",
    "manage_negative_keywords",
    "manage_product_groups",
    "manage_recommendations",
    "manage_shared_negative_lists",
    "manage_targeting",
    "search",
]
