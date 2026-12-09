"""Tool: manage_assets — sitelinks, callouts and structured snippets on the account, a campaign or an ad group.

A new asset and its link are one all-or-nothing request (the link refers to the new asset by a temporary id).
Removing takes the link away; the asset itself stays in the account's asset library.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area
from ._engine import ItemChange

KINDS = {"SITELINK": "SITELINK", "CALLOUT": "CALLOUT", "SNIPPET": "STRUCTURED_SNIPPET"}
LEVELS = ("ACCOUNT", "CAMPAIGN", "AD_GROUP")

TOOL = Tool(
    name="manage_assets",
    description=(
        "Sitelinks, callouts and structured snippets. items: [{kind SITELINK/CALLOUT/SNIPPET, action ADD/REMOVE, level "
        "ACCOUNT/CAMPAIGN/AD_GROUP, campaign_id?, ad_group_id?, asset_id?, ...}]. ADD a new one: SITELINK link_text (<= 25), "
        "final_url, description1/2 (<= 35); CALLOUT callout_text (<= 25); SNIPPET header (Google's header, e.g. Brands, "
        "Styles) and values (3-10, each <= 25). ADD with asset_id links an existing asset. REMOVE (asset_id) unlinks it."
        + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": list(KINDS)},
                        "action": {"type": "string", "enum": ["ADD", "REMOVE"]},
                        "level": {"type": "string", "enum": list(LEVELS)},
                        "campaign_id": {"type": "string"},
                        "ad_group_id": {"type": "string"},
                        "asset_id": {"type": "string"},
                        "link_text": {"type": "string"},
                        "final_url": {"type": "string"},
                        "description1": {"type": "string"},
                        "description2": {"type": "string"},
                        "callout_text": {"type": "string"},
                        "header": {"type": "string"},
                        "values": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["kind", "action", "level"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _text(item: dict[str, Any], key: str, limit: int, required: bool = True) -> str | None:
    text = str(item.get(key) or "").strip()
    if not text:
        if required:
            raise ValueError(f"{key} is required.")
        return None
    if len(text) > limit:
        raise ValueError(f"{key} is over {limit} characters.")
    return text


def _asset_fields(item: dict[str, Any], kind: str) -> tuple[dict[str, Any], str]:
    if kind == "SITELINK":
        url = str(item.get("final_url") or "").strip()
        text = _text(item, "link_text", 25)
        if not url.startswith(("http://", "https://")):
            raise ValueError("A sitelink needs final_url (https://...).")
        fields: dict[str, Any] = {"sitelink_asset.link_text": text, "final_urls": [url]}
        for key in ("description1", "description2"):
            value = _text(item, key, 35, required=False)
            if value:
                fields[f"sitelink_asset.{key}"] = value
        return fields, text
    if kind == "CALLOUT":
        text = _text(item, "callout_text", 25)
        return {"callout_asset.callout_text": text}, text
    header = _text(item, "header", 25)
    values = [str(v).strip() for v in item.get("values") or [] if str(v).strip()]
    if not 3 <= len(values) <= 10 or any(len(v) > 25 for v in values):
        raise ValueError("A snippet needs 3 to 10 values, each up to 25 characters.")
    return {"structured_snippet_asset.header": header, "structured_snippet_asset.values": values}, f"{header}: {', '.join(values)}"


def _parent(cid: str, item: dict[str, Any], level: str) -> tuple[str, dict[str, Any], str, str | tuple[str, str]]:
    """(link resource, parent fields, link path segment with parent id, the place as a name part)"""
    if level == "CAMPAIGN":
        campaign = _area.digits(item.get("campaign_id"), "campaign_id")
        return "campaign_asset", {"campaign": f"customers/{cid}/campaigns/{campaign}"}, f"campaignAssets/{campaign}~", (f"customers/{cid}/campaigns/{campaign}", "campaign")
    if level == "AD_GROUP":
        ad_group = _area.digits(item.get("ad_group_id"), "ad_group_id")
        return "ad_group_asset", {"ad_group": f"customers/{cid}/adGroups/{ad_group}"}, f"adGroupAssets/{ad_group}~", (f"customers/{cid}/adGroups/{ad_group}", "ad group")
    return "customer_asset", {}, "customerAssets/", "the account"


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    changes: list[ItemChange] = []
    pending: list[tuple[ItemChange, _area.Parts]] = []
    for index, item in enumerate(_area.items_of(arguments)):
        kind, action, level = str(item.get("kind") or "").upper(), str(item.get("action") or "").upper(), str(item.get("level") or "").upper()
        if kind not in KINDS or action not in ("ADD", "REMOVE") or level not in LEVELS:
            raise ValueError("kind must be SITELINK, CALLOUT or SNIPPET; action ADD or REMOVE; level ACCOUNT, CAMPAIGN or AD_GROUP.")
        field_type = KINDS[kind]
        link_resource, parent, segment, place = _parent(cid, item, level)
        if action == "REMOVE":
            asset = _area.digits(item.get("asset_id"), "asset_id")
            changes.append(ItemChange(resource=link_resource, key=f"customers/{cid}/{segment}{asset}~{field_type}", operation="REMOVE",
                                      entity=f"{kind.title()} link", name=f"{kind.title()} {asset}", reads=["status"]))
            pending.append((changes[-1], [(f"customers/{cid}/assets/{asset}", kind.title()), " on ", place]))
            continue
        if item.get("asset_id"):
            asset_name = f"customers/{cid}/assets/{_area.digits(item['asset_id'], 'asset_id')}"
            label: str | tuple[str, str] = (asset_name, kind.title())
        else:
            fields, label = _asset_fields(item, kind)
            asset_name = f"customers/{cid}/assets/-{index + 1}"
            changes.append(ItemChange(resource="asset", key=asset_name, operation="CREATE", fields=fields, temp_id=True,
                                      entity=kind.title(), name=label,
                                      labels={"final_urls": "landing page", "sitelink_asset.link_text": "sitelink text",
                                              "callout_asset.callout_text": "callout", "structured_snippet_asset.header": "header",
                                              "structured_snippet_asset.values": "values"}))
        changes.append(ItemChange(resource=link_resource, key=f"{asset_name}/link", operation="CREATE",
                                  fields={**parent, "asset": asset_name, "field_type": field_type}, entity=f"{kind.title()} link",
                                  name=f"{kind.title()} link", labels={"field_type": ""}))
        pending.append((changes[-1], [label, " on ", place]))
    _area.name_all(client, cid, pending)
    return _area.respond(client, arguments, cid, changes, atomic=True)
