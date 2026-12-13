"""Tool: manage_ads — responsive search ads: status, copy, landing page; create a new one. Demand Gen ads (image,
video, carousel, product): change their texts, images, logos, videos, cards and call to action.

Google updates an ad in place (AdService) and keeps its performance data, so new copy is an update, not
create-and-pause. Lists (headlines, images...) are replaced as a whole; a responsive search ad's text that stays keeps
its pin (read just before), so new copy never silently unpins the advertiser's headlines. The ad's kind is read first:
a Demand Gen ad takes only its kind's fields, within the limits its launch checks (``launch/demand_gen.py``). Images
and logos are assets already in the account; videos are YouTube links or ids (made as assets in the same request) or
video assets already there. New ads (responsive search only) are created paused unless the call says otherwise.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from ..launch import demand_gen
from ..launch.assets import Launch
from ..launch.tree import _text
from . import _area, _engine, _planning
from ._engine import UNPINNED, ItemChange

LABELS = {
    "responsive_search_ad.headlines": "headlines",
    "responsive_search_ad.descriptions": "descriptions",
    "responsive_search_ad.path1": "display path 1",
    "responsive_search_ad.path2": "display path 2",
    "final_urls": "landing page",
}

#: Demand Gen ad kind (as ``launch/demand_gen.py`` names it) by Google's ad type.
DEMAND_GEN_KINDS = {"DEMAND_GEN_MULTI_ASSET_AD": "IMAGE", "DEMAND_GEN_VIDEO_RESPONSIVE_AD": "VIDEO",
                    "DEMAND_GEN_CAROUSEL_AD": "CAROUSEL", "DEMAND_GEN_PRODUCT_AD": "PRODUCT"}
#: What each kind of ad takes on an update.
TAKES = {
    "IMAGE": ("headlines", "descriptions", "business_name", "call_to_action", "logos", *demand_gen.IMAGES, "final_urls"),
    "VIDEO": ("headlines", "long_headlines", "descriptions", "business_name", "logos", "videos", "final_urls"),
    "CAROUSEL": ("headline", "description", "business_name", "call_to_action", "logos", "cards", "final_urls"),
    "PRODUCT": ("headline", "description", "business_name", "logos", "final_urls"),
    "RSA": ("headlines", "descriptions", "final_urls", "path1", "path2"),
}
WHAT = {"IMAGE": "Demand Gen image ad", "VIDEO": "Demand Gen video ad", "CAROUSEL": "Demand Gen carousel ad",
        "PRODUCT": "Demand Gen product ad", "RSA": "responsive search ad"}
#: A Demand Gen ad's field (below its kind's info) -> what people call it.
DG_LABELS = {"headlines": "headlines", "long_headlines": "long headlines", "descriptions": "descriptions",
             "headline": "headline", "description": "description", "business_name": "business name",
             "call_to_action_text": "call to action", "logo_images": "logos", "logo_image": "logo", "videos": "videos",
             "carousel_cards": "carousel cards",
             **{field: answer.replace("_", " ") for answer, (field, _type) in demand_gen.IMAGES.items()}}

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {
    "AdGroupAd": frozenset({"status"}),
    "Ad": frozenset({
        "final_urls", *(f"responsive_search_ad.{f}" for f in ("headlines", "descriptions", "path1", "path2")),
        *(f"demand_gen_multi_asset_ad.{f}" for f in (
            "business_name", "call_to_action_text", "logo_images", "headlines", "descriptions", "marketing_images",
            "square_marketing_images", "portrait_marketing_images", "tall_portrait_marketing_images")),
        *(f"demand_gen_video_responsive_ad.{f}" for f in (
            "business_name", "logo_images", "headlines", "long_headlines", "descriptions", "videos")),
        *(f"demand_gen_carousel_ad.{f}" for f in (
            "business_name", "call_to_action_text", "logo_image", "headline", "description", "carousel_cards")),
        *(f"demand_gen_product_ad.{f}" for f in ("business_name", "logo_image", "headline", "description")),
    }),
}

TOOL = Tool(
    name="manage_ads",
    description=(
        "Change ads. Responsive search ads: UPDATE (ad_group_id + ad_id): status (ENABLED/PAUSED), headlines (3-15, each "
        "<= 30 characters), descriptions (2-4, each <= 90), final_urls, path1/path2 (<= 15); headline and description "
        "lists replace the current ones. CREATE (ad_group_id, headlines, descriptions, final_urls, optional path1/path2, "
        "status default PAUSED). An ad's copy is updated in place and keeps its history. "
        "Demand Gen ads: UPDATE (ad_group_id + ad_id) with the fields of the ad's kind; every list replaces the current "
        "one. Image ad: headlines (1-5, <= 40), descriptions (1-5, <= 90), business_name (<= 25), call_to_action, logos "
        "(1-5), landscape_images / square_images / portrait_images / tall_portrait_images (20 at most together; a "
        "landscape or square one must stay). Video ad: headlines and long_headlines and descriptions (0-5 each; <= 40, "
        "90, 90), business_name, logos (1-5), videos (1-5: YouTube links or ids, or {asset_id}). Carousel ad: headline "
        "(<= 40), description (<= 40), business_name, call_to_action, logos (exactly 1), cards (2-10: {asset_id} keeps a "
        "card, or a new one {headline, landscape_image and/or square_image, portrait_image?, final_urls?, "
        "call_to_action_text?}). Product ad: headline, description (<= 90), business_name, logos (exactly 1). Images and "
        "logos are {asset_id} of images already in the account (upload new ones with manage_assets first). final_urls "
        "on any kind. A field the ad's kind doesn't have is refused." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["UPDATE", "CREATE"], "description": "Default UPDATE."},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "ad_group_id": {"type": "string"},
                        "ad_id": {"type": "string"},
                        "status": {"type": "string", "enum": ["ENABLED", "PAUSED"]},
                        "headlines": {"type": "array", "items": {"type": "string"}},
                        "descriptions": {"type": "array", "items": {"type": "string"}},
                        "final_urls": {"type": "array", "items": {"type": "string"}},
                        "path1": {"type": "string"},
                        "path2": {"type": "string"},
                        "long_headlines": {"type": "array", "items": {"type": "string"}},
                        "headline": {"type": "string"},
                        "description": {"type": "string"},
                        "business_name": {"type": "string"},
                        "call_to_action": {"type": "string"},
                        "logos": {"type": "array", "items": {"type": "object"}},
                        **{shape: {"type": "array", "items": {"type": "object"}} for shape in demand_gen.IMAGES},
                        "videos": {"type": "array", "items": {}},
                        "cards": {"type": "array", "items": {"type": "object"}},
                    },
                    "required": ["ad_group_id"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _texts(values: Any, what: str, low: int, high: int, limit: int, pins: dict[str, str] | None = None) -> list[dict[str, str]]:
    texts = [str(v).strip() for v in values or [] if str(v).strip()]
    if not low <= len(texts) <= high:
        raise ValueError(f"{what}: give {low} to {high}.")
    for text in texts:
        if len(text) > limit:
            raise ValueError(f"{what}: '{text[:20]}...' is over {limit} characters.")
    return [{"text": t, "pinned_field": pins[t]} if t in (pins or {}) else {"text": t} for t in texts]


def _urls(values: Any) -> list[str]:
    urls = [str(u).strip() for u in values or [] if str(u).strip()]
    if not urls or not all(u.startswith(("http://", "https://")) for u in urls):
        raise ValueError("final_urls must be full web addresses (https://...).")
    return urls


def _read_ads(client: Any, cid: str, ads: list[str]) -> dict[str, dict[str, Any]]:
    """Per ad, one query for all: its kind (a Demand Gen kind, else "RSA"), each pinned headline's or description's
    text -> its pin (HEADLINE_1...), its landing page, and an image ad's image count per shape. A read that fails
    refuses the call: sent without the pins, new copy would unpin the ad."""
    if not ads:
        return {}
    images = [f"ad.{demand_gen.INFO['IMAGE']}.{field}" for field, _type in demand_gen.IMAGES.values()]
    query = (f"SELECT {', '.join(['ad.resource_name', 'ad.type', 'ad.final_urls', 'ad.responsive_search_ad.headlines', 'ad.responsive_search_ad.descriptions', *images])} "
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
        multi = getattr(row.ad, demand_gen.INFO["IMAGE"], None)
        out[row.ad.resource_name] = {
            "kind": DEMAND_GEN_KINDS.get(_engine._plain(getattr(row.ad, "type_", None)), "RSA"),
            "pins": pins,
            "final_urls": list(getattr(row.ad, "final_urls", None) or []),
            "images": {answer: len(getattr(multi, field, None) or []) for answer, (field, _type) in demand_gen.IMAGES.items()},
        }
    return out


def _existing(cid: str, entry: Any, what: str) -> dict[str, str]:
    """An asset already in the account (an image, logo, video or carousel card), as an ad names it."""
    if not isinstance(entry, dict) or not entry.get("asset_id") or entry.get("image_base64"):
        raise ValueError(f"{what}: give {{asset_id}} of an asset already in the account; upload a new image first with "
                         "manage_assets.")
    return {"asset": f"customers/{cid}/assets/{_area.digits(entry['asset_id'], 'asset_id')}"}


def _demand_gen_fields(launch: Launch, kind: str, item: dict[str, Any], ad: dict[str, Any], where: str,
                       ref: str) -> dict[str, Any]:
    """The update of a Demand Gen ad of ``kind``: only the fields given, within the kind's limits. New YouTube video
    assets and carousel cards are queued on ``launch.assets``."""
    cid, info = launch.cid, demand_gen.INFO[kind]
    fields: dict[str, Any] = {}
    if item.get("final_urls") is not None:
        fields["final_urls"] = _urls(item["final_urls"])
    if item.get("business_name") is not None:
        name = _text(item["business_name"], f"{where}: the business name", demand_gen.BUSINESS_NAME_CHARS)
        fields[f"{info}.business_name"] = name if kind in ("IMAGE", "CAROUSEL") else {"text": name}
    if item.get("call_to_action") is not None:  # empty: Google's automated call to action
        fields[f"{info}.call_to_action_text"] = str(item["call_to_action"]).strip()
    if item.get("logos") is not None:
        one = kind in ("CAROUSEL", "PRODUCT")
        logos = [_existing(cid, e, f"{where}: logo {i}") for i, e in enumerate(
            demand_gen._count(list(item["logos"]), "logos", (1, 1) if one else demand_gen.LOGOS, where), 1)]
        fields[f"{info}.logo_image" if one else f"{info}.logo_images"] = logos[0] if one else logos
    texts = (("headlines", "headline", demand_gen.HEADLINE_CHARS), ("long_headlines", "long headline", demand_gen.LONG_CHARS),
             ("descriptions", "description", demand_gen.LONG_CHARS))
    for key, what, chars in texts:
        if item.get(key) is not None:
            bounds = demand_gen.IMAGE_TEXTS if kind == "IMAGE" else demand_gen.VIDEO_TEXTS
            fields[f"{info}.{key}"] = demand_gen._texts(item, key, what, chars, where, bounds)
    for key, chars in (("headline", demand_gen.HEADLINE_CHARS),
                       ("description", demand_gen.CARD_CHARS if kind == "CAROUSEL" else demand_gen.LONG_CHARS)):
        if item.get(key) is not None:
            fields[f"{info}.{key}"] = {"text": _text(item[key], f"{where}: the {key}", chars)}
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
        videos = demand_gen._count(list(item["videos"]), "videos", demand_gen.VIDEOS, where)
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
        fields["responsive_search_ad.headlines"] = _texts(item["headlines"], "headlines", 3, 15, 30, pins)
    if item.get("descriptions") is not None:
        fields["responsive_search_ad.descriptions"] = _texts(item["descriptions"], "descriptions", 2, 4, 90, pins)
    for path in ("path1", "path2"):
        if item.get(path) is not None:
            text = str(item[path]).strip()
            if len(text) > 15:
                raise ValueError(f"{path} is over 15 characters.")
            fields[f"responsive_search_ad.{path}"] = text
    if item.get("final_urls") is not None:
        fields["final_urls"] = _urls(item["final_urls"])
    return fields


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "UPDATE").upper()
    changes: list[ItemChange] = []
    pending: list[tuple[ItemChange, _area.Parts]] = []
    items = _area.items_of(arguments)
    rewritten = [f"customers/{cid}/ads/{_area.digits(item.get('ad_id'), 'ad_id')}" for item in items if operation == "UPDATE"
                 and any(item.get(k) is not None for fields in TAKES.values() for k in fields)]
    read = _read_ads(client, cid, rewritten)
    launch = Launch(cid)  # new YouTube video assets and carousel cards, sent before the ads that use them
    for index, item in enumerate(items):
        ad_group_id = _area.digits(item.get("ad_group_id"), "ad_group_id")
        if operation == "CREATE":
            copy = _copy_fields({**item, "headlines": item.get("headlines") or [], "descriptions": item.get("descriptions") or [],
                                 "final_urls": item.get("final_urls") or []})
            status = _area.status(item.get("status") or "PAUSED")
            rsa = {p.split(".", 1)[1]: v for p, v in copy.items() if p.startswith("responsive_search_ad.")}
            changes.append(
                ItemChange(
                    resource="ad_group_ad",
                    key=f"customers/{cid}/adGroupAds/{ad_group_id}~-{index + 1}",
                    operation="CREATE",
                    fields={
                        "ad_group": f"customers/{cid}/adGroups/{ad_group_id}",
                        "status": status,
                        "ad.final_urls": copy["final_urls"],
                        **{f"ad.responsive_search_ad.{k}": v for k, v in rsa.items()},
                    },
                    entity="Responsive search ad",
                    name=f"New ad in ad group {ad_group_id}",
                    warnings=["Created paused; enable it when ready."] if status == "PAUSED" else [],
                    labels={"ad_group": "ad group", "ad.final_urls": "landing page",
                            **{f"ad.{p}": label for p, label in LABELS.items()}},
                )
            )
            pending.append((changes[-1], ["New ad in ", (f"customers/{cid}/adGroups/{ad_group_id}", "ad group")]))
            continue
        if operation != "UPDATE":
            raise ValueError("operation must be UPDATE or CREATE.")
        ad_id = _area.digits(item.get("ad_id"), "ad_id")
        if item.get("status") is not None:
            changes.append(
                ItemChange(resource="ad_group_ad", key=f"customers/{cid}/adGroupAds/{ad_group_id}~{ad_id}", operation="UPDATE",
                           fields={"status": _area.status(item["status"])}, entity="Ad", name=f"Ad {ad_id}")
            )
            pending.append((changes[-1], [f"Ad {ad_id} in ", (f"customers/{cid}/adGroups/{ad_group_id}", "ad group")]))
        ad = read.get(f"customers/{cid}/ads/{ad_id}", {"kind": "RSA"})
        kind = ad["kind"]
        wrong = [k for k in dict.fromkeys(f for fs in TAKES.values() for f in fs) if item.get(k) is not None and k not in TAKES[kind]]
        if wrong:
            raise ValueError(f"Ad {ad_id} is a {WHAT[kind]}: {', '.join(wrong)} isn't part of it. It takes "
                             f"{', '.join(TAKES[kind])}.")
        if kind == "RSA":
            copy = _copy_fields(item, ad.get("pins"))
            labels = LABELS
        else:
            copy = _demand_gen_fields(launch, kind, item, ad, f"Ad {ad_id}", f"items[{index}]")
            labels = {"final_urls": "landing page",
                      **{f"{demand_gen.INFO[kind]}.{field}": label for field, label in DG_LABELS.items()}}
        if copy:
            warnings = []
            if "responsive_search_ad.headlines" in copy:
                warnings.append("Replaces all current headlines with the ones listed.")
            if "responsive_search_ad.descriptions" in copy:
                warnings.append("Replaces all current descriptions with the ones listed.")
            if kind != "RSA" and any(isinstance(v, list) for v in copy.values()):
                warnings.append("Each list replaces the ad's current one.")
            changes += launch.assets
            launch.assets.clear()
            changes.append(
                ItemChange(resource="ad", key=f"customers/{cid}/ads/{ad_id}", operation="UPDATE", fields=copy,
                           entity=WHAT[kind][0].upper() + WHAT[kind][1:], name=f"Ad {ad_id}", warnings=warnings,
                           labels=labels)
            )
            pending.append((changes[-1], [f"Ad {ad_id} in ", (f"customers/{cid}/adGroups/{ad_group_id}", "ad group")]))
        if item.get("status") is None and not copy:
            raise ValueError(f"Ad {ad_id}: nothing to change.")
    _area.name_all(client, cid, pending)
    # A new video or card and the ad naming it by its temporary id succeed or fail together.
    return _area.respond(client, arguments, cid, changes, atomic=any(change.temp_id for change in changes))
