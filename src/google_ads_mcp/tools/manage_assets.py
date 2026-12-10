"""Tool: manage_assets — sitelinks, callouts, structured snippets, images, logos and YouTube videos: added to or removed
from the account, a campaign, an ad group or a Performance Max asset group.

A new asset and its link are one all-or-nothing request (the link refers to the new asset by a temporary id). Removing
takes the link away; the asset itself stays in the account's asset library. Google's field type for an image or logo
follows its shape (``_media``), so nobody picks "square" or "landscape".
"""

from __future__ import annotations

import base64
import binascii
from typing import Any

from mcp.types import TextContent, Tool

from . import _area, _media
from ._engine import ItemChange

TEXT_KINDS = {"SITELINK": "SITELINK", "CALLOUT": "CALLOUT", "SNIPPET": "STRUCTURED_SNIPPET"}
MEDIA_KINDS = ("IMAGE", "LOGO", "VIDEO")
#: ASSET: an asset already in the account, linked to an asset group as any Google field type (headline, description...).
KINDS = (*TEXT_KINDS, *MEDIA_KINDS, "ASSET")
LEVELS = ("ACCOUNT", "CAMPAIGN", "AD_GROUP", "ASSET_GROUP")
#: Google's largest image file (5120 KB).
MAX_IMAGE_BYTES = 5_242_880
CHAT_ONLY = "A new image is attached in chat (image_upload_id); a skill uses an image already in the account (asset_id)."
_ASSET_READS = ["name", "image_asset.full_size.url", "image_asset.full_size.width_pixels",
                "image_asset.full_size.height_pixels", "youtube_video_asset.youtube_video_id",
                "youtube_video_asset.youtube_video_title"]

TOOL = Tool(
    name="manage_assets",
    description=(
        "Sitelinks, callouts, snippets, images, logos and YouTube videos. items: [{kind SITELINK/CALLOUT/SNIPPET/IMAGE/"
        "LOGO/VIDEO/ASSET, action ADD/REMOVE, level ACCOUNT/CAMPAIGN/AD_GROUP/ASSET_GROUP, campaign_id?, ad_group_id?, "
        "asset_group_id?, asset_id?, ...}]. ADD a new one: SITELINK link_text (<= 25), final_url, description1/2 (<= 35); "
        "CALLOUT callout_text (<= 25); SNIPPET header (Google's header, e.g. Brands, Styles) and values (3-10, each <= 25); "
        "IMAGE/LOGO an image the user attached in chat (PNG/JPEG <= 5120 KB; the shape decides square, landscape or "
        "portrait); VIDEO youtube_video_id (a YouTube link or id; the video must be Public or Unlisted). ADD with asset_id "
        "places an existing asset (find images and videos with list_media). Search campaigns and ad groups take images "
        "(<= 20 per campaign) and a campaign or account logo, never videos; Performance Max asset groups take images, logos "
        "and videos, and ASSET (asset_id + field_type, e.g. HEADLINE) for any other existing asset. ACCOUNT + IMAGE/VIDEO "
        "only adds it to the library. REMOVE (asset_id) unlinks it; an asset group must keep a landscape image, a square "
        "image and a logo, so replace one in the same call." + _area.PREVIEW_NOTE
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
                        "asset_group_id": {"type": "string"},
                        "asset_id": {"type": "string"},
                        "field_type": {"type": "string", "description": "ASSET only: Google's field type, e.g. HEADLINE."},
                        "name": {"type": "string", "description": "A new image's or video's name in the library."},
                        "image_base64": {"type": "string", "description": "A new image's file, base64; filled by the client."},
                        "image_filename": {"type": "string"},
                        "youtube_video_id": {"type": "string", "description": "A YouTube link or 11-character id."},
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
    if level == "ASSET_GROUP":
        group = _area.digits(item.get("asset_group_id"), "asset_group_id")
        name = f"customers/{cid}/assetGroups/{group}"
        return "asset_group_asset", {"asset_group": name}, f"assetGroupAssets/{group}~", (name, "asset group")
    return "customer_asset", {}, "customerAssets/", "the account"


class _Reads:
    """What one call reads about the account, once per item: a campaign's type, an existing asset's image or video."""

    def __init__(self, client: Any, cid: str):
        self.client, self.cid, self.seen = client, cid, {}

    def channel(self, campaign: str) -> str:
        if campaign not in self.seen:
            now = _area.current(self.client, self.cid, "campaign", campaign, ["advertising_channel_type"])
            self.seen[campaign] = str(now.get("advertising_channel_type") or "")
        return self.seen[campaign]

    def asset(self, asset: str) -> dict[str, Any]:
        if asset not in self.seen:
            now = _area.current(self.client, self.cid, "asset", asset, _ASSET_READS)
            if not now:
                raise ValueError(f"Asset {asset.rsplit('/', 1)[-1]} was not found in this account.")
            self.seen[asset] = now
        return self.seen[asset]


def _image_bytes(item: dict[str, Any]) -> bytes:
    raw = item.get("image_base64")
    try:
        data = base64.b64decode(str(raw), validate=True) if raw else b""
    except (binascii.Error, ValueError):
        data = b""
    if not data:
        raise ValueError(CHAT_ONLY)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"Google takes images up to 5120 KB; this one is {len(data) // 1024} KB.")
    return data


def _shape_word(width: int, height: int) -> str:
    ratio = width / height if height else 1
    return "square" if abs(ratio - 1) <= _media.RATIO_TOLERANCE else "landscape" if ratio > 1 else "portrait"


def _place(kind: str, level: str, item: dict[str, Any], cid: str, reads: _Reads) -> str:
    """Where an image or logo goes, in ``_media.SHAPES`` terms."""
    if level == "ASSET_GROUP":
        return "ASSET_GROUP"
    if level == "AD_GROUP":
        if kind == "LOGO":
            raise ValueError("A logo goes on the account or a campaign, not an ad group.")
        return "SEARCH"  # ponytail: ad groups of other types (Display, Demand Gen) come with those types
    if level == "CAMPAIGN":
        campaign = f"customers/{cid}/campaigns/{_area.digits(item.get('campaign_id'), 'campaign_id')}"
        if reads.channel(campaign) == "PERFORMANCE_MAX":
            if kind == "IMAGE":
                raise ValueError("Performance Max images go in an asset group (level ASSET_GROUP).")
            return "PMAX_CAMPAIGN"
    return "SEARCH"


def _media_item(cid: str, item: dict[str, Any], index: int, kind: str, action: str, level: str, reads: _Reads):
    """(new asset or None, link change or None, name parts, the card's media entry) for one image, logo or video."""
    new = None
    if action == "ADD" and not item.get("asset_id"):
        asset = f"customers/{cid}/assets/-{index + 1}"
        if kind == "VIDEO":
            video = _media.youtube_id(item.get("youtube_video_id"))
            name = str(item.get("name") or f"YouTube {video}")
            fields: dict[str, Any] = {"youtube_video_asset.youtube_video_id": video, **({"name": name} if item.get("name") else {})}
            info = {"youtube_video_asset.youtube_video_id": video}
        else:
            data = _image_bytes(item)
            size = _media.image_size(data)
            if size is None:
                raise ValueError("The image must be a PNG or JPEG.")
            name = str(item.get("name") or item.get("image_filename") or "image")
            fields = {"name": name, "image_asset.data": data}
            info = {"image_asset.full_size.width_pixels": size[0], "image_asset.full_size.height_pixels": size[1]}
        new = ItemChange(resource="asset", key=asset, operation="CREATE", fields=fields, temp_id=True, entity=kind.title(),
                         name=f'{kind.title()} "{name}"', write_only=["image_asset.data"],
                         labels={"image_asset.data": "", "name": "name", "youtube_video_asset.youtube_video_id": "YouTube video"})
        label: str | tuple[str, str] = f'{kind.title()} "{name}"'
    else:
        asset = f"customers/{cid}/assets/{_area.digits(item.get('asset_id'), 'asset_id')}"
        info = reads.asset(asset)
        video = info.get("youtube_video_asset.youtube_video_id")
        if (kind == "VIDEO") != bool(video):
            raise ValueError(f"Asset {asset.rsplit('/', 1)[-1]} is not {'a YouTube video' if kind == 'VIDEO' else 'an image'}.")
        name = str(info.get("youtube_video_asset.youtube_video_title") or info.get("name") or
                   (f"YouTube {video}" if video else f"asset {asset.rsplit('/', 1)[-1]}"))
        label = (asset, kind.title())
    entry = {"item_index": index, "kind": "VIDEO" if kind == "VIDEO" else "IMAGE", "name": name,
             "image_url": info.get("image_asset.full_size.url") or None if kind != "VIDEO" else None,
             "youtube_video_id": (info.get("youtube_video_asset.youtube_video_id") or None) if kind == "VIDEO" else None}
    if level == "ACCOUNT" and kind != "LOGO":
        if action == "REMOVE":
            raise ValueError("An image or video stays in the account library; remove it from a campaign or asset group instead.")
        if new is None:
            raise ValueError(f"Asset {asset.rsplit('/', 1)[-1]} is already in the account library.")
        new.name = f'{kind.title()} "{name}" in the account library'
        return new, None, None, entry
    if kind == "VIDEO":
        if level != "ASSET_GROUP":
            raise ValueError("Search campaigns can't use videos; add it to a Performance Max asset group or to the account "
                             "library (level ACCOUNT).")
        field_type, shape = "YOUTUBE_VIDEO", ""
    else:
        width = int(info.get("image_asset.full_size.width_pixels") or 0)
        height = int(info.get("image_asset.full_size.height_pixels") or 0)
        field_type = _media.field_type_for(kind, _place(kind, level, item, cid, reads), width, height)
        shape = f" ({_shape_word(width, height)})"
    link_resource, parent, segment, place = _parent(cid, item, level)
    where = " in " if level == "ASSET_GROUP" else " on "
    parts: _area.Parts = [label, shape, where, place]
    if action == "REMOVE":
        link = ItemChange(resource=link_resource, key=f"customers/{cid}/{segment}{asset.rsplit('/', 1)[-1]}~{field_type}",
                          operation="REMOVE", entity=f"{kind.title()} link", name=f"{kind.title()} link", reads=["status"])
    else:
        link = ItemChange(resource=link_resource, key=f"{asset}/link-{index}", operation="CREATE",
                          fields={**parent, "asset": asset, "field_type": field_type}, entity=f"{kind.title()} link",
                          name=f"{kind.title()} link", labels={"field_type": ""})
    return new, link, parts, entry


def _existing_in_group(cid: str, item: dict[str, Any], index: int, action: str) -> tuple[ItemChange, _area.Parts]:
    """Kind ASSET: an asset already in the account, linked to or unlinked from an asset group as ``field_type``."""
    group_id = _area.digits(item.get("asset_group_id"), "asset_group_id")
    group = f"customers/{cid}/assetGroups/{group_id}"
    asset_id = _area.digits(item.get("asset_id"), "asset_id")
    asset = f"customers/{cid}/assets/{asset_id}"
    field_type = str(item.get("field_type") or "").upper()
    if not field_type.replace("_", "").isalpha():
        raise ValueError("field_type must be Google's asset field type, e.g. HEADLINE.")
    if action == "REMOVE":
        change = ItemChange(resource="asset_group_asset", key=f"customers/{cid}/assetGroupAssets/{group_id}~{asset_id}~{field_type}",
                            operation="REMOVE", entity="Asset group asset", name=f"Asset {asset_id}", reads=["status"])
        return change, [(asset, "Asset"), f" ({field_type.lower()}) in ", (group, "asset group")]
    change = ItemChange(resource="asset_group_asset", key=f"{group}/new-{index}", operation="CREATE",
                        fields={"asset_group": group, "asset": asset, "field_type": field_type}, entity="Asset group asset",
                        name=f"Asset {asset_id}", labels={"field_type": ""})
    return change, [(asset, "Asset"), f" as {field_type.lower()} in ", (group, "asset group")]


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    reads = _Reads(client, cid)
    # Google's order: every new asset first, then links, then all asset-group links together (Google checks an asset
    # group's minimums only over consecutive asset-group operations).
    creates: list[ItemChange] = []
    links: list[ItemChange] = []
    group_links: list[ItemChange] = []
    pending: list[tuple[ItemChange, _area.Parts]] = []
    media: list[dict[str, Any]] = []
    for index, item in enumerate(_area.items_of(arguments)):
        kind, action, level = str(item.get("kind") or "").upper(), str(item.get("action") or "").upper(), str(item.get("level") or "").upper()
        if kind not in KINDS or action not in ("ADD", "REMOVE") or level not in LEVELS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}; action ADD or REMOVE; level {', '.join(LEVELS)}.")
        if kind == "ASSET":
            if level != "ASSET_GROUP":
                raise ValueError("kind ASSET (an existing asset by asset_id and field_type) is for asset groups (level ASSET_GROUP).")
            change, parts = _existing_in_group(cid, item, index, action)
            group_links.append(change)
            pending.append((change, parts))
            continue
        if kind in MEDIA_KINDS:
            new, link, parts, entry = _media_item(cid, item, index, kind, action, level, reads)
            media.append(entry)
            if new is not None:
                creates.append(new)
            if link is not None:
                (group_links if level == "ASSET_GROUP" else links).append(link)
                pending.append((link, parts))
                if new is not None:  # the new asset's line says where it goes too
                    pending.append((new, parts))
            continue
        if level == "ASSET_GROUP":
            raise ValueError("Sitelinks, callouts and snippets go on the account, a campaign or an ad group.")
        field_type = TEXT_KINDS[kind]
        link_resource, parent, segment, place = _parent(cid, item, level)
        if action == "REMOVE":
            asset = _area.digits(item.get("asset_id"), "asset_id")
            links.append(ItemChange(resource=link_resource, key=f"customers/{cid}/{segment}{asset}~{field_type}", operation="REMOVE",
                                    entity=f"{kind.title()} link", name=f"{kind.title()} {asset}", reads=["status"]))
            pending.append((links[-1], [(f"customers/{cid}/assets/{asset}", kind.title()), " on ", place]))
            continue
        if item.get("asset_id"):
            asset_name = f"customers/{cid}/assets/{_area.digits(item['asset_id'], 'asset_id')}"
            label: str | tuple[str, str] = (asset_name, kind.title())
        else:
            fields, label = _asset_fields(item, kind)
            asset_name = f"customers/{cid}/assets/-{index + 1}"
            creates.append(ItemChange(resource="asset", key=asset_name, operation="CREATE", fields=fields, temp_id=True,
                                      entity=kind.title(), name=label,
                                      labels={"final_urls": "landing page", "sitelink_asset.link_text": "sitelink text",
                                              "callout_asset.callout_text": "callout", "structured_snippet_asset.header": "header",
                                              "structured_snippet_asset.values": "values"}))
        links.append(ItemChange(resource=link_resource, key=f"{asset_name}/link", operation="CREATE",
                                fields={**parent, "asset": asset_name, "field_type": field_type}, entity=f"{kind.title()} link",
                                name=f"{kind.title()} link", labels={"field_type": ""}))
        pending.append((links[-1], [label, " on ", place]))
    _area.name_all(client, cid, pending)
    extra = {"media": media} if media else None
    return _area.respond(client, arguments, cid, [*creates, *links, *group_links], extra, atomic=True)
