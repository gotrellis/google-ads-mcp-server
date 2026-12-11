"""A Performance Max launch as the operations of one all-or-nothing request, in Google's order.

The tree is ``{"campaign": {...}, "asset_groups": [{...}]}`` (exactly one asset group with a new campaign, as Google's
interface allows), or ``{"campaign_id": "<digits>", "asset_groups": [...]}`` to add asset groups to a campaign that
exists (D63). The order is Google's (research/02 §5): the budget, every new asset, the campaign, its brand assets, its
goals and criteria, then each asset group with all its asset links in one block, its signals and its product filters.

Brand guidelines are on unless the person turns them off: the business name and logos then go on the campaign, else in
each asset group. A retail asset group with no asset of its own (feed-only) needs no final URL and no minimums; one
custom asset brings in the full set. Everything created is PAUSED; asset links and signals serve with their group.
"""

from __future__ import annotations

import re
from typing import Any

from ..tools import _area, _media
from ..tools._engine import ItemChange
from . import images, listing_groups, steps
from .tree import MAX_OPERATIONS, _Ids, _require, _rn, _text, _urls, campaign_items, operation_count

BIDDING = frozenset({"MAXIMIZE_CONVERSIONS", "MAXIMIZE_CONVERSION_VALUE"})
#: answer -> (field type, what one is called, (fewest, most), characters)
TEXTS = {
    "headlines": ("HEADLINE", "headline", (3, 15), 30),
    "long_headlines": ("LONG_HEADLINE", "long headline", (1, 5), 90),
    "descriptions": ("DESCRIPTION", "description", (2, 5), 90),
}
SHORT_DESCRIPTION_CHARS = 60
#: answer -> (field type, what one is called, (fewest, most)). Only field types a Performance Max asset group takes.
IMAGES = {
    "landscape_images": ("MARKETING_IMAGE", "landscape image", (1, 20)),
    "square_images": ("SQUARE_MARKETING_IMAGE", "square image", (1, 20)),
    "portrait_images": ("PORTRAIT_MARKETING_IMAGE", "portrait image", (0, 20)),
}
LOGOS = {"logos": ("LOGO", "square logo"), "landscape_logos": ("LANDSCAPE_LOGO", "landscape logo")}
MAX_LOGOS, BUSINESS_NAME_CHARS, MAX_VIDEOS, NAME_CHARS, PATH_CHARS = 5, 25, 15, 128, 15
MAX_SEARCH_THEMES, SEARCH_THEME_WORDS = 50, 10
#: Any of these in an asset group makes it a group with custom assets, which then needs Google's full set.
CUSTOM_ASSETS = (*TEXTS, *IMAGES, *LOGOS, "business_name", "videos")
#: answer -> Google's asset automation type (research/02 §2.3)
AUTOMATION = {
    "text_customization": "TEXT_ASSET_AUTOMATION",
    "final_url_expansion": "FINAL_URL_EXPANSION_TEXT_ASSET_AUTOMATION",
    "video_enhancement": "GENERATE_ENHANCED_YOUTUBE_VIDEOS",
    "image_enhancement": "GENERATE_IMAGE_ENHANCEMENT",
    "landing_page_images": "GENERATE_IMAGE_EXTRACTION",
    "sourced_videos": "AUTOMATED_VIDEO_CRAWL",
}
#: answer -> (the account goal's id answer, what the goal is called)
LIFECYCLE = {"customer_acquisition": ("new_customer_goal_id", "new-customer acquisition"),
             "retention": ("retention_goal_id", "retention")}
#: An audience signal's segment -> (its field in Google's AudienceSegment, resource-name segment)
SEGMENTS = {"user_list": ("user_list", "userLists"), "user_interest": ("user_interest_category", "userInterests"),
            "custom_audience": ("custom_audience", "customAudiences")}
_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")


def _id(key: str) -> str:
    return key.rsplit("/", 1)[-1]


class _Launch:
    """What one launch shares: temporary ids, and every new asset (sent before the campaign, so the asset links of an
    asset group stay one consecutive block). One asset per identical text, video or image bytes."""

    def __init__(self, cid: str) -> None:
        self.cid, self.ids = cid, _Ids()
        self.assets: list[ItemChange] = []
        self.made: dict[str, str] = {}  # text or video id -> asset key
        self.seen: dict[str, str] = {}  # image checksum -> asset key

    def _asset(self, token: str, fields: dict[str, Any], entity: str, ref: str) -> str:
        if token not in self.made:
            key = self.made[token] = _rn(self.cid, "assets", self.ids.next())
            self.assets.append(ItemChange(resource="asset", key=key, operation="CREATE", fields=fields, temp_id=True,
                                          entity=entity, name=f"{entity} '{token.split(':', 1)[1]}'", ref=ref))
        return self.made[token]

    def text(self, text: str, ref: str) -> str:
        return self._asset(f"text:{text}", {"text_asset.text": text}, "Text", ref)

    def video(self, value: Any, ref: str) -> str:
        video = _media.youtube_id(value)
        return self._asset(f"video:{video}", {"youtube_video_asset.youtube_video_id": video}, "YouTube video", ref)

    def image(self, entry: Any, field_type: str, what: str, ref: str) -> str:
        if not isinstance(entry, dict):
            raise ValueError(f"{what}: give an image as {{asset_id}} or {{image_base64, filename}}.")
        change, key = images.image_ref(self.cid, self.ids, entry, field_type, what, seen=self.seen)
        if change:
            change.ref = ref
            self.assets.append(change)
        return key


class _Links:
    """The asset links of one campaign or asset group, refusing the same asset twice in one field."""

    def __init__(self, launch: _Launch, owner_key: str, *, group: bool, where: str) -> None:
        self.launch, self.owner_key, self.group, self.where = launch, owner_key, group, where
        self.items: list[ItemChange] = []

    def add(self, asset_key: str, field_type: str, label: str, ref: str) -> None:
        resource, segment = ("asset_group_asset", "assetGroupAssets") if self.group else ("campaign_asset", "campaignAssets")
        key = _rn(self.launch.cid, segment, f"{_id(self.owner_key)}~{_id(asset_key)}~{field_type}")
        if any(item.key == key for item in self.items):
            raise ValueError(f"{self.where}: {label} is given twice.")
        owner = "asset_group" if self.group else "campaign"
        self.items.append(ItemChange(resource=resource, key=key, operation="CREATE", name=f"{label} in {self.where}",
                                     fields={owner: self.owner_key, "asset": asset_key, "field_type": field_type},
                                     ref=ref))


def _count(values: list, what: str, bounds: tuple[int, int], where: str, *, full: bool) -> None:
    if full and len(values) < bounds[0]:
        raise ValueError(f"{where}: {what}: {len(values)} of at least {bounds[0]}.")
    if len(values) > bounds[1]:
        raise ValueError(f"{where}: {what}: {len(values)}; the most is {bounds[1]}.")


def _brand(links: _Links, a: dict[str, Any], ref: str, *, required: bool) -> None:
    """Business name and logos (on the campaign with brand guidelines, else on each asset group)."""
    launch, where = links.launch, links.where
    if a.get("business_name"):
        links.add(launch.text(_text(a["business_name"], f"{where}: the business name", BUSINESS_NAME_CHARS), ref),
                  "BUSINESS_NAME", "business name", f"{ref}.business_name")
    elif required:
        raise ValueError(f"{where} needs a business name (up to {BUSINESS_NAME_CHARS} characters).")
    count = sum(len(a.get(key) or []) for key in LOGOS)
    if count > MAX_LOGOS:
        raise ValueError(f"{where}: {count} logos; the most is {MAX_LOGOS}, square and landscape together.")
    if required and not a.get("logos"):
        raise ValueError(f"{where} needs at least one square logo (1:1, at least 128x128).")
    for key, (field_type, label) in LOGOS.items():
        for i, entry in enumerate(a.get(key) or []):
            item_ref = f"{ref}.{key}[{i}]"
            links.add(launch.image(entry, field_type, f"{where}: {label} {i + 1}", item_ref), field_type,
                      f"{label} {i + 1}", item_ref)


def _campaign(launch: _Launch, answers: dict[str, Any], group: dict[str, Any]) -> tuple[list[ItemChange], str, bool, bool]:
    """The campaign's items in Google's order (its new assets come from ``launch.assets``), its key, and whether brand
    guidelines are on and it is retail."""
    head, campaign_key, _name = campaign_items(launch.cid, launch.ids, answers, kind="pmax_campaign",
                                               channel_type="PERFORMANCE_MAX", bidding=BIDDING, shared_budget_ok=False)
    a = _require("pmax_campaign", answers, "The campaign")
    for key, (goal_key, what) in LIFECYCLE.items():
        if a.get(key, "TARGET_ALL") == "TARGET_ALL":
            continue
        if not a.get(goal_key):
            raise ValueError(f"Bidding only for some customers needs the account's {what} goal: the account needs that "
                             f"goal set up first (Google Ads > Goals), then give its id as {goal_key}.")
        # ponytail: CampaignGoalConfig has no operation in GoogleAdsService.Mutate, so it can't ride the atomic launch;
        # a follow-up request after the launch is the upgrade path.
        raise ValueError(f"Google takes the {what} setting only on a campaign that already exists, in a request of its "
                         "own; launch with Google's default (bid equally) and change it on the campaign afterwards.")
    if a["text_customization"] == "OPTED_OUT" and a["final_url_expansion"] == "OPTED_IN":
        raise ValueError("Google can't turn text customization off while final URL expansion is on: turn final URL "
                         "expansion off too, or keep text customization on.")
    budget, campaign, rest = head[0], head[1], head[2:]  # campaign_items gives the new budget, then the campaign
    fields, brand_on, retail = campaign.fields, bool(a["brand_guidelines"]), bool(a.get("retail"))
    fields["brand_guidelines_enabled"] = brand_on
    fields["asset_automation_settings"] = [{"asset_automation_type": kind, "asset_automation_status": a[key]}
                                           for key, kind in AUTOMATION.items() if a.get(key)]
    campaign.write_only.append("asset_automation_settings")
    if retail:
        fields["shopping_setting.merchant_id"] = int(_area.digits(a["merchant_id"], "The Merchant Center account"))
        if a.get("feed_label"):
            fields["shopping_setting.feed_label"] = _text(a["feed_label"], "The feed label", 20)
        fields["pmax_campaign_settings.brand_targeting_overrides.ignore_exclusions_for_shopping_ads"] = bool(
            a.get("shopping_ads_on_excluded_brands"))
    colours = [a.get("main_color"), a.get("accent_color")]
    if any(colours):
        if not all(colours):
            raise ValueError("Brand colours: give both the main and the accent colour, or neither.")
        for colour in colours:
            if not _COLOUR.fullmatch(str(colour).strip()):
                raise ValueError(f"Brand colour {colour!r} must be #rrggbb (six hexadecimal digits).")
        fields["brand_guidelines.main_color"], fields["brand_guidelines.accent_color"] = (str(c).strip() for c in colours)
    if a.get("font"):
        fonts = [value for value, _ in steps.question("pmax_campaign", "font").options]
        if a["font"] not in fonts:
            raise ValueError(f"The brand font must be one of Google's: {', '.join(fonts)}.")
        fields["brand_guidelines.predefined_font_family"] = a["font"]
    links = _Links(launch, campaign_key, group=False, where="The campaign")
    if brand_on:
        feed_only = retail and not any(group.get(k) for k in CUSTOM_ASSETS)
        _brand(links, a, "campaign", required=not feed_only)
    for item in links.items:
        item.ref = "campaign"
    return [budget, campaign, *links.items, *rest], campaign_key, brand_on, retail


def _signals(launch: _Launch, group_key: str, a: dict[str, Any], where: str, ref: str) -> list[ItemChange]:
    cid, out = launch.cid, []

    def signal(fields: dict[str, Any], name: str, item_ref: str) -> None:
        out.append(ItemChange(resource="asset_group_signal", key=_rn(cid, "assetGroupSignals", f"{_id(group_key)}~{launch.ids.next()}"),
                              operation="CREATE", fields={"asset_group": group_key, **fields}, name=f"{name} in {where}",
                              ref=item_ref))

    themes = list(a.get("search_themes") or [])
    _count(themes, "search themes", (0, MAX_SEARCH_THEMES), where, full=False)
    for i, theme in enumerate(themes):
        text = _text(theme, f"{where}: search theme {i + 1}", 80)
        if len(text.split()) > SEARCH_THEME_WORDS:
            raise ValueError(f"{where}: search theme '{text[:40]}' has {len(text.split())} words; the most is "
                             f"{SEARCH_THEME_WORDS} words.")
        signal({"search_theme.text": text}, f"search theme '{text}'", f"{ref}.search_themes[{i}]")
    for i, entry in enumerate(a.get("audience_signals") or []):
        given = [k for k in (*SEGMENTS, "audience") if isinstance(entry, dict) and entry.get(k)]
        if len(given) != 1:
            raise ValueError(f"{where}: audience signal {i + 1} names one segment: user_list, user_interest, "
                             "custom_audience or audience, with its id.")
        kind, ident, item_ref = given[0], _area.digits(entry[given[0]], given[0]), f"{ref}.audience_signals[{i}]"
        if kind == "audience":
            audience = _rn(cid, "audiences", ident)
        else:  # a signal takes an Audience: one scoped to this asset group, made of the one segment
            field, segment = SEGMENTS[kind]
            audience = _rn(cid, "audiences", launch.ids.next())
            out.append(ItemChange(
                resource="audience", key=audience, operation="CREATE", temp_id=True, ref=item_ref,
                fields={"scope": "ASSET_GROUP", "asset_group": group_key, "dimensions": [
                    {"audience_segments": {"segments": [{kind: {field: _rn(cid, segment, ident)}}]}}]},
                write_only=["dimensions"], name=f"audience of {kind.replace('_', ' ')} {ident} for {where}"))
        signal({"audience.audience": audience}, f"audience signal {kind.replace('_', ' ')} {ident}", item_ref)
    return out


def _asset_group(launch: _Launch, campaign_key: str, group: dict[str, Any], index: int, *, brand_on: bool | None,
                 retail: bool | None) -> list[ItemChange]:
    """One asset group, its asset links (one block), audiences, signals and product filters. ``brand_on`` / ``retail``
    are None under an existing campaign (not read): Google's preview then has the last word on them."""
    a = _require("pmax_asset_group", group, f"Asset group '{group.get('name', '')}'")
    name = _text(a["name"], "An asset group name", NAME_CHARS)
    where, ref = f"asset group '{name}'", f"asset_groups[{index}]"
    full = retail is False or any(a.get(k) for k in CUSTOM_ASSETS)  # a feed-only retail group needs none of it
    key = _rn(launch.cid, "assetGroups", launch.ids.next())
    fields: dict[str, Any] = {"name": name, "campaign": campaign_key, "status": "PAUSED"}
    if a.get("path2") and not a.get("path1"):
        raise ValueError(f"{where}: path 2 needs path 1.")
    for path in ("path1", "path2"):
        if a.get(path):
            fields[path] = _text(a[path], f"{where}: {path}", PATH_CHARS)
    links = _Links(launch, key, group=True, where=where)
    for answer, (field_type, label, bounds, chars) in TEXTS.items():
        values = [_text(v, f"{where}: {label} {i + 1}", chars) for i, v in enumerate(a.get(answer) or [])]
        _count(values, f"{label}s", bounds, where, full=full)
        for i, text in enumerate(values):
            links.add(launch.text(text, ref), field_type, f"{label} '{text}'", f"{ref}.{answer}[{i}]")
    descriptions = a.get("descriptions") or []
    if full and not any(len(str(d).strip()) <= SHORT_DESCRIPTION_CHARS for d in descriptions):
        raise ValueError(f"{where}: at least one description must be {SHORT_DESCRIPTION_CHARS} characters or fewer.")
    for answer, (field_type, label, bounds) in IMAGES.items():
        entries = list(a.get(answer) or [])
        _count(entries, f"{label}s", bounds, where, full=full)
        for i, entry in enumerate(entries):
            item_ref = f"{ref}.{answer}[{i}]"
            links.add(launch.image(entry, field_type, f"{where}: {label} {i + 1}", item_ref), field_type,
                      f"{label} {i + 1}", item_ref)
    brand_given = any(a.get(k) for k in ("business_name", *LOGOS))
    if brand_on and brand_given:
        raise ValueError(f"{where}: the business name and logos go on the campaign while its brand guidelines are on.")
    if brand_on is not True:
        _brand(links, a, ref, required=brand_on is False and full)
    videos = list(a.get("videos") or [])
    _count(videos, "videos", (0, MAX_VIDEOS), where, full=False)
    for i, video in enumerate(videos):
        links.add(launch.video(video, ref), "YOUTUBE_VIDEO", f"video {i + 1}", f"{ref}.videos[{i}]")

    if full or a.get("final_urls"):
        fields["final_urls"] = _urls(a.get("final_urls"), where)
    items = [ItemChange(resource="asset_group", key=key, operation="CREATE", fields=fields, temp_id=True, name=where,
                        ref=ref), *links.items, *_signals(launch, key, a, where, ref)]
    filters = a.get("listing_filters")
    if retail is False and filters:
        raise ValueError(f"{where}: product filters need a Merchant Center feed; turn on retail for the campaign.")
    if retail or filters:  # a retail group serves only with a filter tree: none given is "All products"
        for item in listing_groups.asset_group_items(launch.cid, launch.ids, key, filters):
            item.ref = f"{ref}.listing_filters"
            items.append(item)
    return items


def build(cid: str, tree: dict[str, Any], check_cap: bool = True) -> list[ItemChange]:
    """The operations of a Performance Max launch (``tree.BUILDERS["PERFORMANCE_MAX"]``)."""
    launch = _Launch(cid)
    groups = list(tree.get("asset_groups") or [])
    if tree.get("campaign_id"):
        campaign_key = _rn(cid, "campaigns", _area.digits(tree["campaign_id"], "campaign_id"))
        head: list[ItemChange] = []
        brand_on: bool | None = None
        retail: bool | None = None
        if not groups:
            raise ValueError("Give the asset groups to add to the campaign.")
    else:
        if not isinstance(tree.get("campaign"), dict):
            raise ValueError("Give the campaign's answers, or campaign_id to add asset groups to a campaign that exists.")
        if len(groups) != 1:
            raise ValueError(f"A new Performance Max campaign takes exactly one asset group ({len(groups)} given); add "
                             "more once it exists.")
        head, campaign_key, brand_on, retail = _campaign(launch, tree["campaign"], groups[0])
    children: list[ItemChange] = []
    for index, group in enumerate(groups):
        children += _asset_group(launch, campaign_key, group, index, brand_on=brand_on, retail=retail)
    items = [*head[:1], *launch.assets, *head[1:], *children] if head else [*launch.assets, *children]
    if check_cap and operation_count(items) > MAX_OPERATIONS:
        raise ValueError(f"This launch is {operation_count(items):,} operations; Google takes at most 10,000 in one request.")
    return items
