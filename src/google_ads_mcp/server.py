"""Google Ads MCP server — stdio transport.

Hosts an ``mcp.server.Server`` over stdio. The parent process
(clio-idx) spawns this binary as a subprocess and communicates over the
MCP protocol on stdin/stdout — that's why all logging goes to stderr.

Tool registration is centralized here so adding a new tool only requires:

1. Drop a module in ``tools/`` exporting ``TOOL`` (an ``mcp.types.Tool``)
   and ``call(client, arguments) -> list[TextContent]``.
2. Add it to ``TOOL_MODULES`` below.

The single ``GoogleAdsClient`` instance is built lazily on the first tool
call. Build errors surface as a tool-call error rather than a startup
crash so the parent can still see ``list_tools`` succeed (which the LLM
needs to know what's available).
"""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, ListToolsResult, TextContent

from .client import build_client
from .config import load_config
from .instructions import INSTRUCTIONS
from .tools import (
    check_fields,
    create_campaign_structure,
    find_brands,
    find_locations,
    gaql_search,
    audience_insights,
    keyword_forecast,
    keyword_ideas,
    keyword_volumes,
    list_invoices,
    list_customers,
    list_media,
    manage_account,
    manage_ad_groups,
    manage_ads,
    manage_asset_groups,
    manage_assets,
    manage_audiences,
    manage_bid_strategies,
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

# stderr-only — stdout is the MCP transport, polluting it breaks the protocol.
logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="[%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("google_ads_mcp")
# At INFO the google-ads library logs a refused request whole, which for an image is its bytes: WARNING logs one line.
logging.getLogger("google.ads.googleads.client").setLevel(logging.WARNING)


SERVER_NAME = "google-ads-mcp"
SERVER_VERSION = "0.1.0"

TOOL_MODULES = [
    # Reads
    list_customers,
    search,
    gaql_search,
    check_fields,
    keyword_ideas,
    keyword_volumes,
    keyword_forecast,
    audience_insights,
    list_invoices,
    find_locations,
    find_brands,
    list_media,
    # Writes — area tools on the shared engine (preview, confirm, verify)
    manage_campaigns,
    manage_budgets,
    manage_account,
    manage_ad_groups,
    manage_ads,
    manage_keywords,
    manage_negative_keywords,
    manage_shared_negative_lists,
    manage_targeting,
    manage_recommendations,
    manage_asset_groups,
    manage_product_groups,
    manage_assets,
    manage_experiments,
    manage_labels,
    manage_label_associations,
    manage_audiences,
    manage_customer_goals,
    manage_conversions,
    manage_bid_strategies,
    # Launching — a whole campaign tree in one all-or-nothing request
    create_campaign_structure,
]


#: Tools that report money and need the account's currency, which only the account map knows.
_CURRENCY_TOOLS = (keyword_ideas, keyword_volumes, keyword_forecast, create_campaign_structure)


def _build_dispatch():
    """The tool dispatcher, with its lazily built config and per-manager clients."""
    state: dict[str, Any] = {"config": None, "clients": {}}

    def _config():
        if state["config"] is None:
            state["config"] = load_config()
        return state["config"]

    def _get_client(arguments: dict[str, Any]):
        """The client for the account a call names.

        With an account map (``GOOGLE_ADS_ACCOUNTS``) the call's ``customer_id`` must be one of the
        connection's accounts, and its manager id is looked up there; one client is kept per manager
        id. Without a map (a connection made before accounts were chosen) the env login is used.
        """
        config = _config()
        login: Any = config.login_customer_id
        if config.accounts is not None and "customer_id" in arguments:
            customer_id = str(arguments.get("customer_id") or "").replace("-", "").strip()
            entry = config.accounts.get(customer_id)
            if entry is None:
                raise ValueError(
                    f"{customer_id or '(none)'} is not one of this connection's Google Ads accounts. "
                    "Call list_accessible_customers for the accounts it can use."
                )
            login = entry.login_customer_id
        key = login or ""
        if key not in state["clients"]:
            state["clients"][key] = build_client(config, login)
        return state["clients"][key]

    def _dispatch(name: str, arguments: dict[str, Any]) -> list[TextContent]:
        # Dispatch by tool name — keep this body small; per-tool logic lives in
        # the tool module's ``call`` so each tool stays independently testable.
        # Failures raise; ``on_call_tool`` below turns them into an error
        # result. Config errors raise too: their message is already actionable,
        # and list_tools still succeeds because the client is built lazily
        # (not during listing).
        for mod in TOOL_MODULES:
            if mod.TOOL.name == name:
                if mod is list_customers and _config().accounts is not None:
                    return list_customers.from_account_map(_config().accounts)
                client = _get_client(arguments)
                accounts = _config().accounts
                if (mod in _CURRENCY_TOOLS or mod.TOOL.name.startswith("manage_")) and accounts is not None:
                    customer_id = str(arguments.get("customer_id") or "").replace("-", "").strip()
                    entry = accounts.get(customer_id)
                    arguments = {**arguments, "_account_currency": entry.currency_code if entry else ""}
                return mod.call(client, arguments)
        raise ValueError(f"Unknown tool: {name!r}")

    return _dispatch


def _build_server() -> Server:
    # Lazy client — first tool call builds it. Lets list_tools succeed even
    # if env-var config is bad, so the LLM gets a clear "Google Ads tools
    # are available" signal before any auth issue surfaces.
    _dispatch = _build_dispatch()

    async def on_list_tools(ctx: Any, params: Any) -> ListToolsResult:
        return ListToolsResult(tools=[mod.TOOL for mod in TOOL_MODULES])

    async def on_call_tool(ctx: Any, params: Any) -> CallToolResult:
        # A failure MUST come back as isError=True carrying the message: that
        # is how the parent (clio-idx) tells a failed call from a successful
        # one. Returning a {"error": ...} payload with isError unset would be
        # read as a *success*, so e.g. a failed search would silently parse as
        # one junk row.
        #
        # Under mcp 1.x the SDK did this conversion itself, wrapping whatever
        # the handler raised. 2.x does not: an exception that escapes here
        # becomes a JSON-RPC INTERNAL_ERROR whose message is deliberately
        # replaced with a generic string so handler internals never reach the
        # wire — which would strip exactly the detail the parent surfaces to
        # the model. So catch and convert explicitly.
        try:
            return CallToolResult(content=_dispatch(params.name, params.arguments or {}))
        except Exception as exc:
            logger.exception("tool %s failed", params.name)
            # Some exceptions stringify empty (a bare KeyError()), and a blank
            # error message tells the model nothing.
            text = str(exc) or type(exc).__name__
            return CallToolResult(content=[TextContent(type="text", text=text)], isError=True)

    return Server(
        SERVER_NAME,
        version=SERVER_VERSION,
        instructions=INSTRUCTIONS,
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )


async def _serve() -> None:
    server = _build_server()
    async with stdio_server() as (read_stream, write_stream):
        # Capabilities are derived from the handlers actually registered rather
        # than hand-built, so the server can never advertise something it has
        # no handler for.
        await server.run(read_stream, write_stream, server.create_initialization_options())


def run() -> None:
    """Entry point declared in ``pyproject.toml``'s ``[project.scripts]``."""
    asyncio.run(_serve())


if __name__ == "__main__":
    run()
