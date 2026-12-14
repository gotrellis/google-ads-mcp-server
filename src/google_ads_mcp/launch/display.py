"""A responsive display ad: one definition for a new ad in a Display ad group that exists and for a change to one
(``manage_ads``). Qore doesn't create Display campaigns (D62); the ones an account has get new and changed ads.

Google's rules (``ResponsiveDisplayAdInfo``, v26): 1 to 5 headlines (30 characters), one long headline (90), 1 to 5
descriptions (90), a business name (25); at least one landscape and one square image, 15 at most together; logos
(square and 4:1 landscape) 5 at most together; up to 5 YouTube videos; main and accent colours go together.
"""

from __future__ import annotations

from typing import Any

from .. import settings
from ..tools import _area
from ..tools._engine import ItemChange
from . import demand_gen
from .assets import Launch
from .tree import _text, _urls

INFO = "responsive_display_ad"
HEADLINES, DESCRIPTIONS, VIDEOS = (1, 5), (1, 5), (0, 5)
HEADLINE_CHARS, LONG_CHARS, BUSINESS_NAME_CHARS, CALL_TO_ACTION_CHARS = 30, 90, 25, 30
MAX_IMAGES, MAX_LOGOS = 15, 5
#: answer -> (field in ResponsiveDisplayAdInfo, image field type)
IMAGES = {"landscape_images": ("marketing_images", "MARKETING_IMAGE"),
          "square_images": ("square_marketing_images", "SQUARE_MARKETING_IMAGE"),
          "logos": ("square_logo_images", "LOGO"), "landscape_logos": ("logo_images", "LANDSCAPE_LOGO")}
#: Google's format setting -> what a person reads on the card
FORMATS = {"ALL_FORMATS": "all formats", "NON_NATIVE": "non-native formats only", "NATIVE": "native formats only"}
#: answer -> field, for the plain texts ("" clears one)
TEXTS = {"call_to_action": "call_to_action_text", "price_prefix": "price_prefix", "promo_text": "promo_text"}
#: answer -> field in ResponsiveDisplayAdControlSpec
CONTROLS = {"asset_enhancements": "enable_asset_enhancements", "auto_videos": "enable_autogen_video"}
#: Every answer a responsive display ad takes.
KEYS = ("headlines", "long_headline", "descriptions", "business_name", *IMAGES, "videos", "main_color", "accent_color",
        "allow_flexible_color", *TEXTS, "format", *CONTROLS, "final_urls")
LABELS = {"final_urls": "landing page", **{f"{INFO}.{field}": field.replace("_", " ") for field in (
    "headlines", "long_headline", "descriptions", "business_name", "youtube_videos", "main_color", "accent_color",
    "allow_flexible_color", "price_prefix", "promo_text")},
    **{f"{INFO}.{field}": answer.replace("_", " ") for answer, (field, _type) in IMAGES.items()},
    f"{INFO}.call_to_action_text": "call to action", f"{INFO}.format_setting": "ad formats",
    f"{INFO}.control_spec.enable_asset_enhancements": "asset enhancements",
    f"{INFO}.control_spec.enable_autogen_video": "auto-generated videos"}


def _video(launch: Launch, value: Any, where: str, ref: str) -> str:
    if isinstance(value, dict):  # a video asset already in the account
        return f"customers/{launch.cid}/assets/{_area.digits(value.get('asset_id'), f'{where}: asset_id')}"
    return launch.video(value, ref)


def fields(launch: Launch, a: dict[str, Any], where: str, ref: str,
           counts: dict[str, int] | None = None) -> dict[str, Any]:
    """The ad's fields (relative to the Ad) for the answers in ``a``. With ``counts`` (how many images of each answer
    the ad holds now) it is a change: only the answers given are built. Without it, a new ad: every required answer
    must be there. New images and videos are queued on ``launch.assets``."""
    new = counts is None
    out: dict[str, Any] = {}
    if new or a.get("final_urls") is not None:
        out["final_urls"] = _urls(a.get("final_urls"), where)
    for key, what, bounds, chars in (("headlines", "headline", HEADLINES, HEADLINE_CHARS),
                                     ("descriptions", "description", DESCRIPTIONS, LONG_CHARS)):
        if new or a.get(key) is not None:
            out[f"{INFO}.{key}"] = demand_gen._texts(a, key, what, chars, where, bounds)
    if new or a.get("long_headline") is not None:
        out[f"{INFO}.long_headline"] = {"text": _text(a.get("long_headline"), f"{where}: the long headline", LONG_CHARS)}
    if new or a.get("business_name") is not None:
        out[f"{INFO}.business_name"] = _text(a.get("business_name"), f"{where}: the business name", BUSINESS_NAME_CHARS)
    now = {k: len(a[k]) if a.get(k) is not None else (0 if new else (counts or {}).get(k, 0)) for k in IMAGES}
    if not (now["landscape_images"] and now["square_images"]):
        raise ValueError(f"{where}: a responsive display ad needs a landscape image and a square image.")
    if now["landscape_images"] + now["square_images"] > MAX_IMAGES:
        raise ValueError(f"{where}: {now['landscape_images'] + now['square_images']} images; the most is {MAX_IMAGES}.")
    if now["logos"] + now["landscape_logos"] > MAX_LOGOS:
        raise ValueError(f"{where}: {now['logos'] + now['landscape_logos']} logos; the most is {MAX_LOGOS}, both shapes together.")
    for answer, (field, field_type) in IMAGES.items():
        if a.get(answer) is not None:
            out[f"{INFO}.{field}"] = [{"asset": launch.image(e, field_type, f"{where}: {answer.replace('_', ' ')} {i}",
                                                             f"{ref}.{answer}[{i - 1}]")} for i, e in enumerate(a[answer], 1)]
    if a.get("videos") is not None:
        videos = demand_gen._count(list(a["videos"]), "videos", VIDEOS, where)
        out[f"{INFO}.youtube_videos"] = [{"asset": _video(launch, v, f"{where}: video {i}", f"{ref}.videos[{i - 1}]")}
                                         for i, v in enumerate(videos, 1)]
    if a.get("main_color") is not None or a.get("accent_color") is not None:
        colours = (a.get("main_color"), a.get("accent_color"))
        if (colours[0] is None) != (colours[1] is None) or bool(colours[0]) != bool(colours[1]):
            raise ValueError(f"{where}: main_color and accent_color go together: give both, or both \"\" to clear them.")
        for colour in filter(None, colours):
            if not settings._COLOUR.fullmatch(str(colour).strip()):
                raise ValueError(f"{where}: colour {colour!r} must be #rrggbb (six hexadecimal digits).")
        out[f"{INFO}.main_color"], out[f"{INFO}.accent_color"] = (str(c).strip() or None for c in colours)
    if a.get("allow_flexible_color") is not None:
        out[f"{INFO}.allow_flexible_color"] = settings.switch(a["allow_flexible_color"], "allow_flexible_color")
    if a.get("call_to_action") and len(str(a["call_to_action"]).strip()) > CALL_TO_ACTION_CHARS:
        raise ValueError(f"{where}: the call to action is over {CALL_TO_ACTION_CHARS} characters.")
    for answer, field in TEXTS.items():
        if a.get(answer) is not None:
            out[f"{INFO}.{field}"] = str(a[answer]).strip() or None
    if a.get("format") is not None:
        if str(a["format"]).upper() not in FORMATS:
            raise ValueError(f"{where}: format is ALL_FORMATS, NON_NATIVE or NATIVE.")
        out[f"{INFO}.format_setting"] = str(a["format"]).upper()
    for answer, field in CONTROLS.items():
        if a.get(answer) is not None:
            out[f"{INFO}.control_spec.{field}"] = settings.switch(a[answer], answer)
    return out


def responsive_display_ad(launch: Launch, group_key: str, a: dict[str, Any], where: str, ref: str) -> list[ItemChange]:
    """A new responsive display ad, PAUSED, in the ad group ``group_key``, after the new assets it uses."""
    built = fields(launch, a, where, ref)
    made = demand_gen.new_ad(launch, group_key, {"ad_group": group_key, "status": "PAUSED",
                                                 **{f"ad.{p}": v for p, v in built.items()}}, where, ref)
    made[-1].shown_as = FORMATS
    return made
