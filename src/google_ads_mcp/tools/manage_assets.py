"""Tool: manage_assets — sitelinks, callouts, structured snippets, promotions, price lists, calls, lead forms, business
names, images, logos, YouTube videos and page feeds: added to, paused on or removed from the account, a campaign, an
ad group or a Performance Max asset group, and edited in place where Google allows it.

A new asset and its link are one all-or-nothing request (the link refers to the new asset by a temporary id). Removing
takes the link away; the asset itself stays in the account's asset library. An edit (UPDATE) changes the asset itself,
so it keeps its history and every place it is linked shows the change. Google never changes an image, a YouTube video
or a business name once made: those are replaced (a new one added, the old link removed). Google's field type for an
image or logo follows its shape (``_media``), so nobody picks "square" or "landscape". The fields of each kind come
from ``settings``, the same builders a launch uses.
"""

from __future__ import annotations

import hashlib
import itertools
from collections import Counter
from typing import Any

from mcp.types import TextContent, Tool

from .. import settings
from . import _area, _engine, _media, _planning
from ._engine import ItemChange

SIMPLE_LEVELS = ("ACCOUNT", "CAMPAIGN", "AD_GROUP")
#: kind -> (Google's field type, what a person calls one, the levels it goes on)
LINKED = {
    "SITELINK": ("SITELINK", "sitelink", SIMPLE_LEVELS),
    "CALLOUT": ("CALLOUT", "callout", SIMPLE_LEVELS),
    "SNIPPET": ("STRUCTURED_SNIPPET", "snippet", SIMPLE_LEVELS),
    "PROMOTION": ("PROMOTION", "promotion", SIMPLE_LEVELS),
    "PRICE": ("PRICE", "price list", SIMPLE_LEVELS),
    "CALL": ("CALL", "call asset", SIMPLE_LEVELS),
    "LEAD_FORM": ("LEAD_FORM", "lead form", ("CAMPAIGN",)),
    "BUSINESS_NAME": ("BUSINESS_NAME", "business name", ("ACCOUNT", "CAMPAIGN")),
}
MEDIA_KINDS = ("IMAGE", "LOGO", "VIDEO")
#: ASSET: an asset already in the account, linked to an asset group as any Google field type (headline, description...).
#: PAGE_FEED: a Performance Max URL list (an asset set of pages).
KINDS = (*LINKED, *MEDIA_KINDS, "ASSET", "PAGE_FEED")
LEVELS = ("ACCOUNT", "CAMPAIGN", "AD_GROUP", "ASSET_GROUP")
ACTIONS = ("ADD", "REMOVE", "UPDATE", "PAUSE", "ENABLE")
REPLACE = "replace it: add a new one and remove the old link"
#: Inputs that would change what an image or video is (Google never does).
MEDIA_CONTENT = ("image_base64", "image_upload_id", "youtube_video_id")
GROUP_PAUSE = ("To pause an asset in an asset group, use manage_asset_groups (action PAUSE or ENABLE with asset_id and "
               "field_type); here it can only be removed.")
MAX_IMAGE_BYTES, CHAT_ONLY = _media.MAX_IMAGE_BYTES, _media.CHAT_ONLY
#: An asset group's image and logo field types, and what a person calls the ones it must keep (brand guidelines off).
GROUP_IMAGES = ("MARKETING_IMAGE", "SQUARE_MARKETING_IMAGE", "PORTRAIT_MARKETING_IMAGE")
GROUP_LOGOS = ("LOGO", "LANDSCAPE_LOGO")
GROUP_MINIMUMS = {"MARKETING_IMAGE": "landscape image", "SQUARE_MARKETING_IMAGE": "square image", "LOGO": "logo"}
MAX_GROUP_IMAGES, MAX_GROUP_LOGOS, MAX_SEARCH_IMAGES = 20, 5, _media.MAX_SEARCH_IMAGES
NO_SPEND = ("Google shows images only on accounts at least 60 days old with Search spend in the last 30 days and a good "
            "policy history; this campaign has had no spend, so they may not show yet.")
BRAND_LOGO = "This campaign uses brand guidelines, so its logo is set on the campaign, not the asset group."
_ASSET_READS = ["name", "image_asset.full_size.url", "image_asset.full_size.width_pixels",
                "image_asset.full_size.height_pixels", "youtube_video_asset.youtube_video_id",
                "youtube_video_asset.youtube_video_title"]
#: A changed field (its whole path, or its last part) -> what a person calls it on the card; "" leaves it off.
FIELD_WORDS = {
    "link_text": "sitelink text", "description1": "description 1", "description2": "description 2",
    "final_urls": "landing page", "final_mobile_urls": "mobile landing page", "tracking_url_template": "tracking template",
    "final_url_suffix": "final URL suffix", "url_custom_parameters": "custom parameters", "callout_text": "callout",
    "start_date": "start date", "end_date": "end date", "ad_schedule_targets": "days and hours",
    "promotion_target": "item on promotion", "occasion": "occasion", "percent_off": "discount", "currency_code": "",
    "promotion_asset.money_amount_off.amount_micros": "discount", "discount_modifier": "discount up to",
    "promotion_asset.orders_over_amount.amount_micros": "on orders over", "promotion_code": "promotion code",
    "redemption_start_date": "redeem from", "redemption_end_date": "redeem until", "language_code": "language",
    "terms_and_conditions_text": "terms", "terms_and_conditions_uri": "terms page", "price_asset.type_": "price type",
    "price_qualifier": "price qualifier", "price_offerings": "prices", "country_code": "country",
    "phone_number": "phone number", "call_conversion_reporting_state": "call conversions",
    "call_conversion_action": "conversion action", "call_to_action_type": "button",
    "call_to_action_description": "button description", "privacy_policy_url": "privacy policy", "fields": "asks for",
    "custom_question_fields": "custom questions", "post_submit_headline": "headline after sending",
    "post_submit_description": "description after sending", "post_submit_call_to_action_type": "button after sending",
    "desired_intent": "lead quality", "background_image_asset": "background image", "text_asset.text": "business name",
    "page_url": "page", "synthetic_content_info.advertiser_attestation.status": "made with AI",
    "synthetic_content_info.advertiser_attestation.source": "",
    "structured_snippet_asset.header": "header", "type_": "",
}
#: Google's words for the choices on an asset, as a person reads them.
CHOICE_WORDS = {**{v: _engine._enum_words(v) for v in (*settings.PROMOTION_OCCASIONS, *settings.PRICE_TYPES,
                                                        *settings.PRICE_QUALIFIERS, *settings.CALL_CONVERSIONS,
                                                        *settings.LEAD_FORM_ACTIONS, *settings.LEAD_FORM_AFTER,
                                                        *settings.LEAD_FORM_INTENTS)},
                "UP_TO": "Yes", "IS_SYNTHETIC": "Yes", "NOT_SYNTHETIC": "No"}

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {
    "Asset": frozenset({
        "name", "final_urls", "final_mobile_urls", "tracking_url_template", "final_url_suffix", "url_custom_parameters",
        "sitelink_asset", "callout_asset", "structured_snippet_asset", "call_asset", "price_asset",
        "promotion_asset.promotion_target", "promotion_asset.discount_modifier", "promotion_asset.redemption_start_date",
        "promotion_asset.redemption_end_date", "promotion_asset.occasion", "promotion_asset.language_code",
        "promotion_asset.start_date", "promotion_asset.end_date", "promotion_asset.ad_schedule_targets",
        "promotion_asset.terms_and_conditions_text", "promotion_asset.terms_and_conditions_uri",
        "promotion_asset.percent_off", "promotion_asset.money_amount_off", "promotion_asset.promotion_code",
        "promotion_asset.orders_over_amount",
        *(f"lead_form_asset.{f}" for f in (
            "business_name", "call_to_action_type", "call_to_action_description", "headline", "description",
            "privacy_policy_url", "post_submit_headline", "post_submit_description", "fields", "custom_question_fields",
            "post_submit_call_to_action_type", "background_image_asset", "desired_intent")),
        "page_feed_asset", "synthetic_content_info.advertiser_attestation"}),
    "CampaignAsset": frozenset({"status"}),
    "AdGroupAsset": frozenset({"status"}),
    "CustomerAsset": frozenset({"status"}),
}

TOOL = Tool(
    name="manage_assets",
    description=(
        "Sitelinks, callouts, snippets, promotions, price lists, calls, lead forms, business names, images, logos, "
        "YouTube videos and page feeds. items: [{kind, action ADD/UPDATE/PAUSE/ENABLE/REMOVE, level ACCOUNT/CAMPAIGN/"
        "AD_GROUP/ASSET_GROUP, campaign_id?, ad_group_id?, asset_group_id?, asset_id?, ...}]. ADD a new one with its "
        "fields (the launch's keys): SITELINK link_text (<= 25), final_urls, description1/2 (<= 35, both or neither); "
        "CALLOUT callout_text (<= 25); SNIPPET header (Google's header, e.g. Brands, Styles) and values (3-10, each <= 25); "
        "PROMOTION promotion_target (<= 20), percent_off (20 = 20%) or money_amount_off (account currency; a promotion "
        "never switches between the two in place: ADD the new one and REMOVE the old link in the same call), up_to?, "
        "occasion?, promotion_code (<= 15) or orders_over_amount?, redemption_start_date/end_date?, final_urls; PRICE "
        "price_type (e.g. BRANDS, PRODUCT_CATEGORIES), price_qualifier?, language_code, offers (3-8 {header, "
        "description <= 25, price, unit?, final_url}); CALL country_code, phone_number, call_conversions?, "
        "conversion_action_id?; LEAD_FORM (campaign only) business_name, call_to_action_type, call_to_action_description, "
        "headline, description, privacy_policy_url, fields (e.g. FULL_NAME, EMAIL), custom_questions?, post_submit_*?; "
        "BUSINESS_NAME business_name (<= 25; account or campaign; a Performance Max campaign only with brand "
        "guidelines). Sitelinks, callouts and promotions take start_date, end_date (YYYY-MM-DD) and schedule ([{day, "
        "start_hour, end_hour}]); sitelinks and promotions take tracking_template, final_url_suffix, custom_parameters. "
        "IMAGE/LOGO an image the user attached in chat (PNG/JPEG <= 5120 KB; the shape decides square, landscape or "
        "portrait); VIDEO youtube_video_id (a YouTube link or id; Public or Unlisted). ADD with asset_id places an "
        "existing asset (find images and videos with list_media). Search campaigns and ad groups take images (<= 20 per "
        "campaign) and a campaign or account logo, never videos; Performance Max asset groups take images, logos and "
        "videos, and ASSET (asset_id + field_type, e.g. HEADLINE) for any other existing asset. An asset Google made "
        "automatically (asset.source AUTOMATICALLY_CREATED) can't be linked. ACCOUNT + IMAGE/VIDEO only adds it to the "
        "library. UPDATE (asset_id + only the fields to change) edits the asset in place, keeping its history, wherever "
        "it is linked; name renames it; ai_generated (true/false) declares an image or video made with AI. Google "
        "never changes an image, video or business name: replace it (ADD the new one, REMOVE the old link, one call). "
        "PAUSE/ENABLE (asset_id) a link on the account, a campaign or an ad group. REMOVE (asset_id) unlinks it; an "
        "asset group must keep a landscape image, a square image and a logo, so replace one in the same call. "
        "PAGE_FEED (Performance Max URL lists; level ACCOUNT or CAMPAIGN): ADD name + urls makes a feed, ADD "
        "asset_set_id + urls adds pages, level CAMPAIGN uses it on the campaign; REMOVE asset_set_id + asset_id takes a "
        "page out, REMOVE at level CAMPAIGN takes the feed off; UPDATE asset_id + page_url/labels." + _area.PREVIEW_NOTE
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
                        "action": {"type": "string", "enum": list(ACTIONS)},
                        "level": {"type": "string", "enum": list(LEVELS)},
                        "campaign_id": {"type": "string"},
                        "ad_group_id": {"type": "string"},
                        "asset_group_id": {"type": "string"},
                        "asset_id": {"type": "string"},
                        "asset_set_id": {"type": "string", "description": "PAGE_FEED: the page feed."},
                        "field_type": {"type": "string", "description": "ASSET only: Google's field type, e.g. HEADLINE."},
                        "name": {"type": "string", "description": "An asset's or a new page feed's name."},
                        "image_base64": {"type": "string", "description": "A new image's file, base64; filled by the client."},
                        "image_filename": {"type": "string"},
                        "youtube_video_id": {"type": "string", "description": "A YouTube link or 11-character id."},
                        "ai_generated": {"type": "boolean"},
                        "link_text": {"type": "string"},
                        "final_urls": {"type": "array", "items": {"type": "string"}},
                        "final_url": {"type": "string", "description": "One landing page (same as final_urls)."},
                        "final_mobile_urls": {"type": "array", "items": {"type": "string"}},
                        "description1": {"type": "string"},
                        "description2": {"type": "string"},
                        "callout_text": {"type": "string"},
                        "header": {"type": "string"},
                        "values": {"type": "array", "items": {"type": "string"}},
                        "start_date": {"type": "string"},
                        "end_date": {"type": "string"},
                        "schedule": {"type": "array", "items": {"type": "object"}},
                        "tracking_template": {"type": "string"},
                        "final_url_suffix": {"type": "string"},
                        "custom_parameters": {"type": "array", "items": {"type": "object"}},
                        "promotion_target": {"type": "string"},
                        "percent_off": {"type": "number"},
                        "money_amount_off": {"type": "number"},
                        "up_to": {"type": "boolean"},
                        "occasion": {"type": "string"},
                        "promotion_code": {"type": "string"},
                        "orders_over_amount": {"type": "number"},
                        "language_code": {"type": "string"},
                        "redemption_start_date": {"type": "string"},
                        "redemption_end_date": {"type": "string"},
                        "terms_and_conditions_text": {"type": "string"},
                        "terms_and_conditions_url": {"type": "string"},
                        "price_type": {"type": "string"},
                        "price_qualifier": {"type": "string"},
                        "offers": {"type": "array", "items": {"type": "object"}},
                        "country_code": {"type": "string"},
                        "phone_number": {"type": "string"},
                        "call_conversions": {"type": "string"},
                        "conversion_action_id": {"type": "string"},
                        "business_name": {"type": "string"},
                        "call_to_action_type": {"type": "string"},
                        "call_to_action_description": {"type": "string"},
                        "headline": {"type": "string"},
                        "description": {"type": "string"},
                        "privacy_policy_url": {"type": "string"},
                        "fields": {"type": "array", "items": {"type": "string"}},
                        "custom_questions": {"type": "array", "items": {"type": "object"}},
                        "post_submit_headline": {"type": "string"},
                        "post_submit_description": {"type": "string"},
                        "post_submit_call_to_action_type": {"type": "string"},
                        "desired_intent": {"type": "string"},
                        "background_image_asset_id": {"type": "string"},
                        "urls": {"type": "array", "items": {"type": "string"}, "description": "PAGE_FEED: pages."},
                        "page_url": {"type": "string"},
                        "labels": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["kind", "action", "level"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _fields(kind: str, item: dict[str, Any], cid: str, currency: str, partial: bool) -> tuple[dict[str, Any], str]:
    """One asset's fields and what it says, through the builder a launch uses."""
    if item.get("final_url") and not item.get("final_urls"):
        item = {**item, "final_urls": [item["final_url"]]}
    if kind == "SITELINK":
        return settings.sitelink(item, partial)
    if kind == "CALLOUT":
        return settings.callout(item, partial)
    if kind == "SNIPPET":
        values = [str(v) for v in item.get("values") or []]
        return settings.snippet(item, partial), f"{item.get('header') or 'Snippet'}: {', '.join(values)}"
    if kind == "PROMOTION":
        return settings.promotion(item, currency, partial)
    if kind == "PRICE":
        return settings.price(item, currency, partial)
    if kind == "CALL":
        return settings.call(item, cid, partial)
    if kind == "LEAD_FORM":
        return settings.lead_form(item, cid, partial)
    return settings.business_name(item.get("business_name") or item.get("text"))


def _asset_change(key: str, operation: str, fields: dict[str, Any], entity: str, name: str = "", **extra: Any) -> ItemChange:
    """A new or changed asset, its lines in a person's words."""
    labels = {}
    for path in fields:
        word = FIELD_WORDS.get(path, FIELD_WORDS.get(path.rsplit(".", 1)[-1]))
        if word is not None:
            labels[path] = word
    return ItemChange(resource="asset", key=key, operation=operation, fields=fields, entity=entity, name=name,
                      labels=labels, shown_as=dict(CHOICE_WORDS),
                      write_only=[p for p in ("url_custom_parameters",) if p in fields], **extra)


LEAD_FORM_REORDER = ("Google only reorders a lead form's questions; to add or remove one, replace the form: add a new "
                     "one and remove the old link.")


def _input_types(fields: Any) -> list[str]:
    return sorted(str(f.get("input_type") if isinstance(f, dict) else getattr(f, "input_type", f)) for f in fields or [])


def _update(client: Any, cid: str, item: dict[str, Any], kind: str, currency: str) -> tuple[ItemChange, _area.Parts]:
    """An asset changed in place (it keeps its id and history), or refused in words where Google never changes it."""
    asset = f"customers/{cid}/assets/{_area.digits(item.get('asset_id'), 'asset_id')}"
    word = LINKED[kind][1] if kind in LINKED else {"PAGE_FEED": "page feed URL", "ASSET": "asset"}.get(kind, kind.lower())
    fields: dict[str, Any] = {}
    if kind in (*MEDIA_KINDS, "BUSINESS_NAME"):
        if kind == "BUSINESS_NAME" or any(item.get(k) for k in MEDIA_CONTENT) or not {"name", "ai_generated"} & set(item):
            raise ValueError(f"Google doesn't change a {word} once it is made; {REPLACE}.")
        fields.update(_attested(item))
    elif kind == "PAGE_FEED":
        fields = settings.page_feed(item, partial=True)
    elif kind in LINKED:
        fields = _fields(kind, item, cid, currency, partial=True)[0]
        if "lead_form_asset.fields" in fields:
            read = _area.current(client, cid, "asset", asset, ["lead_form_asset.fields"])
            if not read:
                raise ValueError(f"Lead form {asset.rsplit('/', 1)[-1]} was not found in this account.")
            if _input_types(read.get("lead_form_asset.fields")) != _input_types(fields["lead_form_asset.fields"]):
                raise ValueError(LEAD_FORM_REORDER)
    else:
        raise ValueError("Say which kind of asset it is (SITELINK, CALLOUT, PROMOTION...) to change it.")
    if item.get("name"):
        fields["name"] = str(item["name"]).strip()
    if not fields:
        raise ValueError(f"Give the {word}'s fields to change (only those), with its asset_id.")
    entity = word[:1].upper() + word[1:]
    return _asset_change(asset, "UPDATE", fields, entity), [(asset, entity)]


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

    def campaign(self, campaign: str) -> dict[str, Any]:
        """A campaign's type and whether it uses brand guidelines."""
        if campaign not in self.seen:
            self.seen[campaign] = _area.current(self.client, self.cid, "campaign", campaign,
                                                ["advertising_channel_type", "brand_guidelines_enabled"])
        return self.seen[campaign]

    def channel(self, campaign: str) -> str:
        return str(self.campaign(campaign).get("advertising_channel_type") or "")

    def _rows(self, query: str) -> list[Any]:
        service = self.client.get_service("GoogleAdsService")
        return list(_planning.with_retry(lambda: service.search(customer_id=self.cid, query=query)))

    def group_campaign(self, group: str) -> tuple[str, bool, bool]:
        """(the asset group's campaign, whether that campaign uses brand guidelines, whether it is retail)."""
        key = ("group", group)
        if key not in self.seen:
            campaign = str(_area.current(self.client, self.cid, "asset_group", group, ["campaign"]).get("campaign") or "")
            now = _area.current(self.client, self.cid, "campaign", campaign,
                                ["brand_guidelines_enabled", "shopping_setting.merchant_id"]) if campaign else {}
            self.seen[key] = (campaign, bool(now.get("brand_guidelines_enabled")), bool(now.get("shopping_setting.merchant_id")))
        return self.seen[key]

    def group_counts(self, group: str) -> Counter:
        rows = self._rows(f"SELECT asset_group_asset.field_type, asset_group_asset.asset FROM asset_group_asset WHERE "
                          f"asset_group_asset.asset_group = '{group}' AND asset_group_asset.status != 'REMOVED'")
        return Counter(_engine._plain(r.asset_group_asset.field_type) for r in rows if getattr(r, "asset_group_asset", None))

    def campaign_images(self, campaign: str) -> int:
        rows = self._rows(f"SELECT campaign_asset.asset FROM campaign_asset WHERE campaign_asset.campaign = '{campaign}' AND "
                          "campaign_asset.field_type = 'AD_IMAGE' AND campaign_asset.status != 'REMOVED'")
        return sum(1 for r in rows if getattr(r, "campaign_asset", None))

    def spend(self, campaign: str) -> int | None:
        """The campaign's cost over the last 30 days in micros (Google leaves out days with none); None if unreadable."""
        try:
            rows = self._rows(f"SELECT metrics.cost_micros FROM campaign WHERE campaign.resource_name = '{campaign}' AND "
                              "segments.date DURING LAST_30_DAYS")
        except Exception:
            return None
        return sum(int(getattr(getattr(r, "metrics", None), "cost_micros", 0) or 0) for r in rows)

    def ad_group_campaign(self, ad_group: str) -> str:
        return str(_area.current(self.client, self.cid, "ad_group", ad_group, ["campaign"]).get("campaign") or "")

    def asset(self, asset: str) -> dict[str, Any]:
        if asset not in self.seen:
            now = _area.current(self.client, self.cid, "asset", asset, _ASSET_READS)
            if not now:
                raise ValueError(f"Asset {asset.rsplit('/', 1)[-1]} was not found in this account.")
            self.seen[asset] = now
        return self.seen[asset]


def _status(resource: str, key: str, action: str, entity: str) -> ItemChange:
    """A link paused or turned back on."""
    return ItemChange(resource=resource, key=key, operation="UPDATE", entity=entity,
                      fields={"status": "PAUSED" if action == "PAUSE" else "ENABLED"})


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


def _attested(item: dict[str, Any]) -> dict[str, str]:
    """The advertiser's made-with-AI answer; Google refuses a status without its source ("The field's value is invalid")."""
    if item.get("ai_generated") is None:
        return {}
    return {"synthetic_content_info.advertiser_attestation.status": "IS_SYNTHETIC" if item["ai_generated"] else "NOT_SYNTHETIC",
            "synthetic_content_info.advertiser_attestation.source": "ADVERTISER_ATTESTED"}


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
            data = _media.image_bytes(item)
            size = _media.image_size(data)
            if size is None:
                raise ValueError("The image must be a PNG or JPEG.")
            name = str(item.get("name") or item.get("image_filename") or "image")
            fields = {"name": name, "image_asset.data": data}
            info = {"image_asset.full_size.width_pixels": size[0], "image_asset.full_size.height_pixels": size[1]}
            # The same file twice in one call is one new asset, placed twice (and sent to Google once).
            digest = ("image", hashlib.sha256(data).hexdigest())
            if digest in reads.seen:
                asset = reads.seen[digest]
                fields = {}
            else:
                reads.seen[digest] = asset
        if fields:
            fields.update(_attested(item))
        new = None if not fields else ItemChange(resource="asset", key=asset, operation="CREATE", fields=fields, temp_id=True, entity=kind.title(),
                         name=f'{kind.title()} "{name}"', write_only=["image_asset.data"],
                         labels={"image_asset.data": "", "name": "name", "youtube_video_asset.youtube_video_id": "YouTube video",
                                 "synthetic_content_info.advertiser_attestation.status": "made with AI",
                                 "synthetic_content_info.advertiser_attestation.source": ""},
                         shown_as=dict(CHOICE_WORDS))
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
        if action != "ADD":
            raise ValueError(f"An image or video in the account library has no link to {action.lower()}; "
                             f"{action.lower()} it on a campaign or asset group instead.")
        if new is None and "-" in asset.rsplit("/", 1)[-1]:
            return None, None, None, entry  # the same new image again: already added by an earlier item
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
        # An image placed before today's minimums can still be taken out or paused.
        field_type = _media.field_type_for(kind, _place(kind, level, item, cid, reads), width, height, minimum=action == "ADD")
        shape = f" ({_shape_word(width, height)})"
    link_resource, parent, segment, place = _parent(cid, item, level)
    where = " in " if level == "ASSET_GROUP" else " on "
    warnings = []
    if kind == "LOGO" and level == "ASSET_GROUP":
        campaign, brand_guidelines, _ = reads.group_campaign(parent["asset_group"])
        if brand_guidelines:
            link_resource, parent, place, where = "campaign_asset", {"campaign": campaign}, (campaign, "campaign"), " on "
            segment, warnings = f"campaignAssets/{campaign.rsplit('/', 1)[-1]}~", [BRAND_LOGO]
    parts: _area.Parts = [label, shape, where, place]
    key = f"customers/{cid}/{segment}{asset.rsplit('/', 1)[-1]}~{field_type}"
    if action == "REMOVE":
        link = ItemChange(resource=link_resource, key=key, operation="REMOVE", entity=f"{kind.title()} link",
                          name=f"{kind.title()} link", reads=["status"], warnings=warnings)
    elif action in ("PAUSE", "ENABLE"):
        if link_resource == "asset_group_asset":
            raise ValueError(GROUP_PAUSE)
        link = _status(link_resource, key, action, f"{kind.title()} link")
        link.warnings = warnings
    else:
        link = ItemChange(resource=link_resource, key=f"{asset}/link-{index}", operation="CREATE",
                          fields={**parent, "asset": asset, "field_type": field_type}, entity=f"{kind.title()} link",
                          name=f"{kind.title()} link", labels={"field_type": ""}, warnings=warnings)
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
    if action in ("PAUSE", "ENABLE"):
        raise ValueError(GROUP_PAUSE)
    if action == "REMOVE":
        change = ItemChange(resource="asset_group_asset", key=f"customers/{cid}/assetGroupAssets/{group_id}~{asset_id}~{field_type}",
                            operation="REMOVE", entity="Asset group asset", name=f"Asset {asset_id}", reads=["status"])
        return change, [(asset, "Asset"), f" ({field_type.lower()}) in ", (group, "asset group")]
    change = ItemChange(resource="asset_group_asset", key=f"{group}/new-{index}", operation="CREATE",
                        fields={"asset_group": group, "asset": asset, "field_type": field_type}, entity="Asset group asset",
                        name=f"Asset {asset_id}", labels={"field_type": ""})
    return change, [(asset, "Asset"), f" as {field_type.lower()} in ", (group, "asset group")]


def _link_place(change: ItemChange, segment: str, parent: str, cid: str) -> tuple[str, str] | None:
    """(the parent's resource name, the field type) of a link change on ``segment`` (``assetGroupAssets``...)."""
    if change.operation == "CREATE":
        return (change.fields[parent], change.fields["field_type"]) if parent in change.fields else None
    parts = change.key.split("/")
    if len(parts) != 4 or parts[2] != segment:
        return None
    parent_id, _asset, field_type = parts[3].split("~")
    kinds = {"asset_group": "assetGroups", "campaign": "campaigns"}
    return f"customers/{cid}/{kinds[parent]}/{parent_id}", field_type


def _check_rules(reads: _Reads, cid: str, changes: list[ItemChange]) -> bool:
    """Google's image and logo rules, before the card. True when the call adds and removes on one asset group or one
    campaign's images: those items may only work together (a replace at a minimum or at a maximum), so a caller must
    send them as one call."""
    keep_together = False
    groups: dict[str, list[tuple[str, str]]] = {}
    campaigns: dict[str, list[str]] = {}
    for change in changes:
        if change.operation == "UPDATE":  # a paused link still counts
            continue
        if change.resource == "asset_group_asset":
            found = _link_place(change, "assetGroupAssets", "asset_group", cid)
            if found:
                groups.setdefault(found[0], []).append((change.operation, found[1]))
        elif change.resource == "campaign_asset":
            found = _link_place(change, "campaignAssets", "campaign", cid)
            if found and found[1] == "AD_IMAGE":
                campaigns.setdefault(found[0], []).append(change.operation)
        if change.operation == "CREATE" and change.fields.get("field_type") == "AD_IMAGE":
            campaign = change.fields.get("campaign") or reads.ad_group_campaign(change.fields.get("ad_group", ""))
            if campaign and reads.spend(campaign) == 0:
                change.warnings.append(NO_SPEND)
    for group, operations in groups.items():
        keep_together = keep_together or {"CREATE", "REMOVE"} <= {op for op, _ in operations}
        before = reads.group_counts(group)
        after = Counter(before)
        for operation, field_type in operations:
            after[field_type] += 1 if operation == "CREATE" else -1
        _, brand_guidelines, retail = reads.group_campaign(group)
        named = f"Asset group {group.rsplit('/', 1)[-1]}"
        # A retail group left with no asset of its own is feed-only: Google's minimums apply only to a group with assets.
        feed_only = retail and not any(count > 0 for count in after.values())
        for field_type, word in ({} if feed_only else GROUP_MINIMUMS).items():
            if field_type == "LOGO" and brand_guidelines:
                continue
            if after[field_type] < 1 and after[field_type] < before[field_type]:
                raise ValueError(f"{named}: this would leave no {word}; Google needs at least one. Add the new one in "
                                 "the same call to replace it.")
        for kinds, most, word in ((GROUP_IMAGES, MAX_GROUP_IMAGES, "images"), (GROUP_LOGOS, MAX_GROUP_LOGOS, "logos")):
            total = sum(after[k] for k in kinds)
            if total > most and total > sum(before[k] for k in kinds):
                raise ValueError(f"{named}: Google takes at most {most} {word} in an asset group; this would make {total}.")
    for campaign, operations in campaigns.items():
        keep_together = keep_together or {"CREATE", "REMOVE"} <= set(operations)  # a swap at the 20-image limit
        total = reads.campaign_images(campaign) + operations.count("CREATE") - operations.count("REMOVE")
        if operations.count("CREATE") and total > MAX_SEARCH_IMAGES:
            raise ValueError(f"Google takes at most {MAX_SEARCH_IMAGES} images per campaign; this would make {total}.")
    return keep_together


def _refuse_google_made(client: Any, cid: str, changes: list[ItemChange]) -> None:
    """Refuse linking an asset Google made automatically (text customization): Google refuses every such link, so
    one read here saves a round trip and names them all."""
    existing = sorted({c.fields["asset"] for c in changes if c.operation == "CREATE" and "-" not in str(c.fields.get("asset", "-"))})
    if not existing:
        return
    probes = [ItemChange(resource="asset", key=rn, operation="UPDATE", fields=dict.fromkeys(["source", *_area.NAMED["assets"][1]]))
              for rn in existing]
    try:
        found = _engine.read_current(client, cid, probes)
    except Exception:  # a read that fails never blocks a link: Google refuses a Google-made one itself
        return
    made = [next((str(v) for k, v in now.items() if k != "source" and v), rn.rsplit("/", 1)[-1])
            for rn, now in found.items() if now.get("source") == "AUTOMATICALLY_CREATED"]
    if made:
        listed = ", ".join(f'"{name}"' for name in made)
        raise ValueError(f"{listed} {'was' if len(made) == 1 else 'were'} made automatically by Google (text "
                         "customization), so Google won't link them; pick assets the advertiser made (asset.source = "
                         "ADVERTISER) or add new ones.")


def _linked(cid: str, item: dict[str, Any], index: int, kind: str, action: str, level: str, currency: str,
            reads: _Reads) -> tuple[ItemChange | None, ItemChange, _area.Parts]:
    """(new asset or None, link change, name parts) of a sitelink, callout, snippet, promotion, price list, call, lead
    form or business name."""
    field_type, word, levels = LINKED[kind]
    entity = word[:1].upper() + word[1:]
    if kind == "BUSINESS_NAME" and level == "ASSET_GROUP":
        raise ValueError("A business name goes on the campaign (level CAMPAIGN) when it uses brand guidelines, else in "
                         "the asset group with manage_asset_groups (kind BUSINESS_NAME).")
    if level not in levels:
        places = {"ACCOUNT": "the account", "CAMPAIGN": "a campaign", "AD_GROUP": "an ad group"}
        named = [places[lv] for lv in levels]
        raise ValueError(f"A {word} goes on {', '.join(named[:-1]) + ' or ' if len(named) > 1 else ''}{named[-1]}.")
    link_resource, parent, segment, place = _parent(cid, item, level)
    if kind == "BUSINESS_NAME" and level == "CAMPAIGN" and action == "ADD":
        now = reads.campaign(parent["campaign"])
        if now.get("advertising_channel_type") == "PERFORMANCE_MAX" and not now.get("brand_guidelines_enabled"):
            raise ValueError("This Performance Max campaign doesn't use brand guidelines, so its business name is set in "
                             "each asset group (manage_asset_groups, kind BUSINESS_NAME).")
    if action != "ADD":
        asset = _area.digits(item.get("asset_id"), "asset_id")
        key = f"customers/{cid}/{segment}{asset}~{field_type}"
        link = (ItemChange(resource=link_resource, key=key, operation="REMOVE", entity=f"{entity} link", reads=["status"])
                if action == "REMOVE" else _status(link_resource, key, action, f"{entity} link"))
        return None, link, [(f"customers/{cid}/assets/{asset}", entity), " on ", place]
    new = None
    if item.get("asset_id"):
        asset_name = f"customers/{cid}/assets/{_area.digits(item['asset_id'], 'asset_id')}"
        label: str | tuple[str, str] = (asset_name, entity)
    else:
        fields, text = _fields(kind, item, cid, currency, partial=False)
        asset_name = f"customers/{cid}/assets/-{index + 1}"
        label = f'{entity} "{text}"' if text else entity
        new = _asset_change(asset_name, "CREATE", fields, entity, label, temp_id=True)
    link = ItemChange(resource=link_resource, key=f"{asset_name}/link", operation="CREATE", entity=f"{entity} link",
                      fields={**parent, "asset": asset_name, "field_type": field_type}, labels={"field_type": ""})
    return new, link, [label, " on ", place]


def _page_feed(cid: str, item: dict[str, Any], index: int, action: str, level: str, temp: Any
               ) -> tuple[list[ItemChange], list[ItemChange], list[tuple[ItemChange, _area.Parts]]]:
    """(new items, links, names to finish) of one page-feed item: a new feed, pages added or taken out, the feed put on
    or taken off a campaign. ``temp`` gives the call's temporary ids."""
    if level not in ("ACCOUNT", "CAMPAIGN"):
        raise ValueError("A page feed is made in the account (level ACCOUNT) and used on a campaign (level CAMPAIGN).")
    if action in ("PAUSE", "ENABLE"):
        raise ValueError("A page feed is put on or taken off a campaign (ADD or REMOVE at level CAMPAIGN), not paused.")
    campaign_id = _area.digits(item.get("campaign_id"), "campaign_id") if level == "CAMPAIGN" else ""
    campaign = f"customers/{cid}/campaigns/{campaign_id}"
    feed_id = _area.digits(item["asset_set_id"], "asset_set_id") if item.get("asset_set_id") else ""
    feed = f"customers/{cid}/assetSets/{feed_id}"
    new: list[ItemChange] = []
    links: list[ItemChange] = []
    pending: list[tuple[ItemChange, _area.Parts]] = []
    feed_label: str | tuple[str, str] = (feed, "page feed")
    if action == "REMOVE":
        if not feed_id:
            raise ValueError("Give asset_set_id: the page feed.")
        if item.get("asset_id"):
            asset_id = _area.digits(item["asset_id"], "asset_id")
            link = ItemChange(resource="asset_set_asset", key=f"customers/{cid}/assetSetAssets/{feed_id}~{asset_id}",
                              operation="REMOVE", reads=["status"], entity="Page feed URL")
            pending.append((link, [(f"customers/{cid}/assets/{asset_id}", "URL"), " from ", feed_label]))
        elif campaign_id:
            link = ItemChange(resource="campaign_asset_set", key=f"customers/{cid}/campaignAssetSets/{campaign_id}~{feed_id}",
                              operation="REMOVE", reads=["status"], entity="Page feed link")
            pending.append((link, [(feed, "Page feed"), " on ", (campaign, "campaign")]))
        else:
            raise ValueError("Give asset_id (a page to take out of the feed), or level CAMPAIGN with campaign_id (to take "
                             "the feed off the campaign).")
        return new, [link], pending
    if not feed_id:
        name = str(item.get("name") or "").strip()
        if not name:
            raise ValueError("A new page feed needs a name (or give asset_set_id to use one that exists).")
        feed = f"customers/{cid}/assetSets/-{next(temp)}"
        new.append(ItemChange(resource="asset_set", key=feed, operation="CREATE", fields={"name": name, "type_": "PAGE_FEED"},
                              temp_id=True, entity="Page feed", name=f'Page feed "{name}"', labels={"type_": ""}))
        feed_label = f'page feed "{name}"'
    pages = item.get("urls") or []
    if not isinstance(pages, list):
        raise ValueError("urls is a list of page addresses.")
    for page in pages:
        fields = settings.page_feed({"labels": item.get("labels"), **(page if isinstance(page, dict) else {"page_url": page})})
        asset = f"customers/{cid}/assets/-{next(temp)}"
        url = fields["page_feed_asset.page_url"]
        new.append(_asset_change(asset, "CREATE", fields, "Page feed URL", temp_id=True))
        links.append(ItemChange(resource="asset_set_asset", key=f"{asset}/in-feed", operation="CREATE",
                                fields={"asset_set": feed, "asset": asset}, entity="Page feed URL"))
        for change in (new[-1], links[-1]):
            pending.append((change, [f"URL {url} in ", feed_label]))
    if campaign_id:
        links.append(ItemChange(resource="campaign_asset_set", key=f"{feed}/on-{index}", operation="CREATE",
                                fields={"campaign": campaign, "asset_set": feed}, entity="Page feed link"))
        label = (feed, "Page feed") if isinstance(feed_label, tuple) else feed_label[:1].upper() + feed_label[1:]
        pending.append((links[-1], [label, " on ", (campaign, "campaign")]))
    if not pages and not campaign_id:
        raise ValueError("Give urls to add to the page feed, or level CAMPAIGN with campaign_id to use it on a campaign.")
    return new, links, pending


def _named_values(client: Any, cid: str, changes: list[ItemChange]) -> None:
    """A changed field that points at another item (a conversion action, an image) is shown by its name."""
    refs = [v for c in changes for p, v in c.fields.items() if isinstance(v, str) and v.startswith("customers/")]
    if refs:
        found = _area.names(client, cid, refs)
        for change in changes:
            change.shown_as |= {rn: _area.called(found, rn, "conversion action" if "/conversionActions/" in rn else "image")
                                for rn in refs}


def _once(changes: list[ItemChange]) -> list[ItemChange]:
    """The same link asked twice in one call (the same image placed twice in one spot) is sent once: Google refuses a
    second identical link, and the request is all-or-nothing."""
    seen, out = set(), []
    for change in changes:
        sig = (change.resource, change.operation, change.key if change.operation != "CREATE" else
               tuple(sorted((k, str(v)) for k, v in change.fields.items())))
        if sig not in seen:
            seen.add(sig)
            out.append(change)
    return out


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    currency = str(arguments.get("_account_currency") or "")
    reads = _Reads(client, cid)
    items = _area.items_of(arguments)
    temp = itertools.count(len(items) + 1)  # temporary ids past the ones items take (-1 per item)
    # Google's order: every new asset (and edit) first, then links, then all asset-group links together (Google checks
    # an asset group's minimums only over consecutive asset-group operations).
    creates: list[ItemChange] = []
    links: list[ItemChange] = []
    group_links: list[ItemChange] = []
    pending: list[tuple[ItemChange, _area.Parts]] = []
    media: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        kind, action, level = str(item.get("kind") or "").upper(), str(item.get("action") or "").upper(), str(item.get("level") or "").upper()
        if kind not in KINDS or action not in ACTIONS or level not in LEVELS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}; action {', '.join(ACTIONS)}; level {', '.join(LEVELS)}.")
        if action == "UPDATE":
            change, parts = _update(client, cid, item, kind, currency)
            creates.append(change)
            pending.append((change, parts))
            continue
        if kind == "PAGE_FEED":
            new_items, new_links, named = _page_feed(cid, item, index, action, level, temp)
            creates += new_items
            links += new_links
            pending += named
            continue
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
                (group_links if link.resource == "asset_group_asset" else links).append(link)
                pending.append((link, parts))
                if new is not None:  # the new asset's line says where it goes too
                    pending.append((new, parts))
            continue
        new, link, parts = _linked(cid, item, index, kind, action, level, currency, reads)
        links.append(link)
        pending.append((link, parts))
        if new is not None:  # the new asset's line says where it goes too
            creates.append(new)
            pending.append((new, parts))
    links, group_links = _once(links), _once(group_links)
    _refuse_google_made(client, cid, [*links, *group_links])
    keep_together = _check_rules(reads, cid, [*links, *group_links])
    _area.name_all(client, cid, pending)
    _named_values(client, cid, [c for c in creates if c.operation == "UPDATE"])
    extra = {**({"media": media} if media else {}), **({"keep_together": True} if keep_together else {})}
    return _area.respond(client, arguments, cid, [*creates, *links, *group_links], extra or None, atomic=True)
