"""A Demand Gen launch as the operations of one all-or-nothing request, in Google's order.

The tree is ``{"campaign": {...}, "ad_groups": [{..., "ads": [{"kind": ..., ...}]}]}``, or ``{"campaign_id": "<digits>",
"ad_groups": [...]}`` to add ad groups with their ads to a campaign that exists (D63). Order (research/04 §4): the
budget, the campaign and its criteria, then each ad group with its criteria and product groups, and each ad right after
the new assets it uses (images, YouTube videos, carousel cards). Everything created is PAUSED.

Locations and languages are set per ad group unless the campaign sets them once (``upgraded_targeting`` false, fixed
at creation); a radius is campaign level only. Under an existing campaign its settings are not read: Google's preview
has the last word on them.
"""

from __future__ import annotations

from typing import Any

from .. import settings
from ..tools import _area
from ..tools._engine import ItemChange
from . import listing_groups
from .assets import Launch
from .tree import (MAX_OPERATIONS, Refusals, _criterion, _require, _rn, _text, _urls, campaign_items, demographic,
                   operation_count, refuse_lifecycle, require_object)

BIDDING = settings.BIDDING["DEMAND_GEN"]
NAME_CHARS, BUSINESS_NAME_CHARS = 255, 25
#: (fewest, most): an image ad's headlines and descriptions; a video ad's texts (Google requires none); logos of an
#: image or video ad; videos; carousel cards
IMAGE_TEXTS, VIDEO_TEXTS, LOGOS, VIDEOS, CARDS = (1, 5), (0, 5), (1, 5), (1, 5), (2, 10)
HEADLINE_CHARS, LONG_CHARS, CARD_CHARS, MAX_IMAGES = 40, 90, 40, 20
#: ad kind -> the Ad field holding it
INFO = {"IMAGE": "demand_gen_multi_asset_ad", "VIDEO": "demand_gen_video_responsive_ad",
        "CAROUSEL": "demand_gen_carousel_ad", "PRODUCT": "demand_gen_product_ad"}
#: an image ad's image answer -> (its field in DemandGenMultiAssetAdInfo, field type)
IMAGES = {"landscape_images": ("marketing_images", "MARKETING_IMAGE"),
          "square_images": ("square_marketing_images", "SQUARE_MARKETING_IMAGE"),
          "portrait_images": ("portrait_marketing_images", "PORTRAIT_MARKETING_IMAGE"),
          "tall_portrait_images": ("tall_portrait_marketing_images", "TALL_PORTRAIT_MARKETING_IMAGE")}
#: a carousel card's image answer -> its field in DemandGenCarouselCardAsset (landscape or square, or both; portrait
#: only beside one of them)
CARD_IMAGES = {"landscape_image": "marketing_image_asset", "square_image": "square_marketing_image_asset",
               "portrait_image": "portrait_marketing_image_asset"}
CHANNELS = ("youtube_in_stream", "youtube_in_feed", "youtube_shorts", "discover", "gmail", "display", "maps")
#: an audience's segment -> (criterion field, resource-name segment)
SEGMENTS = {k: settings.SEGMENTS[k] for k in ("user_list", "user_interest", "custom_audience")}


def _count(values: list, what: str, bounds: tuple[int, int], where: str) -> list:
    if not bounds[0] <= len(values) <= bounds[1]:
        raise ValueError(f"{where}: {len(values)} {what} given; give {bounds[0]} to {bounds[1]} {what}.")
    return values


def _texts(a: dict[str, Any], key: str, what: str, chars: int, where: str,
           bounds: tuple[int, int]) -> list[dict[str, str]]:
    values = _count(list(a.get(key) or []), f"{what}s", bounds, where)
    return [{"text": _text(v, f"{where}: {what} {i}", chars)} for i, v in enumerate(values, 1)]


def _card(launch: Launch, card: Any, i: int, final_urls: Any, where: str, ref: str) -> tuple[str, tuple[str, ...]]:
    """(temporary key, image shapes) of one new carousel card, made as an asset (queued on ``launch.assets``); its
    image must already be in the account (Google takes no image made in the same request on a card)."""
    given = tuple(k for k in CARD_IMAGES if isinstance(card, dict) and card.get(k))
    if not {"landscape_image", "square_image"} & set(given):
        raise ValueError(f"{where}: card {i} needs a landscape_image or a square_image (or both); a portrait image "
                         "goes only beside one of them.")
    fields = {"demand_gen_carousel_card_asset.headline": _text(card.get("headline"), f"{where}: card {i} headline",
                                                               CARD_CHARS),
              "final_urls": _urls(card.get("final_urls") or final_urls, f"{where}: card {i}")}
    for shape in given:
        entry = card[shape]
        if not isinstance(entry, dict) or not entry.get("asset_id") or entry.get("image_base64"):
            raise ValueError(f"{where}: card {i}'s {shape.replace('_', ' ')} must already be in the account: "
                             "Google can't put an image made in the same launch on a carousel card. Upload it "
                             "first with manage_assets (it goes into the account's library), then give its "
                             "{asset_id} here.")
        fields[f"demand_gen_carousel_card_asset.{CARD_IMAGES[shape]}"] = _rn(
            launch.cid, "assets", _area.digits(entry["asset_id"], "asset_id"))
    if card.get("call_to_action_text"):
        fields["demand_gen_carousel_card_asset.call_to_action_text"] = str(card["call_to_action_text"]).strip()
    key = _rn(launch.cid, "assets", launch.ids.next())
    launch.assets.append(ItemChange(resource="asset", key=key, operation="CREATE", fields=fields, temp_id=True,
                                    entity="Carousel card", name=f"card {i} of {where}", ref=f"{ref}.cards[{i - 1}]"))
    return key, given


def same_shapes(made: list[tuple[str, tuple[str, ...]]], where: str) -> None:
    """Refuses new cards (``_card`` answers) with no landscape or square image shape in common: Google shows a carousel
    in one aspect ratio across its cards (AdError.MISMATCHED_ASPECT_RATIOS); a card may carry another shape beside it.
    (Unproven live which of a card's shapes Google matches on; Part L.)"""
    shared = {"landscape_image", "square_image"}
    for _, shapes in made:
        shared &= set(shapes)
    if made and not shared:
        raise ValueError(f"{where}: every card needs an image of the same shape (all landscape, or all square).")


def check_images(counts: dict[str, int], where: str) -> None:
    """An image ad's images (shape answer -> how many it will hold): a landscape or square one, at most MAX_IMAGES."""
    if not (counts.get("landscape_images") or counts.get("square_images")):
        raise ValueError(f"{where}: an image ad needs a landscape or square image.")
    if sum(counts.values()) > MAX_IMAGES:
        raise ValueError(f"{where}: {sum(counts.values())} images; the most is {MAX_IMAGES}, all shapes together.")


def _cards(launch: Launch, a: dict[str, Any], where: str, ref: str) -> list[dict[str, str]]:
    cards = _count(list(a.get("cards") or []), "cards", CARDS, where)
    made = [_card(launch, card, i, a["final_urls"], where, ref) for i, card in enumerate(cards, 1)]
    same_shapes(made, where)
    return [{"asset": key} for key, _ in made]


def _ad(launch: Launch, group_key: str, ad: dict[str, Any], where: str, ref: str, *, feed: bool | None) -> list[ItemChange]:
    """One ad, after the new assets it uses. ``feed`` is None under an existing campaign (not read)."""
    a = _require("demand_gen_ad", ad, where.capitalize())
    kind = a["kind"]
    if kind not in INFO:
        raise ValueError(f"{where}: the ad kind is one of {', '.join(INFO)}.")
    if kind == "CAROUSEL" and feed:
        raise ValueError(f"{where}: carousel ads aren't available in a campaign with a product feed.")
    if kind == "PRODUCT" and feed is False:
        raise ValueError(f"{where}: a product ad needs the campaign's product feed (a Merchant Center account).")
    info = f"ad.{INFO[kind]}"
    fields: dict[str, Any] = {"ad_group": group_key, "status": "PAUSED"}
    if a.get("name"):
        fields["ad.name"] = str(a["name"]).strip()
    if a.get("final_urls") or kind != "PRODUCT":
        fields["ad.final_urls"] = _urls(a.get("final_urls"), where)
    business = _text(a["business_name"], f"{where}: the business name", BUSINESS_NAME_CHARS)
    fields[f"{info}.business_name"] = business if kind in ("IMAGE", "CAROUSEL") else {"text": business}
    if kind in ("IMAGE", "CAROUSEL") and a.get("call_to_action"):
        fields[f"{info}.call_to_action_text"] = str(a["call_to_action"]).strip()

    one_logo = kind in ("CAROUSEL", "PRODUCT")
    logos = [launch.image(e, "LOGO", f"{where}: logo {i}", f"{ref}.logos[{i - 1}]") for i, e in
             enumerate(_count(list(a["logos"]), "logos", (1, 1) if one_logo else LOGOS, where), 1)]
    if one_logo:
        fields[f"{info}.logo_image.asset"] = logos[0]
    else:
        fields[f"{info}.logo_images"] = [{"asset": k} for k in logos]
    if kind in ("IMAGE", "VIDEO"):
        texts = (("headlines", "headline", HEADLINE_CHARS), ("descriptions", "description", LONG_CHARS),
                 *((("long_headlines", "long headline", LONG_CHARS),) if kind == "VIDEO" else ()))
        for key, what, chars in texts:
            values = _texts(a, key, what, chars, where, IMAGE_TEXTS if kind == "IMAGE" else VIDEO_TEXTS)
            if values:
                fields[f"{info}.{key}"] = values
    else:
        fields[f"{info}.headline"] = {"text": _text(a["headline"], f"{where}: the headline", HEADLINE_CHARS)}
        chars = CARD_CHARS if kind == "CAROUSEL" else LONG_CHARS
        fields[f"{info}.description"] = {"text": _text(a["description"], f"{where}: the description", chars)}
    if kind == "IMAGE":
        check_images({k: len(a.get(k) or []) for k in IMAGES}, where)
        for answer, (field, field_type) in IMAGES.items():
            if a.get(answer):
                fields[f"{info}.{field}"] = [{"asset": launch.image(e, field_type, f"{where}: image {i}",
                                                                    f"{ref}.{answer}[{i - 1}]")}
                                             for i, e in enumerate(a[answer], 1)]
    elif kind == "VIDEO":
        videos = _count(list(a["videos"]), "videos", VIDEOS, where)
        fields[f"{info}.videos"] = [{"asset": launch.video(v, f"{ref}.videos[{i}]")} for i, v in enumerate(videos)]
    elif kind == "CAROUSEL":
        fields[f"{info}.carousel_cards"] = _cards(launch, a, where, ref)

    return new_ad(launch, group_key, fields, f"{where} ({kind.lower()})", ref)


def new_ad(launch: Launch, group_key: str, fields: dict[str, Any], name: str, ref: str) -> list[ItemChange]:
    """A new ad (``fields`` relative to the ad group ad) after the new assets it uses, queued on ``launch.assets``."""
    # Asset references are sent but read back in another form: not compared.
    write_only = [p for p, v in fields.items() if (isinstance(v, list) and v and isinstance(v[0], dict) and "asset" in v[0])
                  or p.endswith(".asset") or (isinstance(v, dict) and "asset" in v)]
    item = ItemChange(resource="ad_group_ad", key=_rn(launch.cid, "adGroupAds", f"{group_key.rsplit('/', 1)[-1]}~"
                                                                                 f"{launch.ids.next()}"),
                      operation="CREATE", fields=fields, write_only=write_only, name=name, ref=ref)
    out = [*launch.assets, item]
    launch.assets.clear()
    return out


def _ad_group(launch: Launch, campaign_key: str, group: dict[str, Any], index: int, *, ad_group_level: bool | None,
              feed: bool | None) -> list[ItemChange]:
    """One ad group, its criteria and product groups, then its ads. ``ad_group_level`` and ``feed`` are None under an
    existing campaign."""
    cid = launch.cid
    require_object(group, "Ad group", index)
    a = _require("demand_gen_ad_group", group, f"Ad group '{group.get('name', '')}'")
    name = _text(a["name"], "An ad group name", NAME_CHARS)
    where, ref = f"ad group '{name}'", f"ad_groups[{index}]"
    ads = list(group.get("ads") or [])
    if not ads:
        raise ValueError(f"{where} needs at least one ad.")
    if group.get("radius_targets") or any(isinstance(loc, dict) for loc in a.get("locations") or []):
        raise ValueError(f"{where}: radius targeting is campaign level only; give location ids here, or set locations "
                         "once for the whole campaign.")
    if ad_group_level is False and (a.get("locations") or a.get("languages")):
        raise ValueError(f"{where}: the campaign sets locations and languages for all its ad groups; leave them out here.")
    key = _rn(cid, "adGroups", launch.ids.next())
    fields: dict[str, Any] = {"name": name, "campaign": campaign_key, "status": "PAUSED",
                              "optimized_targeting_enabled": settings.switch(a["optimized_targeting"], "optimized_targeting")}
    if fields["optimized_targeting_enabled"]:
        fields["exclude_demographic_expansion"] = settings.switch(a["exclude_demographic_expansion"], "exclude_demographic_expansion")
    controls = "demand_gen_ad_group_settings.channel_controls"
    if a["channels"] == "SELECTED":  # all seven are sent, as Google asks
        if not isinstance(a["selected_channels"], list | tuple):
            raise ValueError(f"{where}: selected_channels is a list of channels, e.g. [YOUTUBE_SHORTS, DISCOVER].")
        chosen = {str(c).lower() for c in a["selected_channels"]}
        if chosen - set(CHANNELS):
            raise ValueError(f"{where}: unknown channel {sorted(chosen - set(CHANNELS))[0]!r}; choose from "
                             f"{', '.join(c.upper() for c in CHANNELS)}.")
        fields.update({f"{controls}.selected_channels.{c}": c in chosen for c in CHANNELS})
    elif a["channels"] in ("ALL_CHANNELS", "ALL_OWNED_AND_OPERATED_CHANNELS"):
        fields[f"{controls}.channel_strategy"] = a["channels"]
    else:
        raise ValueError(f"{where}: channels is ALL_CHANNELS, ALL_OWNED_AND_OPERATED_CHANNELS or SELECTED.")
    items = [ItemChange(resource="ad_group", key=key, operation="CREATE", fields=fields, name=where, temp_id=True,
                        ref=ref)]

    def criterion(criterion_fields: dict[str, Any], label: str, item_ref: str = ref) -> None:
        items.append(_criterion(cid, launch.ids, key, "ad_group", {"status": "ENABLED", **criterion_fields},
                                f"{label} in {where}", "ad_group_criterion"))
        items[-1].ref = item_ref

    for loc in a.get("locations") or []:
        if str(loc).upper() != "ALL":
            criterion(settings.location(loc), f"location {loc}")
    for lang in a.get("languages") or []:
        criterion(settings.language(lang), f"language {lang}")
    for i, entry in enumerate(a.get("audiences") or []):
        given = [k for k in (*SEGMENTS, "lookalike") if isinstance(entry, dict) and entry.get(k)]
        if len(given) != 1:
            raise ValueError(f"{where}: audience {i + 1} names one segment: user_list, user_interest, custom_audience "
                             "(each with its id) or a new lookalike.")
        segment = given[0]
        if segment == "lookalike":  # a new user list, made in this request before the criterion that names it
            created = launch.lookalike(entry["lookalike"], f"{where}: audience {i + 1}")
            created.ref = f"{ref}.audiences[{i}]"
            items.append(created)
            criterion({"user_list.user_list": created.key}, f"audience {created.name}", created.ref)
            continue
        # The shared builder (D68); Demand Gen ad groups take no audience bid adjustment, so only the segment goes in.
        fields = settings.audience(cid, {segment: entry[segment]}, SEGMENTS, segment)
        ident = next(iter(fields.values())).rsplit("/", 1)[-1]
        criterion(fields, f"audience {segment.replace('_', ' ')} {ident}", f"{ref}.audiences[{i}]")
    for demo in a.get("demographics") or []:
        field, value = demographic(demo, where)
        criterion({field: value, "negative": True}, f"excluded {value.lower()}")
    has_product_ad = any(isinstance(ad, dict) and ad.get("kind") == "PRODUCT" for ad in ads)
    refused = Refusals()
    with refused.part(f"{ref}.product_groups"):
        if feed is False and a.get("product_groups"):
            raise ValueError(f"{where}: product groups need the campaign's product feed.")
        if feed is not False and (has_product_ad or a.get("product_groups")):  # none given is "All products"
            for item in listing_groups.ad_group_items(cid, launch.ids, key, a.get("product_groups"), manual_cpc=False):
                item.ref = f"{ref}.product_groups"
                items.append(item)
    for j, ad in enumerate(ads):
        with refused.part(f"{ref}.ads[{j}]"):
            if ad is not None and not isinstance(ad, dict):
                raise ValueError(f"Ad {j + 1} in {where} must be an object holding its answers.")
            items += _ad(launch, key, dict(ad or {}), f"ad {j + 1} in {where}", f"{ref}.ads[{j}]", feed=feed)
    refused.check()
    return items


def _campaign(launch: Launch, answers: dict[str, Any]) -> tuple[list[ItemChange], str, bool, bool]:
    """The campaign's items, its key, and whether it targets by ad group and has a product feed."""
    items, campaign_key, _name = campaign_items(launch.cid, launch.ids, answers, kind="demand_gen_campaign",
                                                channel_type="DEMAND_GEN", bidding=BIDDING, shared_budget_ok=False)
    a = _require("demand_gen_campaign", answers, "The campaign")
    refuse_lifecycle(a)
    fields = next(i for i in items if i.resource == "campaign").fields
    ad_group_level = settings.switch(a["upgraded_targeting"], "upgraded_targeting")
    feed = settings.switch(a["product_feed"], "product_feed")
    fields["demand_gen_campaign_settings.upgraded_targeting"] = ad_group_level
    if feed:
        fields["shopping_setting.merchant_id"] = int(_area.digits(a["merchant_id"], "The Merchant Center account"))
        fields.update(settings.fields(["feed_label"], a, launch.cid)[0])
    if a.get("view_through_optimization") is not None:
        fields.update(settings.fields(["view_through_optimization"], a, launch.cid)[0])
    return items, campaign_key, ad_group_level, feed


def build(cid: str, tree: dict[str, Any], check_cap: bool = True) -> list[ItemChange]:
    """The operations of a Demand Gen launch (``tree.BUILDERS["DEMAND_GEN"]``)."""
    launch = Launch(cid)
    groups = list(tree.get("ad_groups") or [])
    ad_group_level: bool | None = None
    feed: bool | None = None
    if tree.get("campaign_id"):
        campaign_key = _rn(cid, "campaigns", _area.digits(tree["campaign_id"], "campaign_id"))
        items: list[ItemChange] = []
        if not groups:
            raise ValueError("Give the ad groups to add to the campaign.")
    else:
        if not isinstance(tree.get("campaign"), dict):
            raise ValueError("Give the campaign's answers, or campaign_id to add ad groups to a campaign that exists.")
        if not groups:
            raise ValueError("A new Demand Gen campaign needs at least one ad group with an ad.")
        refused = Refusals()
        with refused.part("campaign"):
            items, campaign_key, ad_group_level, feed = _campaign(launch, tree["campaign"])
        refused.check()
    refused = Refusals()
    for index, group in enumerate(groups):
        with refused.part(f"ad_groups[{index}]"):
            items += _ad_group(launch, campaign_key, {} if group is None else group, index,
                               ad_group_level=ad_group_level, feed=feed)
    refused.check()
    if check_cap and operation_count(items) > MAX_OPERATIONS:
        raise ValueError(f"This launch is {operation_count(items):,} operations; Google takes at most 10,000 in one request.")
    return items
