"""Tool modules exposed by the MCP server.

Each tool module exports ``TOOL`` (an ``mcp.types.Tool``) and
``call(client, arguments) -> list[TextContent]``. ``server.py`` wires them up
by listing them in ``TOOL_MODULES``. (Modules starting with ``_`` are shared
helpers, not tools.)

Nothing is imported here: the launch builders import the helpers (``_area``,
``_engine``, ``_media``), and ``create_campaign_structure`` imports the launch
builders, so importing every tool with the package would meet that cycle
half-built.
"""
