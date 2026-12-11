"""A Standard Shopping launch as the operations of one all-or-nothing request, in Google's order.

The tree is ``{"campaign": {...}, "ad_groups": [{..., "product_groups": <tree or None>}]}``, or
``{"campaign_id": "<digits>", "ad_groups": [...]}`` to add ad groups to a campaign that exists (D63). Order (research/03
§2B.2, §4): the budget, the campaign with its Merchant Center setting, its criteria and business logo, then each ad
group, its product ad and its product-group tree. The API makes neither the product ad nor the "All products" group
for you: every ad group gets both. Everything created is PAUSED; product groups serve with their ad group.

Bids exist only under Manual CPC: the ad group's default bid, and a bid per product group (the default where none is
given). Under an existing campaign its bidding is not read: a default bid given means Manual CPC, and Google's preview
has the last word.
"""

from __future__ import annotations

from typing import Any

from ..tools import _area
from ..tools._area import micros
from ..tools._engine import ItemChange
from . import images, listing_groups
from .tree import (MAX_OPERATIONS, Refusals, _Ids, _require, _rn, _text, campaign_items, operation_count,
                   refuse_lifecycle, require_object)

BIDDING = frozenset({"MANUAL_CPC", "TARGET_SPEND", "TARGET_ROAS", "MAXIMIZE_CONVERSION_VALUE"})
#: Google changes the product-group trees of at most this many Shopping ad groups in one request
#: (OPERATIONS_FOR_TOO_MANY_SHOPPING_ADGROUPS, research/03 §3).
MAX_AD_GROUPS = 2
NAME_CHARS = 255


def _campaign(cid: str, ids: _Ids, answers: dict[str, Any]) -> tuple[list[ItemChange], str, bool]:
    """The campaign's items, its key, and whether it bids Manual CPC."""
    items, campaign_key, _name = campaign_items(cid, ids, answers, kind="shopping_campaign", channel_type="SHOPPING",
                                                bidding=BIDDING, shared_budget_ok=True)
    a = _require("shopping_campaign", answers, "The campaign")
    refuse_lifecycle(a)
    if str(a["campaign_priority"]) not in ("0", "1", "2"):
        raise ValueError("Campaign priority is 0 (Low), 1 (Medium) or 2 (High).")
    fields = next(i for i in items if i.resource == "campaign").fields
    fields.update({
        "shopping_setting.merchant_id": int(_area.digits(a["merchant_id"], "The Merchant Center account")),
        "shopping_setting.campaign_priority": int(a["campaign_priority"]),
        "shopping_setting.enable_local": bool(a["local_products"]),
        "network_settings.target_google_search": True,
        "network_settings.target_search_network": bool(a["search_partners"]),
        "network_settings.target_content_network": False,  # Shopping can't show on Display (CANNOT_TARGET_CONTENT_NETWORK)
    })
    if a.get("feed_label"):
        fields["shopping_setting.feed_label"] = _text(a["feed_label"], "The feed label", 20)
    if a.get("business_logo"):
        # ponytail: whether Google takes a business logo on a Shopping campaign is unproven; the preview decides.
        entry = a["business_logo"]
        if not isinstance(entry, dict):
            raise ValueError("The business logo: give an image as {asset_id} or {image_base64, filename}.")
        change, asset_key = images.image_ref(cid, ids, entry, "BUSINESS_LOGO", "The business logo", seen={})
        link = ItemChange(resource="campaign_asset", operation="CREATE", name="business logo on the campaign",
                          key=_rn(cid, "campaignAssets", f"{campaign_key}~{asset_key}~BUSINESS_LOGO"),
                          fields={"campaign": campaign_key, "asset": asset_key, "field_type": "BUSINESS_LOGO"})
        for item in (change, link):
            if item:
                item.ref = "campaign.business_logo"
                items.append(item)
    return items, campaign_key, a["bidding_strategy"] == "MANUAL_CPC"


def _ad_group(cid: str, ids: _Ids, campaign_key: str, group: dict[str, Any], index: int,
              manual_cpc: bool | None) -> list[ItemChange]:
    """One ad group, its product ad and its product groups. ``manual_cpc`` is None under an existing campaign."""
    require_object(group, "Ad group", index)
    a = _require("shopping_ad_group", group, f"Ad group '{group.get('name', '')}'")
    name = _text(a["name"], "An ad group name", NAME_CHARS)
    where, ref = f"ad group '{name}'", f"ad_groups[{index}]"
    if manual_cpc is None:  # an existing campaign: any bid given means Manual CPC; Google's preview decides (D59)
        bids = any(n.bid is not None for n in listing_groups._flatten(a.get("product_groups")))
        manual_cpc = a.get("default_bid") is not None or bids
    elif manual_cpc and a.get("default_bid") is None:
        raise ValueError(f"{where} needs a default bid: the campaign bids Manual CPC.")
    if not manual_cpc and a.get("default_bid") is not None:
        raise ValueError(f"{where}: a default bid applies only with Manual CPC bidding; leave it out.")
    key = _rn(cid, "adGroups", ids.next())
    fields: dict[str, Any] = {"name": name, "campaign": campaign_key, "status": "PAUSED", "type_": "SHOPPING_PRODUCT_ADS"}
    default_bid = micros(a["default_bid"], f"{where} default bid") if a.get("default_bid") is not None else None
    if default_bid is not None:
        fields["cpc_bid_micros"] = default_bid
    items = [
        ItemChange(resource="ad_group", key=key, operation="CREATE", fields=fields, name=where, temp_id=True, ref=ref),
        ItemChange(resource="ad_group_ad", key=_rn(cid, "adGroupAds", f"{key}~{ids.next()}"), operation="CREATE",
                   fields={"ad_group": key, "status": "PAUSED", "ad.shopping_product_ad": {}},
                   write_only=["ad.shopping_product_ad"], name=f"product ad in {where}", ref=ref),
    ]
    refused = Refusals()
    with refused.part(f"{ref}.product_groups"):
        for item in listing_groups.ad_group_items(cid, ids, key, a.get("product_groups"), manual_cpc=manual_cpc,
                                                  default_bid_micros=default_bid):
            item.ref = f"{ref}.product_groups"
            items.append(item)
    refused.check()
    return items


def check_ad_group_count(tree: dict[str, Any]) -> None:
    """Refuses more ad groups than Google takes product groups for in one request (asked before any question)."""
    count = len(tree.get("ad_groups") or [])
    if count > MAX_AD_GROUPS:
        raise ValueError(f"Google changes the product groups of at most {MAX_AD_GROUPS} ad groups in one request "
                         f"({count} given): launch with {MAX_AD_GROUPS}, then add the others to the campaign "
                         f"{MAX_AD_GROUPS} at a time (campaign_id with ad_groups).")


def build(cid: str, tree: dict[str, Any], check_cap: bool = True) -> list[ItemChange]:
    """The operations of a Shopping launch (``tree.BUILDERS["SHOPPING"]``)."""
    ids = _Ids()
    groups = list(tree.get("ad_groups") or [])
    check_ad_group_count(tree)
    if tree.get("campaign_id"):
        campaign_key = _rn(cid, "campaigns", _area.digits(tree["campaign_id"], "campaign_id"))
        items: list[ItemChange] = []
        manual_cpc: bool | None = None
        if not groups:
            raise ValueError("Give the ad groups to add to the campaign.")
    else:
        if not isinstance(tree.get("campaign"), dict):
            raise ValueError("Give the campaign's answers, or campaign_id to add ad groups to a campaign that exists.")
        if not groups:
            raise ValueError("A new Shopping campaign needs at least one ad group.")
        refused = Refusals()
        with refused.part("campaign"):
            items, campaign_key, manual_cpc = _campaign(cid, ids, tree["campaign"])
        refused.check()
    refused = Refusals()
    for index, group in enumerate(groups):
        with refused.part(f"ad_groups[{index}]"):
            items += _ad_group(cid, ids, campaign_key, group, index, manual_cpc)
    refused.check()
    if check_cap and operation_count(items) > MAX_OPERATIONS:
        raise ValueError(f"This launch is {operation_count(items):,} operations; Google takes at most 10,000 in one request.")
    return items
