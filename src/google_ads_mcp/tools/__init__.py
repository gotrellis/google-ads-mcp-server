"""Tool modules exposed by the MCP server.

Each tool module exports ``TOOL`` (an ``mcp.types.Tool``) and
``call(client, arguments) -> list[TextContent]``. ``server.py`` wires them up
by listing them in ``TOOL_MODULES``; they are imported here too so the package
surfaces every tool in one place. (``_errors`` is a shared helper, not a tool.)
"""

from . import (
    add_negative_keyword,
    apply_campaign_label,
    check_fields,
    create_label,
    find_locations,
    gaql_search,
    keyword_ideas,
    keyword_volumes,
    list_customers,
    manage_ad_groups,
    manage_ads,
    manage_budgets,
    manage_campaigns,
    manage_keywords,
    manage_negative_keywords,
    manage_recommendations,
    manage_shared_negative_lists,
    manage_targeting,
    remove_campaign_label,
    remove_negative_keyword,
    search,
    set_campaign_bidding_strategy,
    set_campaign_status,
    update_ad_group,
    update_ad_group_ad,
    update_ad_group_criterion,
    update_campaign,
    update_campaign_budget,
)

__all__ = [
    "add_negative_keyword",
    "apply_campaign_label",
    "check_fields",
    "create_label",
    "find_locations",
    "gaql_search",
    "keyword_ideas",
    "keyword_volumes",
    "list_customers",
    "manage_ad_groups",
    "manage_ads",
    "manage_budgets",
    "manage_campaigns",
    "manage_keywords",
    "manage_negative_keywords",
    "manage_recommendations",
    "manage_shared_negative_lists",
    "manage_targeting",
    "remove_campaign_label",
    "remove_negative_keyword",
    "search",
    "set_campaign_bidding_strategy",
    "set_campaign_status",
    "update_ad_group",
    "update_ad_group_ad",
    "update_ad_group_criterion",
    "update_campaign",
    "update_campaign_budget",
]
