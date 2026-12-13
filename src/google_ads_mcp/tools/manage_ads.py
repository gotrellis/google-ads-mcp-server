"""Tool: manage_ads — change, add and remove ads. Responsive search ads (copy, pins, paths), Demand Gen ads (image,
video, carousel, product), responsive display ads and video ads of existing Video campaigns; on any of them the
landing pages, URL options and serving dates. New ads go into an ad group that exists, through the launch's own
builders (``launch/demand_gen.py``, ``launch/display.py``), and are created paused.

Google updates an ad in place (AdService) and keeps its performance data, so new copy is an update, not
create-and-pause. Lists (headlines, images...) are replaced as a whole; a responsive search ad's text given as plain
text keeps its pin (read just before), so new copy never silently unpins the advertiser's headlines; ``{text, pin}``
sets a pin and ``pin: null`` takes it off. The ad's type is read first: each type takes only its own fields, within the
limits its launch checks. A type Qore doesn't edit is refused in words, never sent as another type's fields. Images
and logos of an existing Demand Gen ad are assets already in the account; videos are YouTube links or ids (made as
assets in the same request) or video assets already there.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from .. import settings
from ..launch import demand_gen, display, tree
from ..launch.assets import Launch
from ..launch.tree import _text, pinned
from . import _area, _engine, _planning
from ._engine import UNPINNED, ItemChange
from .manage_campaigns import _day

LABELS = {
    "responsive_search_ad.headlines": "headlines",
    "responsive_search_ad.descriptions": "descriptions",
    "responsive_search_ad.path1": "display path 1",
    "responsive_search_ad.path2": "display path 2",
}
#: Every ad's own URL fields -> what people call them.
URL_LABELS = {"final_urls": "landing page", "final_mobile_urls": "mobile landing page", "final_app_urls": "app links",
              "tracking_url_template": "tracking template", "final_url_suffix": "final URL suffix",
              "url_custom_parameters": "custom parameters"}
URL_KEYS = ("final_urls", "mobile_final_urls", "final_app_urls", *settings.URL_OPTIONS)
#: Where an app deep link opens (FinalAppUrl.os_type, v26).
APP_OS = ("IOS", "ANDROID")
#: The ad group ad's own fields (any ad type) -> what people call them.
AD_GROUP_AD_LABELS = {"status": "status", "start_date_time": "start date", "end_date_time": "end date",
                      "ad_group_ad_asset_automation_settings": "Asset optimization"}
AUTOMATION_PATH = "ad_group_ad_asset_automation_settings"

#: Google's ad type -> the kind this tool edits (Demand Gen kinds as ``launch/demand_gen.py`` names them).
KINDS = {"RESPONSIVE_SEARCH_AD": "RSA", "DEMAND_GEN_MULTI_ASSET_AD": "IMAGE", "DEMAND_GEN_VIDEO_RESPONSIVE_AD": "VIDEO",
         "DEMAND_GEN_CAROUSEL_AD": "CAROUSEL", "DEMAND_GEN_PRODUCT_AD": "PRODUCT", "RESPONSIVE_DISPLAY_AD": "DISPLAY",
         "VIDEO_RESPONSIVE_AD": "VIDEO_RESPONSIVE"}
#: Ad types Google can change but Qore doesn't edit (App, Local, Smart, HTML5 uploads, comparison listings: out, D61
#: D62 D50); every other type not in KINDS is one Google won't update (developers.google.com/google-ads/api/docs/ads/ad-types).
NOT_EDITED = ("APP_AD", "APP_ENGAGEMENT_AD", "APP_PRE_REGISTRATION_AD", "LOCAL_AD", "HTML5_UPLOAD_AD", "DYNAMIC_HTML5_AD",
              "SHOPPING_COMPARISON_LISTING_AD", "SMART_CAMPAIGN_AD")
#: The Ad field holding each kind.
INFO = {**demand_gen.INFO, "DISPLAY": display.INFO, "VIDEO_RESPONSIVE": "video_responsive_ad"}
VIDEO_PARTS = ("headlines", "long_headlines", "descriptions", "business_name", "logos", "videos", "call_to_action",
               "breadcrumb1", "breadcrumb2", "companion_banner")
#: What each kind of ad takes on an update, besides URL_KEYS.
TAKES = {
    "IMAGE": ("headlines", "descriptions", "business_name", "call_to_action", "logos", *demand_gen.IMAGES,
              "classic_display_images"),
    "VIDEO": VIDEO_PARTS,
    "CAROUSEL": ("headline", "description", "business_name", "call_to_action", "logos", "cards"),
    "PRODUCT": ("headline", "description", "business_name", "logos", "call_to_action", "breadcrumb1", "breadcrumb2"),
    "RSA": ("headlines", "descriptions", "path1", "path2"),
    "DISPLAY": tuple(k for k in display.KEYS if k != "final_urls"),
    "VIDEO_RESPONSIVE": VIDEO_PARTS,
}
#: What a new ad of each kind takes beyond its kind's own fields (TAKES); a Demand Gen ad may also be named.
CREATE_KEYS = ("ad_group_id", "ad_type", "status", "start_date", "end_date", *URL_KEYS, *settings.AD_AUTOMATION)
#: The parts of a new Demand Gen ad its launch builder doesn't make, built as on an update (``_demand_gen_fields``).
CREATE_EXTRAS = {"IMAGE": ("classic_display_images",), "VIDEO": ("call_to_action", "breadcrumb1", "breadcrumb2", "companion_banner"),
                 "PRODUCT": ("call_to_action", "breadcrumb1", "breadcrumb2"), "CAROUSEL": ()}
CONTENT = tuple(dict.fromkeys([*URL_KEYS, *(k for keys in TAKES.values() for k in keys)]))
WHAT = {"IMAGE": "Demand Gen image ad", "VIDEO": "Demand Gen video ad", "CAROUSEL": "Demand Gen carousel ad",
        "PRODUCT": "Demand Gen product ad", "RSA": "responsive search ad", "DISPLAY": "responsive display ad",
        "VIDEO_RESPONSIVE": "video ad"}
#: CREATE's ad_type -> the kind it makes.
CREATES = {"RSA": "RSA", **{f"DEMAND_GEN_{k}": k for k in demand_gen.INFO}, "RESPONSIVE_DISPLAY": "DISPLAY"}
#: A video ad's texts (Google's video ad specs: one of each; headline 30, long headline and description 90, call to
#: action 10 characters) and the display path beside a video or product ad's URL (unproven live; Part L).
VIDEO_CHARS = {"headlines": 30, "long_headlines": 90, "descriptions": 90}
VIDEO_CALL_TO_ACTION_CHARS, BREADCRUMB_CHARS, CLASSIC_IMAGES = 10, 15, 20
#: A Demand Gen or video ad's field (below its kind's info) -> what people call it.
DG_LABELS = {"headlines": "headlines", "long_headlines": "long headlines", "descriptions": "descriptions",
             "headline": "headline", "description": "description", "business_name": "business name",
             "call_to_action_text": "call to action", "call_to_action": "call to action", "call_to_actions": "call to action",
             "logo_images": "logos", "logo_image": "logo", "videos": "videos", "carousel_cards": "carousel cards",
             "breadcrumb1": "display path 1", "breadcrumb2": "display path 2", "companion_banners": "companion banner",
             "classic_display_images": "classic display images",
             **{field: answer.replace("_", " ") for answer, (field, _type) in demand_gen.IMAGES.items()}}

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {
    "AdGroupAd": frozenset({"status", "start_date_time", "end_date_time", "ad_group_ad_asset_automation_settings"}),
    "Ad": frozenset({
        "final_urls", "final_mobile_urls", "final_app_urls", "tracking_url_template", "final_url_suffix", "url_custom_parameters",
        *(f"responsive_search_ad.{f}" for f in ("headlines", "descriptions", "path1", "path2")),
        *(f"demand_gen_multi_asset_ad.{f}" for f in (
            "business_name", "call_to_action_text", "logo_images", "headlines", "descriptions", "marketing_images",
            "square_marketing_images", "portrait_marketing_images", "tall_portrait_marketing_images",
            "classic_display_images")),
        *(f"demand_gen_video_responsive_ad.{f}" for f in (
            "business_name", "logo_images", "headlines", "long_headlines", "descriptions", "videos", "call_to_actions",
            "breadcrumb1", "breadcrumb2", "companion_banners")),
        *(f"demand_gen_carousel_ad.{f}" for f in (
            "business_name", "call_to_action_text", "logo_image", "headline", "description", "carousel_cards")),
        *(f"demand_gen_product_ad.{f}" for f in (
            "business_name", "logo_image", "headline", "description", "call_to_action", "breadcrumb1", "breadcrumb2")),
        "responsive_display_ad", "video_responsive_ad",
    }),
}

_TEXT = {"type": "string"}
_PINNABLE = {"type": "array", "items": {"anyOf": [_TEXT, {"type": "object", "properties": {
    "text": _TEXT, "pin": {"type": ["string", "null"]}}, "required": ["text"]}]}}
_ASSETS = {"type": "array", "items": {"type": "object"}}

TOOL = Tool(
    name="manage_ads",
    description=(
        "Change, add or remove ads. UPDATE (ad_group_id + ad_id) takes the fields of the ad's type; every list replaces "
        "the current one; an ad's copy is updated in place and keeps its history. Any type: status (ENABLED/PAUSED), "
        "start_date / end_date (YYYY-MM-DD; end_date null: no end); asset optimization of a Demand Gen ad, each OPTED_IN or "
        "OPTED_OUT (others kept): vertical_videos, shorter_videos, landing_page_preview, landing_page_text, "
        "text_on_videos, image_design_versions, videos_from_assets, animated_images. Every editable type: final_urls, mobile_final_urls, "
        "final_app_urls [{os_type IOS/ANDROID, url: the app deep link}], "
        "tracking_template, final_url_suffix, custom_parameters [{key, value}] ("" or [] clears). "
        "Responsive search ad: headlines (3-15, <= 30 characters), descriptions (2-4, <= 90), path1/path2 (<= 15); a "
        "text is a string (keeps the pin the same text has now) or {text, pin} (pin HEADLINE_1-3 / DESCRIPTION_1-2, or "
        "null to unpin). Demand Gen image ad: headlines (1-5, <= 40), descriptions (1-5, <= 90), business_name (<= 25), "
        "call_to_action, logos (1-5), landscape_images / square_images / portrait_images / tall_portrait_images (20 at "
        "most together; a landscape or square one must stay), classic_display_images. Demand Gen video ad: headlines and "
        "long_headlines and descriptions (0-5 each; <= 40, 90, 90), business_name, logos (1-5), videos (1-5: YouTube "
        "links or ids, or {asset_id}), call_to_action (SHOP_NOW, LEARN_MORE...), breadcrumb1/2, companion_banner "
        "{asset_id}. Carousel ad: headline (<= 40), description (<= 40), business_name, call_to_action, logos (exactly "
        "1), cards (2-10: {asset_id} keeps a card, or a new one {headline, landscape_image and/or square_image, "
        "portrait_image?, final_urls?, call_to_action_text?}). Product ad: headline, description (<= 90), business_name, "
        "logos (exactly 1), call_to_action (SHOP_NOW...), breadcrumb1/2. Responsive display ad: headlines (1-5, <= 30), "
        "long_headline (<= 90), descriptions (1-5, <= 90), business_name (<= 25), landscape_images and square_images (at "
        "least one each, 15 together), logos (square) and landscape_logos (5 together), videos (0-5), main_color + "
        "accent_color (#rrggbb, together), allow_flexible_color, call_to_action (<= 30), price_prefix, promo_text, "
        "format (ALL_FORMATS/NON_NATIVE/NATIVE), asset_enhancements, auto_videos (true/false). Video ad (Video "
        "campaigns): one each of headlines (<= 30), long_headlines, descriptions (<= 90), call_to_action (<= 10), "
        "videos, logos; business_name, breadcrumb1/2, companion_banner. Images and logos of an existing ad are "
        "{asset_id} of images already in the account (upload new ones with manage_assets first). A field the ad's type "
        "doesn't have is refused; a type Google won't let anyone edit is refused in words (pause it and create a new one). "
        "CREATE (ad_group_id of an existing ad group, ad_type RSA (default) / DEMAND_GEN_IMAGE / DEMAND_GEN_VIDEO / "
        "DEMAND_GEN_CAROUSEL / DEMAND_GEN_PRODUCT / RESPONSIVE_DISPLAY, with that type's fields as at launch; images "
        "may also be new {image_base64, filename}): created paused unless status says otherwise. REMOVE (ad_group_id + "
        "ad_id): permanent, Google can't restore it; pausing keeps it. exempt_policy_keys: see its description."
        + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["UPDATE", "CREATE", "REMOVE"], "description": "Default UPDATE."},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "ad_group_id": _TEXT,
                        "ad_id": _TEXT,
                        "ad_type": {"type": "string", "enum": list(CREATES)},
                        "status": {"type": "string", "enum": ["ENABLED", "PAUSED"]},
                        "start_date": _TEXT,
                        "end_date": {"type": ["string", "null"]},
                        "headlines": _PINNABLE,
                        "descriptions": _PINNABLE,
                        "final_urls": {"type": "array", "items": _TEXT},
                        "mobile_final_urls": {"type": "array", "items": _TEXT},
                        "final_app_urls": {"type": "array", "items": {"type": "object", "properties": {
                            "os_type": {"type": "string", "enum": list(APP_OS)}, "url": _TEXT}, "required": ["os_type", "url"]}},
                        "tracking_template": _TEXT,
                        "final_url_suffix": _TEXT,
                        "custom_parameters": {"type": "array", "items": {"type": "object", "properties": {
                            "key": _TEXT, "value": _TEXT}, "required": ["key", "value"]}},
                        "path1": _TEXT,
                        "path2": _TEXT,
                        "long_headlines": {"type": "array", "items": _TEXT},
                        "long_headline": _TEXT,
                        "headline": _TEXT,
                        "description": _TEXT,
                        "business_name": _TEXT,
                        "call_to_action": _TEXT,
                        "logos": _ASSETS,
                        "landscape_logos": _ASSETS,
                        **{shape: _ASSETS for shape in demand_gen.IMAGES},
                        "classic_display_images": _ASSETS,
                        "videos": {"type": "array", "items": {}},
                        "cards": _ASSETS,
                        "breadcrumb1": _TEXT,
                        "breadcrumb2": _TEXT,
                        "companion_banner": {"type": ["object", "string"]},
                        "main_color": _TEXT,
                        "accent_color": _TEXT,
                        "allow_flexible_color": {"type": "boolean"},
                        "price_prefix": _TEXT,
                        "promo_text": _TEXT,
                        "format": {"type": "string", "enum": list(display.FORMATS)},
                        "asset_enhancements": {"type": "boolean"},
                        "auto_videos": {"type": "boolean"},
                        **{key: {"type": "string", "enum": ["OPTED_IN", "OPTED_OUT"]} for key in settings.AD_AUTOMATION},
                    },
                    "required": ["ad_group_id"],
                },
            },
            "exempt_policy_keys": _area.EXEMPT_PROPERTY,
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _texts(values: Any, what: str, low: int, high: int, limit: int, pins: dict[str, str] | None = None) -> list[dict[str, str]]:
    """A responsive search ad's headlines or descriptions. A plain text keeps the pin the same text has now (``pins``);
    ``{text, pin}`` sets the pin, ``pin: null`` takes it off."""
    kind = what.removesuffix("s")
    out: list[dict[str, str]] = []
    for value in values or []:
        given = value if isinstance(value, dict) else {"text": value}
        text = str(given.get("text") or "").strip()
        if not text:
            continue
        if len(text) > limit:
            raise ValueError(f"{what}: '{text[:20]}...' is over {limit} characters.")
        pin = (pinned(given["pin"], kind, what) if given["pin"] else None) if "pin" in given else (pins or {}).get(text)
        out.append({"text": text, "pinned_field": pin} if pin else {"text": text})
    if not low <= len(out) <= high:
        raise ValueError(f"{what}: give {low} to {high}.")
    return out


def _urls(values: Any, what: str = "final_urls") -> list[str]:
    urls = [str(u).strip() for u in values or [] if str(u).strip()]
    if not urls or not all(u.startswith(("http://", "https://")) for u in urls):
        raise ValueError(f"{what} must be full web addresses (https://...).")
    return urls


def _read_ads(client: Any, cid: str, ads: list[str]) -> dict[str, dict[str, Any]]:
    """Per ad, one query for all: its type, each pinned headline's or description's text -> its pin (HEADLINE_1...),
    its landing page, and an image or display ad's image count per answer. A read that fails refuses the call: sent
    without the pins, new copy would unpin the ad."""
    if not ads:
        return {}
    images = {"IMAGE": {answer: f"{demand_gen.INFO['IMAGE']}.{field}" for answer, (field, _type) in demand_gen.IMAGES.items()},
              "DISPLAY": {answer: f"{display.INFO}.{field}" for answer, (field, _type) in display.IMAGES.items()}}
    paths = [f"ad.{p}" for shapes in images.values() for p in shapes.values()]
    query = (f"SELECT {', '.join(['ad.resource_name', 'ad.type', 'ad.final_urls', 'ad.responsive_search_ad.headlines', 'ad.responsive_search_ad.descriptions', *paths])} "
             f"FROM ad WHERE ad.resource_name IN ({', '.join(repr(rn) for rn in dict.fromkeys(ads))})")
    service = client.get_service("GoogleAdsService")
    try:
        rows = _planning.with_retry(lambda: list(service.search(customer_id=cid, query=query)))
    except Exception as exc:
        raise ValueError(f"Couldn't read the ad as it is now, so nothing was sent: {exc}") from exc
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        rsa = getattr(row.ad, "responsive_search_ad", None)
        pins: dict[str, str] = {}
        for asset in [*(getattr(rsa, "headlines", None) or []), *(getattr(rsa, "descriptions", None) or [])]:
            pin = getattr(asset.pinned_field, "name", asset.pinned_field) if hasattr(asset, "pinned_field") else None
            if pin not in UNPINNED:
                pins[asset.text] = str(pin)
        ad_type = _engine._plain(getattr(row.ad, "type_", None))
        kind = KINDS.get(ad_type)
        out[row.ad.resource_name] = {
            "type": ad_type,
            "kind": kind,
            "pins": pins,
            "final_urls": list(getattr(row.ad, "final_urls", None) or []),
            "images": {answer: len(_engine._get(row.ad, path) or []) for answer, path in images.get(kind, {}).items()},
        }
    return out


def _refusal(ad_id: str, ad_type: Any) -> str:
    """Why an ad of a type this tool doesn't edit is not changed, in words."""
    if ad_type in UNPINNED or ad_type in NOT_EDITED:
        what = "this kind of ad" if ad_type in UNPINNED else f"{str(ad_type).lower().replace('_', ' ').removesuffix(' ad')} ads"
        return (f"Ad {ad_id}: Qore doesn't edit {what}; change it in Google Ads, or pause it and create a new one "
                "(manage_ads CREATE).")
    return f"Ad {ad_id}: Google doesn't allow editing {str(ad_type).lower().replace('_', ' ').removesuffix(' ad')} ads; pause it and create a new one."


def _existing(cid: str, entry: Any, what: str) -> dict[str, str]:
    """An asset already in the account (an image, logo, video or carousel card), as an ad names it."""
    if not isinstance(entry, dict) or not entry.get("asset_id") or entry.get("image_base64"):
        raise ValueError(f"{what}: give {{asset_id}} of an asset already in the account; upload a new image first with "
                         "manage_assets.")
    return {"asset": f"customers/{cid}/assets/{_area.digits(entry['asset_id'], 'asset_id')}"}


def _demand_gen_fields(launch: Launch, kind: str, item: dict[str, Any], ad: dict[str, Any], where: str,
                       ref: str) -> dict[str, Any]:
    """The update of a Demand Gen ad of ``kind``, or of a video ad (VIDEO_RESPONSIVE): only the fields given, within
    the kind's limits. New YouTube video assets, call-to-action assets and carousel cards are queued on ``launch.assets``."""
    cid, info, video = launch.cid, INFO[kind], kind == "VIDEO_RESPONSIVE"
    fields: dict[str, Any] = {}
    if item.get("business_name") is not None:
        name = _text(item["business_name"], f"{where}: the business name", demand_gen.BUSINESS_NAME_CHARS)
        fields[f"{info}.business_name"] = name if kind in ("IMAGE", "CAROUSEL") else {"text": name}
    if item.get("call_to_action") is not None:  # empty: Google's automated call to action
        action = str(item["call_to_action"]).strip()
        if kind in ("IMAGE", "CAROUSEL"):
            fields[f"{info}.call_to_action_text"] = action
        elif kind == "PRODUCT":
            fields[f"{info}.call_to_action"] = {"asset": launch.call_to_action(action, f"{ref}.call_to_action")} if action else None
        elif video:
            fields[f"{info}.call_to_actions"] = [{"text": _text(action, f"{where}: the call to action", VIDEO_CALL_TO_ACTION_CHARS)}] if action else []
        else:
            fields[f"{info}.call_to_actions"] = [{"asset": launch.call_to_action(action, f"{ref}.call_to_action")}] if action else []
    if item.get("logos") is not None:
        one = kind in ("CAROUSEL", "PRODUCT")
        logos = [_existing(cid, e, f"{where}: logo {i}") for i, e in enumerate(
            demand_gen._count(list(item["logos"]), "logos", (1, 1) if one or video else demand_gen.LOGOS, where), 1)]
        fields[f"{info}.logo_image" if one else f"{info}.logo_images"] = logos[0] if one else logos
    texts = (("headlines", "headline", demand_gen.HEADLINE_CHARS), ("long_headlines", "long headline", demand_gen.LONG_CHARS),
             ("descriptions", "description", demand_gen.LONG_CHARS))
    for key, what, chars in texts:
        if item.get(key) is not None:
            bounds = demand_gen.IMAGE_TEXTS if kind == "IMAGE" else (1, 1) if video else demand_gen.VIDEO_TEXTS
            fields[f"{info}.{key}"] = demand_gen._texts(item, key, what, VIDEO_CHARS[key] if video else chars, where, bounds)
    for key, chars in (("headline", demand_gen.HEADLINE_CHARS),
                       ("description", demand_gen.CARD_CHARS if kind == "CAROUSEL" else demand_gen.LONG_CHARS)):
        if item.get(key) is not None:
            fields[f"{info}.{key}"] = {"text": _text(item[key], f"{where}: the {key}", chars)}
    for key in ("breadcrumb1", "breadcrumb2"):
        if item.get(key) is not None:  # "" clears it
            text = str(item[key]).strip()
            if len(text) > BREADCRUMB_CHARS:
                raise ValueError(f"{where}: {key} is over {BREADCRUMB_CHARS} characters.")
            fields[f"{info}.{key}"] = text or None
    if item.get("companion_banner") is not None:  # "" clears it
        banner = item["companion_banner"]
        fields[f"{info}.companion_banners"] = [_existing(cid, banner, f"{where}: the companion banner")] if banner else []
    if item.get("classic_display_images") is not None:
        images = demand_gen._count(list(item["classic_display_images"]), "classic display images", (0, CLASSIC_IMAGES), where)
        fields[f"{info}.classic_display_images"] = [_existing(cid, e, f"{where}: classic display image {i}")
                                                    for i, e in enumerate(images, 1)]
    if kind == "IMAGE":
        counts = {shape: len(item[shape]) if item.get(shape) is not None else ad["images"][shape] for shape in demand_gen.IMAGES}
        if not (counts["landscape_images"] or counts["square_images"]):
            raise ValueError(f"{where}: an image ad needs a landscape or square image; keep one of them.")
        if sum(counts.values()) > demand_gen.MAX_IMAGES:
            raise ValueError(f"{where}: {sum(counts.values())} images; the most is {demand_gen.MAX_IMAGES}, all shapes together.")
        for shape, (field, _type) in demand_gen.IMAGES.items():
            if item.get(shape) is not None:
                fields[f"{info}.{field}"] = [_existing(cid, e, f"{where}: image {i}") for i, e in enumerate(item[shape], 1)]
    if item.get("videos") is not None:
        videos = demand_gen._count(list(item["videos"]), "videos", (1, 1) if video else demand_gen.VIDEOS, where)
        fields[f"{info}.videos"] = [
            _existing(cid, v, f"{where}: video {i}") if isinstance(v, dict) else {"asset": launch.video(v, f"{ref}.videos[{i - 1}]")}
            for i, v in enumerate(videos, 1)]
    if item.get("cards") is not None:
        cards = demand_gen._count(list(item["cards"]), "cards", demand_gen.CARDS, where)
        landing = item.get("final_urls") or ad["final_urls"]
        kept = {i: _existing(cid, card, f"{where}: card {i}") for i, card in enumerate(cards, 1)
                if isinstance(card, dict) and set(card) == {"asset_id"}}
        made = {i: demand_gen._card(launch, card, i, landing, where, ref) for i, card in enumerate(cards, 1) if i not in kept}
        demand_gen.same_shapes(list(made.values()), where)  # the kept cards' shapes are Google's to check
        fields[f"{info}.carousel_cards"] = [kept[i] if i in kept else {"asset": made[i][0]} for i in range(1, len(cards) + 1)]
    return fields


def _copy_fields(item: dict[str, Any], pins: dict[str, str] | None = None) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if item.get("headlines") is not None:
        fields["responsive_search_ad.headlines"] = _texts(item["headlines"], "headlines", *tree.HEADLINES, tree.HEADLINE_CHARS, pins)
    if item.get("descriptions") is not None:
        fields["responsive_search_ad.descriptions"] = _texts(item["descriptions"], "descriptions", *tree.DESCRIPTIONS,
                                                              tree.DESCRIPTION_CHARS, pins)
    for path in ("path1", "path2"):
        if item.get(path) is not None:
            text = str(item[path]).strip()
            if len(text) > tree.PATH_CHARS:
                raise ValueError(f"{path} is over {tree.PATH_CHARS} characters.")
            fields[f"responsive_search_ad.{path}"] = text
    return fields


def _url_fields(item: dict[str, Any]) -> dict[str, Any]:
    """Any ad's landing pages and URL options (the launch's own URL option builders, settings.py)."""
    fields: dict[str, Any] = {}
    if item.get("final_urls") is not None:
        fields["final_urls"] = _urls(item["final_urls"])
    if item.get("mobile_final_urls") is not None:  # [] clears them
        fields["final_mobile_urls"] = _urls(item["mobile_final_urls"], "mobile_final_urls") if item["mobile_final_urls"] else []
    if item.get("final_app_urls") is not None:  # [] clears them
        links = []
        for i, link in enumerate(item["final_app_urls"], 1):
            os_type = str(link.get("os_type") or "").upper() if isinstance(link, dict) else ""
            if os_type not in APP_OS or not str(link.get("url") or "").strip():
                raise ValueError(f"final_app_urls: link {i} is {{os_type: IOS or ANDROID, url: the app's deep link}}.")
            links.append({"os_type": os_type, "url": str(link["url"]).strip()})
        fields["final_app_urls"] = links
    fields.update(settings.url_options(item)[0])
    return fields


def _automation(item: dict[str, Any], current: Any = ()) -> dict[str, Any]:
    """The ad's asset optimization through the campaign setting's own builder: the types named, the others kept."""
    if not any(item.get(key) for key in settings.AD_AUTOMATION):
        return {}
    return {AUTOMATION_PATH: settings.asset_automation(item, current or (), settings.AD_AUTOMATION)}


def _dates(item: dict[str, Any]) -> dict[str, Any]:
    """When the ad serves, within its campaign's dates; end_date null serves it with no end of its own."""
    fields: dict[str, Any] = {}
    if item.get("start_date"):
        fields["start_date_time"] = f"{_day(item['start_date'], 'start_date')} 00:00:00"
    if "end_date" in item:
        end = item["end_date"]
        fields["end_date_time"] = None if end in (None, "") else f"{_day(end, 'end_date')} 23:59:59"
    return fields


def _create(launch: Launch, item: dict[str, Any], group: str, index: int) -> list[ItemChange]:
    """A new ad of ``ad_type`` (RSA unless given) in the ad group ``group``, through the launch's own builder, paused
    unless the item says otherwise; the new assets it uses come first."""
    ad_type = str(item.get("ad_type") or "RSA").upper()
    kind = CREATES.get(ad_type)
    where, ref = f"new ad {index + 1}", f"items[{index}]"
    if kind is None:
        raise ValueError(f"{where}: ad_type is one of {', '.join(CREATES)}.")
    takes = (*CREATE_KEYS, *TAKES[kind], *(() if kind in ("RSA", "DISPLAY") else ("name",)))
    wrong = [k for k in item if k not in takes and item[k] is not None]
    if wrong:
        raise ValueError(f"{where}: a new {WHAT[kind]} doesn't take {', '.join(wrong)}. It takes "
                         f"{', '.join(k for k in takes if k not in ('ad_group_id', 'ad_type'))}.")
    if kind == "RSA":
        made = demand_gen.new_ad(launch, group, {"ad_group": group, "status": "PAUSED", **tree._ad_fields(item, where)}, where, ref)
        labels = LABELS
    elif kind == "DISPLAY":
        made = display.responsive_display_ad(launch, group, item, where, ref)
        labels = display.LABELS
    else:
        extras = {k: item[k] for k in CREATE_EXTRAS[kind] if item.get(k) is not None}
        counts = {"images": {shape: len(item.get(shape) or []) for shape in demand_gen.IMAGES}, "final_urls": item.get("final_urls")}
        built = _demand_gen_fields(launch, kind, extras, counts, where, ref) if extras else {}  # its new assets go first
        made = demand_gen._ad(launch, group, {**item, "kind": kind}, where, ref, feed=None)
        made[-1].fields.update({f"ad.{p}": v for p, v in built.items()})
        labels = {f"{INFO[kind]}.{field}": label for field, label in DG_LABELS.items()}
    ad = made[-1]
    ad.fields.update({f"ad.{p}": v for p, v in _url_fields(item).items()})
    ad.fields.update(_dates(item))
    ad.fields.update(_automation(item))
    if item.get("status") is not None:
        ad.fields["status"] = _area.status(item["status"])
    ad.entity = WHAT[kind][0].upper() + WHAT[kind][1:]
    ad.labels = {"ad_group": "ad group", **{f"ad.{p}": label for p, label in {**URL_LABELS, **labels}.items()}, **AD_GROUP_AD_LABELS}
    ad.warnings = ["Created paused; enable it when ready."] if ad.fields["status"] == "PAUSED" else []
    return made


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "UPDATE").upper()
    if operation not in ("UPDATE", "CREATE", "REMOVE"):
        raise ValueError("operation must be UPDATE, CREATE or REMOVE.")
    changes: list[ItemChange] = []
    pending: list[tuple[ItemChange, _area.Parts]] = []
    items = _area.items_of(arguments)
    rewritten = [f"customers/{cid}/ads/{_area.digits(item.get('ad_id'), 'ad_id')}" for item in items if operation == "UPDATE"
                 and any(item.get(k) is not None for k in CONTENT)]
    read = _read_ads(client, cid, rewritten)
    launch = Launch(cid)  # new assets (videos, cards, images, calls to action), sent before the ads that use them
    for index, item in enumerate(items):
        ad_group_id = _area.digits(item.get("ad_group_id"), "ad_group_id")
        group = f"customers/{cid}/adGroups/{ad_group_id}"
        if operation == "CREATE":
            changes += _create(launch, item, group, index)
            pending.append((changes[-1], ["New ad in ", (group, "ad group")]))
            continue
        ad_id = _area.digits(item.get("ad_id"), "ad_id")
        key = f"customers/{cid}/adGroupAds/{ad_group_id}~{ad_id}"
        named: _area.Parts = [f"Ad {ad_id} in ", (group, "ad group")]
        if operation == "REMOVE":
            if set(item) - {"ad_group_id", "ad_id"}:
                raise ValueError(f"Ad {ad_id}: an ad being removed takes no other change.")
            changes.append(_area.removal(client, cid, key, "ad"))
            pending.append((changes[-1], named))
            continue
        own = _dates(item)
        if any(item.get(k) for k in settings.AD_AUTOMATION):
            own.update(_automation(item, _area.current(client, cid, "ad_group_ad", key, [AUTOMATION_PATH]).get(AUTOMATION_PATH)))
        if item.get("status") is not None:
            own = {"status": _area.status(item["status"]), **own}
        if own:
            changes.append(ItemChange(resource="ad_group_ad", key=key, operation="UPDATE", fields=own, entity="Ad",
                                      labels=AD_GROUP_AD_LABELS))
            pending.append((changes[-1], named))
        given = [k for k in CONTENT if item.get(k) is not None]
        if not given:
            if not own:
                raise ValueError(f"Ad {ad_id}: nothing to change.")
            continue
        ad = read.get(f"customers/{cid}/ads/{ad_id}")
        if ad is None:
            raise ValueError(f"Ad {ad_id} wasn't found in this account.")
        kind = ad["kind"]
        if kind is None:
            raise ValueError(_refusal(ad_id, ad["type"]))
        wrong = [k for k in given if k not in (*TAKES[kind], *URL_KEYS)]
        if wrong:
            raise ValueError(f"Ad {ad_id} is a {WHAT[kind]}: {', '.join(wrong)} isn't part of it. It takes "
                             f"{', '.join((*TAKES[kind], *URL_KEYS))}.")
        where, ref = f"Ad {ad_id}", f"items[{index}]"
        if kind == "RSA":
            copy, labels = _copy_fields(item, ad["pins"]), LABELS
        elif kind == "DISPLAY":
            copy, labels = display.fields(launch, item, where, ref, ad["images"]), display.LABELS
        else:
            copy = _demand_gen_fields(launch, kind, item, ad, where, ref)
            labels = {f"{INFO[kind]}.{field}": label for field, label in DG_LABELS.items()}
        copy.update(_url_fields(item))
        warnings = []
        if "responsive_search_ad.headlines" in copy:
            warnings.append("Replaces all current headlines with the ones listed.")
        if "responsive_search_ad.descriptions" in copy:
            warnings.append("Replaces all current descriptions with the ones listed.")
        if kind != "RSA" and any(isinstance(v, list) for v in copy.values()):
            warnings.append("Each list replaces the ad's current one.")
        changes += launch.assets
        launch.assets.clear()
        changes.append(ItemChange(resource="ad", key=f"customers/{cid}/ads/{ad_id}", operation="UPDATE", fields=copy,
                                  entity=WHAT[kind][0].upper() + WHAT[kind][1:], warnings=warnings,
                                  labels={**URL_LABELS, **labels}, shown_as=display.FORMATS if kind == "DISPLAY" else {}))
        pending.append((changes[-1], named))
    _area.name_all(client, cid, pending)
    # A new asset and the ad naming it by its temporary id succeed or fail together.
    return _area.respond(client, arguments, cid, changes, atomic=any(change.temp_id for change in changes))
