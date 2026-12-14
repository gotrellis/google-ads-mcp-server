"""Tool: check_fields — Google's field rules, before a search.

Google refuses a ``search`` whose fields do not go with its FROM resource, and says so only after
the call. This reads the same rules from ``GoogleAdsFieldService`` (field metadata; no account, no
login customer) so the caller can check a field list first: whether each field can be selected with
the resource, whether it can be filtered or sorted, its type and its enum values.
"""

from __future__ import annotations

import json
from typing import Any

from google.ads.googleads.errors import GoogleAdsException
from mcp.types import TextContent, Tool

from . import _field_hints
from ._errors import google_ads_error_message

TOOL = Tool(
    name="check_fields",
    description=(
        "Check Google Ads fields before a search: give the FROM `resource` (e.g. 'campaign') and the "
        "`fields` you plan to select; returns which are compatible with the resource, filterable and "
        "sortable, their type and enum values, and any names Google does not know. Without `fields`, "
        "lists every field selectable with the resource. Needs no customer_id. Call it before a search with fields not "
        "yet used on that resource; when a search is still refused, its error names the incompatible field."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "resource": {"type": "string", "description": "The FROM resource, e.g. 'campaign', 'keyword_view'."},
            "fields": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Dotted field names you plan to select (e.g. 'metrics.clicks').",
            },
        },
        "required": ["resource"],
    },
)

_SELECT = "name, category, selectable, filterable, sortable, data_type, enum_values, selectable_with"


def _quoted(name: str) -> str:
    if not all(ch.isalnum() or ch in "._" for ch in name):
        raise ValueError(f"{name!r} is not a Google Ads field name.")
    return f"'{name}'"


def _enum_name(value: Any) -> Any:
    return getattr(value, "name", value)


def _compatible(name: str, info: Any, resource: str, selectable_with: set[str]) -> bool:
    # ponytail: checks each field against the resource only, not segment-against-segment; add when Q trips on it.
    if not info.selectable:
        return False
    if name == resource or name.startswith(f"{resource}."):
        return True
    return name in selectable_with or name.split(".", 1)[0] in selectable_with


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    resource = str(arguments["resource"]).strip()
    fields = [str(name).strip() for name in arguments.get("fields") or [] if name is not None and str(name).strip()]
    names = [resource, *dict.fromkeys(fields)]
    query = f"SELECT {_SELECT} WHERE name IN ({', '.join(_quoted(name) for name in names)})"
    service = client.get_service("GoogleAdsFieldService")
    try:
        found = {info.name: info for info in service.search_google_ads_fields(query=query)}
    except GoogleAdsException as exc:
        raise RuntimeError(google_ads_error_message(exc)) from exc

    resource_info = found.get(resource)
    if resource_info is None or _enum_name(resource_info.category) != "RESOURCE":
        try:
            near = _field_hints.closest(resource, _field_hints.resources(client))
        except Exception:  # a hint is a nicety
            near = []
        offer = ", ".join(f"'{name}'" for name in near) or "'campaign' or 'ad_group'"
        raise ValueError(f"Unknown resource {resource!r}. Closest real resources: {offer}.")
    selectable_with = set(resource_info.selectable_with)
    if not fields:
        payload: dict[str, Any] = {"resource": resource, "selectable_with": sorted(selectable_with)}
        return [TextContent(type="text", text=json.dumps(payload))]

    checked = [
        {
            "name": name,
            "compatible": _compatible(name, found[name], resource, selectable_with),
            "selectable": found[name].selectable,
            "filterable": found[name].filterable,
            "sortable": found[name].sortable,
            "data_type": _enum_name(found[name].data_type),
            "enum_values": list(found[name].enum_values),
        }
        for name in dict.fromkeys(fields)
        if name in found
    ]
    unknown = [name for name in dict.fromkeys(fields) if name not in found]
    payload = {"resource": resource, "fields": checked, "unknown": unknown}
    return [TextContent(type="text", text=json.dumps(payload))]
