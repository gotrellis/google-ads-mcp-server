"""Tool: list_media — the account's images and YouTube videos, or the ones placed on a campaign (with its asset groups'),
an ad group or an asset group.

Read-only. The answer is what Qore draws as tiles, so it carries each image's link and size and each video's YouTube id.
"""

from __future__ import annotations

import itertools
import json
from typing import Any

from mcp.types import TextContent, Tool

from . import _area, _engine, _planning
from ._media import SHAPE_WORDS, shape_name

MAX_LIMIT = 50
DEFAULT_LIMIT = 24
COUNT_CAP = 10000  # most assets counted per read; past it the answer says "at least"
TYPES = {"IMAGE": ("IMAGE",), "VIDEO": ("YOUTUBE_VIDEO",), "": ("IMAGE", "YOUTUBE_VIDEO")}
_FIELDS = ("asset.id, asset.name, asset.type, asset.image_asset.full_size.url, asset.image_asset.full_size.width_pixels, "
           "asset.image_asset.full_size.height_pixels, asset.youtube_video_asset.youtube_video_id, "
           "asset.youtube_video_asset.youtube_video_title")

TOOL = Tool(
    name="list_media",
    description=(
        "The account's images and YouTube videos (its asset library), or with campaign_id (including its Performance Max "
        "asset groups) / ad_group_id / asset_group_id the ones placed there (placed_as says square image, logo, video...; status says whether Google lets it serve: eligible, "
        "pending (asset under review), not eligible (asset disapproved)... Google reviews an asset after it is linked, so "
        "check status before saying it is live). Each image says its shape (square 1:1, landscape "
        "1.91:1, portrait 4:5, wide logo 4:1, or other: Google takes no ad image of that shape, so never pick one). counts "
        "totals every image by shape and every video, each once however often it is placed, so one call answers \"what do we have\" (counts.at_least true means the library, or the place asked about, holds over 10,000 and the totals are a floor: say \"at least\"). kind IMAGE or VIDEO "
        "narrows it. Up to 50 per call (limit, default 24); has_more says there are more: narrow by kind or place. "
        "Read-only. Use an asset_id from here to place an existing image or video with manage_assets."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "customer_id": {"type": "string", "description": "Account id, digits, from list_accessible_customers."},
            "kind": {"type": "string", "enum": ["IMAGE", "VIDEO"]},
            "campaign_id": {"type": "string"},
            "ad_group_id": {"type": "string"},
            "asset_group_id": {"type": "string"},
            "limit": {"type": "integer", "description": "At most 50; default 24."},
        },
        "required": ["customer_id"],
    },
)


def _tile(row: Any, placed: str | None) -> dict[str, Any]:
    asset = row.asset
    video = _engine._get(asset, "youtube_video_asset.youtube_video_id") or None
    title = _engine._get(asset, "youtube_video_asset.youtube_video_title") or None
    tile = {
        "asset_id": str(asset.id),
        "kind": "VIDEO" if video else "IMAGE",
        "name": title or _engine._get(asset, "name") or "",
        "image_url": None if video else _engine._get(asset, "image_asset.full_size.url") or None,
        "width": None if video else _engine._get(asset, "image_asset.full_size.width_pixels") or None,
        "height": None if video else _engine._get(asset, "image_asset.full_size.height_pixels") or None,
        "youtube_video_id": video,
        "youtube_title": title,
    }
    if not video:
        tile["shape"] = shape_name(tile["width"], tile["height"]) if tile["width"] and tile["height"] else None
    if placed:
        link = getattr(row, placed, None)
        field_type = _engine._get(link, "field_type") if link is not None else None
        status = _engine._get(link, "primary_status") if link is not None else None
        reasons = (_engine._get(link, "primary_status_reasons") or []) if link is not None else []
        if status:
            # Google approves or disapproves a placed asset after it is linked: "eligible", "pending (asset under
            # review)", "not eligible (asset disapproved)".
            words = ", ".join(str(r).lower().replace("_", " ") for r in reasons)
            tile["status"] = str(status).lower().replace("_", " ") + (f" ({words})" if words else "")
        tile["placed_as"] = SHAPE_WORDS.get(str(field_type), str(field_type or "").lower().replace("_", " "))
    return tile


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    kind = str(arguments.get("kind") or "").upper()
    if kind not in TYPES:
        raise ValueError("kind must be IMAGE or VIDEO.")
    try:
        limit = max(1, min(int(arguments.get("limit") or DEFAULT_LIMIT), MAX_LIMIT))
    except (TypeError, ValueError):
        limit = DEFAULT_LIMIT
    types = f"asset.type IN ({', '.join(repr(t) for t in TYPES[kind])})"
    # (where the media is read from: the library or a placement, the placement's filter)
    if arguments.get("asset_group_id"):
        group = f"customers/{cid}/assetGroups/{_area.digits(arguments['asset_group_id'], 'asset_group_id')}"
        sources = [("asset_group_asset", f"asset_group_asset.asset_group = '{group}'")]
    elif arguments.get("ad_group_id"):
        ad_group = f"customers/{cid}/adGroups/{_area.digits(arguments['ad_group_id'], 'ad_group_id')}"
        sources = [("ad_group_asset", f"ad_group_asset.ad_group = '{ad_group}'")]
    elif arguments.get("campaign_id"):
        campaign = f"customers/{cid}/campaigns/{_area.digits(arguments['campaign_id'], 'campaign_id')}"
        # A Performance Max campaign's images sit in its asset groups; its logos may sit on the campaign.
        sources = [("campaign_asset", f"campaign_asset.campaign = '{campaign}'"),
                   ("asset_group_asset", f"asset_group.campaign = '{campaign}'")]
    else:
        sources = [("asset", "")]
    service = client.get_service("GoogleAdsService")
    rows: list[tuple[Any, str | None]] = []
    counted: dict[str, Any] = {}  # asset id -> row: an image on the campaign and in 3 asset groups is one image
    at_least = full = False
    for source, place in sources:
        placed = None if source == "asset" else source
        where = " AND ".join([types, *([place, f"{source}.status != 'REMOVED'"] if placed else [])])
        select = _FIELDS + (f", {placed}.field_type, {placed}.primary_status, {placed}.primary_status_reasons" if placed else "")
        # ponytail: no paging token (search pages are fixed by Google); LIMIT + has_more, narrow by kind or place instead
        query = f"SELECT {select} FROM {source} WHERE {where} ORDER BY asset.id DESC LIMIT {limit + 1}"
        page = [(row, placed) for row in _planning.with_retry(lambda q=query: service.search(customer_id=cid, query=q))]
        full = full or len(page) > limit
        rows += page
        # Every match, a few small fields each, so the answer can count what the page does not show.
        # The search pager walks every page; islice stops it at the cap (one extra row tells us the cap was hit).
        count_query = (f"SELECT asset.id, asset.type, asset.image_asset.full_size.width_pixels, asset.image_asset.full_size.height_pixels "
                       f"FROM {source} WHERE {where}")
        found = list(itertools.islice(
            _planning.with_retry(lambda q=count_query: service.search(customer_id=cid, query=q)), COUNT_CAP + 1))
        at_least = at_least or len(found) > COUNT_CAP
        for row in found[:COUNT_CAP]:
            counted.setdefault(str(row.asset.id), row)
    if len(sources) > 1:  # each read is newest first already; merged, they are again
        rows.sort(key=lambda pair: int(pair[0].asset.id), reverse=True)
    tiles: dict[str, dict[str, Any]] = {}  # one tile per asset, saying every way it is placed
    for row, placed in rows:
        tile = _tile(row, placed)
        first = tiles.setdefault(tile["asset_id"], tile)
        if first is not tile and tile.get("placed_as") and tile["placed_as"] not in first["placed_as"].split(", "):
            first["placed_as"] += ", " + tile["placed_as"]
    images: dict[str, int] = {}
    videos = 0
    for row in counted.values():
        if _engine._get(row.asset, "type_") == "YOUTUBE_VIDEO":
            videos += 1
            continue
        shape = shape_name(_engine._get(row.asset, "image_asset.full_size.width_pixels") or 0,
                           _engine._get(row.asset, "image_asset.full_size.height_pixels") or 0)
        images[shape] = images.get(shape, 0) + 1
    answer = {"customer_id": cid, "assets": list(tiles.values())[:limit], "has_more": full or len(tiles) > limit,
              "counts": {"images": images, "videos": videos}}
    if at_least:
        answer["counts"]["at_least"] = True  # the library or place holds more than the cap: these totals are a floor
    return [TextContent(type="text", text=json.dumps(answer))]
