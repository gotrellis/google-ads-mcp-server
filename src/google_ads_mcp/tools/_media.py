"""What images and videos share across the asset tools: an image's size from its header, the Google field type its
shape takes at a place, and a YouTube id from a link. Not a tool."""

from __future__ import annotations

import base64
import binascii
import re
import struct
from urllib.parse import parse_qs, urlsplit

#: How far an image's width/height may be from a shape's ratio and still count as that shape.
RATIO_TOLERANCE = 0.02

#: (place, kind) -> [(ratio, shape as people write it, Google field type, minimum width, minimum height)].
SHAPES: dict[tuple[str, str], list[tuple[float, str, str, int, int]]] = {
    ("SEARCH", "IMAGE"): [
        (1.0, "1:1", "AD_IMAGE", 300, 300),
        (1.91, "1.91:1", "AD_IMAGE", 600, 314),
    ],
    ("SEARCH", "LOGO"): [(1.0, "1:1", "BUSINESS_LOGO", 128, 128)],
    ("ASSET_GROUP", "IMAGE"): [
        (1.91, "1.91:1", "MARKETING_IMAGE", 600, 314),
        (1.0, "1:1", "SQUARE_MARKETING_IMAGE", 300, 300),
        (0.8, "4:5", "PORTRAIT_MARKETING_IMAGE", 480, 600),
    ],
    # Demand Gen only: a Performance Max asset group does not take 9:16, so manage_assets never reaches this place.
    ("DEMAND_GEN", "IMAGE"): [(0.5625, "9:16", "TALL_PORTRAIT_MARKETING_IMAGE", 600, 1067)],
    ("ASSET_GROUP", "LOGO"): [
        (1.0, "1:1", "LOGO", 128, 128),
        (4.0, "4:1", "LANDSCAPE_LOGO", 512, 128),
    ],
    ("PMAX_CAMPAIGN", "LOGO"): [
        (1.0, "1:1", "LOGO", 128, 128),
        (4.0, "4:1", "LANDSCAPE_LOGO", 512, 128),
    ],
}

#: What a person calls each field type on a card.
SHAPE_WORDS = {
    "MARKETING_IMAGE": "landscape image",
    "SQUARE_MARKETING_IMAGE": "square image",
    "PORTRAIT_MARKETING_IMAGE": "portrait image",
    "TALL_PORTRAIT_MARKETING_IMAGE": "vertical image",
    "LOGO": "logo",
    "LANDSCAPE_LOGO": "landscape logo",
    "BUSINESS_LOGO": "logo",
    "AD_IMAGE": "image",
    "YOUTUBE_VIDEO": "video",
}

_YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
_JPEG_FRAMES = {
    0xC0,
    0xC1,
    0xC2,
    0xC3,
    0xC5,
    0xC6,
    0xC7,
    0xC9,
    0xCA,
    0xCB,
    0xCD,
    0xCE,
    0xCF,
}


#: Google's largest image file (5120 KB).
MAX_IMAGE_BYTES = 5_242_880
#: Images one Search campaign takes (campaign-level AD_IMAGE links).
MAX_SEARCH_IMAGES = 20
CHAT_ONLY = "A new image is attached in chat (image_upload_id); a skill uses an image already in the account (asset_id)."


def image_bytes(item: dict) -> bytes:
    """The decoded ``image_base64`` of an item; refuses a missing, undecodable or over-large file (never quotes it)."""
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


def image_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) from a PNG or JPEG header; None for anything else or a header cut short."""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24 and data[12:16] == b"IHDR":
        return struct.unpack(">II", data[16:24])
    if not data.startswith(b"\xff\xd8"):
        return None
    at = 2
    while at + 4 <= len(data):
        if data[at] != 0xFF:
            return None
        marker = data[at + 1]
        length = struct.unpack(">H", data[at + 2 : at + 4])[0]
        if marker in _JPEG_FRAMES:
            if at + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[at + 5 : at + 9])
            return width, height
        at += 2 + length
    return None


#: An image's shape as people name it, for picking one Google takes (sizes are checked when it is placed).
NAMED_SHAPES = ((1.0, "square 1:1"), (1.91, "landscape 1.91:1"), (0.8, "portrait 4:5"), (4.0, "wide logo 4:1"),
                (0.5625, "vertical 9:16"))
OTHER_SHAPE = "other (not usable in ads)"


def shape_name(width: int, height: int) -> str:
    """``square 1:1``, ``landscape 1.91:1``, ``portrait 4:5``, ``wide logo 4:1``, or that Google takes no ad image of it."""
    ratio = width / height if width and height else 0
    return next((name for target, name in NAMED_SHAPES if abs(ratio - target) <= target * RATIO_TOLERANCE), OTHER_SHAPE)


def field_type_for(kind: str, place: str, width: int, height: int, *, minimum: bool = True) -> str:
    """Google's field type for an image of this size at this place; refuses a shape or size Google does not take.
    ``minimum=False`` (a link being removed or paused) skips the size check: an image placed before today's minimums
    can still be taken out."""
    shapes = SHAPES.get((place, kind))
    if not shapes:
        raise ValueError(f"A {kind.lower()} cannot go there.")
    ratio = width / height if height else 0
    for target, shape, field_type, min_width, min_height in shapes:
        if abs(ratio - target) <= target * RATIO_TOLERANCE:
            if minimum and (width < min_width or height < min_height):
                raise ValueError(
                    f"A {shape} {SHAPE_WORDS[field_type]} must be at least {min_width}×{min_height}; this one is "
                    f"{width}×{height}."
                )
            return field_type
    accepted = ", ".join(f"{shape} (at least {w}×{h})" for _, shape, _, w, h in shapes)
    raise ValueError(f"This {kind.lower()} is {width}×{height}; Google takes {accepted} here.")


def check_field_type(field_type: str, width: int, height: int) -> None:
    """Refuses an image whose shape or size Google does not take for this field type (any place); names what it found."""
    wanted = {(r, s, w, h) for shapes in SHAPES.values() for r, s, ft, w, h in shapes if ft == field_type}
    if not wanted:
        raise ValueError(f"{field_type} is not an image field type.")
    ratio = width / height if height else 0
    for target, shape, min_width, min_height in sorted(wanted):
        if abs(ratio - target) <= target * RATIO_TOLERANCE:
            if width < min_width or height < min_height:
                raise ValueError(f"A {shape} {SHAPE_WORDS[field_type]} must be at least {min_width}×{min_height}; this one is "
                                 f"{width}×{height}.")
            return
    accepted = " or ".join(shape for _, shape, _, _ in sorted(wanted))
    raise ValueError(f"A {SHAPE_WORDS[field_type]} must be {accepted}; this image is {width}×{height} ({shape_name(width, height)}).")


def youtube_id(value: str) -> str:
    """The 11-character video id from an id or a YouTube link (watch, youtu.be, shorts, embed, live, v), with or
    without https://."""
    text = str(value or "").strip()
    if _YOUTUBE_ID.fullmatch(text):
        return text
    parts = urlsplit(text if "://" in text else f"https://{text}")
    host = (parts.hostname or "").lower()
    candidate = ""
    segments = parts.path.split("/")
    if host == "youtu.be":
        candidate = segments[1] if len(segments) > 1 else ""
    elif host in _YOUTUBE_HOSTS:
        if len(segments) > 2 and segments[1] in ("shorts", "embed", "live", "v"):
            candidate = segments[2]
        else:
            candidate = (parse_qs(parts.query).get("v") or [""])[0]
    if parts.scheme in ("http", "https") and _YOUTUBE_ID.fullmatch(candidate):
        return candidate
    raise ValueError(f"'{text[:80]}' is not a YouTube video link or id.")
