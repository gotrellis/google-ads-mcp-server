"""Tool: manage_label_associations — put a label on, or take it off, a campaign, ad group, ad, keyword or the account.
Inputs as Google's own Ads MCP server (``labels.py``)."""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area
from ._engine import ItemChange

#: association_type -> (link resource, link path segment, parent field, parent path segment)
TYPES = {
    "CAMPAIGN": ("campaign_label", "campaignLabels", "campaign", "campaigns"),
    "AD_GROUP": ("ad_group_label", "adGroupLabels", "ad_group", "adGroups"),
    "AD_GROUP_CRITERION": ("ad_group_criterion_label", "adGroupCriterionLabels", "ad_group_criterion", "adGroupCriteria"),
    "AD": ("ad_group_ad_label", "adGroupAdLabels", "ad_group_ad", "adGroupAds"),
    "CUSTOMER": ("customer_label", "customerLabels", None, None),
}

#: association_type -> what the label is on, in words.
NOUNS = {"CAMPAIGN": "campaign", "AD_GROUP": "ad group", "AD_GROUP_CRITERION": "keyword", "AD": "ad"}

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {}  # puts labels on items and takes them off

TOOL = Tool(
    name="manage_label_associations",
    description=(
        "Labels on items, as Google's Ads MCP server: operation CREATE or REMOVE, association_type CAMPAIGN, AD_GROUP, "
        "AD (resource_id '{ad_group_id}~{ad_id}'), AD_GROUP_CRITERION (resource_id '{ad_group_id}~{criterion_id}') or CUSTOMER, resource_id, label_id; or "
        "association_resource_name for REMOVE." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["CREATE", "REMOVE"]},
            "association_type": {"type": "string", "enum": list(TYPES)},
            "resource_id": {"type": "string"},
            "label_id": {"type": "string"},
            "association_resource_name": {"type": "string"},
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "operation", "association_type"],
    },
)


def _resource_id(value: Any, kind: str) -> str:
    text = str(value or "").strip()
    parts = text.split("~")
    if not all(p.isdigit() for p in parts) or len(parts) != (2 if kind in ("AD_GROUP_CRITERION", "AD") else 1):
        raise ValueError("resource_id must be digits ('{ad_group_id}~{criterion_id}' for a keyword, '{ad_group_id}~{ad_id}' for an ad).")
    return text


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "").upper()
    kind = str(arguments.get("association_type") or "").upper()
    if kind not in TYPES or operation not in ("CREATE", "REMOVE"):
        raise ValueError("operation must be CREATE or REMOVE; association_type CAMPAIGN, AD_GROUP, AD, AD_GROUP_CRITERION or CUSTOMER.")
    resource, segment, parent_field, parent_segment = TYPES[kind]
    if operation == "REMOVE" and arguments.get("association_resource_name"):
        key = _area.resource_name(arguments["association_resource_name"], cid, segment)
        *ids, label = key.rsplit("/", 1)[-1].rsplit("~", 1)
        if bool(ids) == (kind == "CUSTOMER"):
            raise ValueError(f"'{key}' is not a {kind.lower().replace('_', ' ')} label link.")
        rid = cid if kind == "CUSTOMER" else _resource_id(ids[0], kind)
    else:
        label = _area.digits(arguments.get("label_id"), "label_id")
        rid = cid if kind == "CUSTOMER" else _resource_id(arguments.get("resource_id"), kind)
        key = f"customers/{cid}/{segment}/{label}" if kind == "CUSTOMER" else f"customers/{cid}/{segment}/{rid}~{label}"
    fields = {"label": f"customers/{cid}/labels/{label}"}
    if parent_field:
        fields = {parent_field: f"customers/{cid}/{parent_segment}/{rid}", **fields}
    # Named as a person knows them, not by their ids; an id when the name can't be read.
    found = _area.names(client, cid, list(fields.values()))
    where = _area.called(found, fields[parent_field], NOUNS[kind]) if parent_field else "the account"
    name = f"{_area.called(found, fields['label'], 'Label')} on {where}"
    if operation == "REMOVE":
        return _area.respond(client, arguments, cid, [ItemChange(resource=resource, key=key, operation="REMOVE", entity="Label link", name=name)])
    return _area.respond(client, arguments, cid, [ItemChange(resource=resource, key=key, operation="CREATE", fields=fields,
                                                             entity="Label link", name=name)])
