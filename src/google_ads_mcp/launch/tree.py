"""A Search launch as the operations of one all-or-nothing request, in Google's order.

The tree is the steps file's answers: ``{"campaign": {...}, "ad_groups": [{..., "keywords", "negative_keywords",
"ads"}]}``, or ``{"campaign_id": "<digits>", "ad_groups": [...]}`` to add ad groups to a campaign that exists. Temporary
ids are given in tree order from -1, so the same tree always gives the same request (and the same checksum).

Rules that always hold (Qore's Google Ads design, D25/D40, D49): a new campaign, its new ad groups and ads are PAUSED,
as TikTok launches are, so nothing serves until a person turns each on; keywords are ENABLED (they serve only with
their ad group); every setting the walkthrough covers is sent explicitly
(no API default is relied on) and a new budget is never shared.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from .. import settings
from ..settings import demographic
from ..settings import text as _text
from ..settings import urls as _urls
from ..settings import micros
from ..tools._media import MAX_SEARCH_IMAGES
from ..tools._engine import ItemChange
from . import steps

MAX_OPERATIONS = 10_000
HEADLINES, HEADLINE_CHARS = (3, 15), 30
DESCRIPTIONS, DESCRIPTION_CHARS = (2, 4), 90
PATH_CHARS, ADS_PER_GROUP = 15, 3
#: Where a responsive search ad's headline or description can be pinned.
PINS = {"headline": ("HEADLINE_1", "HEADLINE_2", "HEADLINE_3"), "description": ("DESCRIPTION_1", "DESCRIPTION_2")}


def pinned(value: Any, kind: str, where: str) -> str:
    """A headline's or description's pin (``kind`` "headline" or "description"), as Google names it."""
    pin = str(value).upper()
    if pin not in PINS[kind]:
        raise ValueError(f"{where}: a {kind} pin is {', '.join(PINS[kind][:-1])} or {PINS[kind][-1]}.")
    return pin


class LaunchRefusal(ValueError):
    """Parts of a launch tree that break a rule: (ref, reason) for each, ``ref`` being the part's place in the tree
    (``campaign``, ``asset_groups[1]``, ``ad_groups[0].ads[2]``, ``ad_groups[0].product_groups``)."""

    def __init__(self, refusals: list[tuple[str, str]]) -> None:
        self.refusals = refusals
        super().__init__("; ".join(reason for _, reason in refusals))


class Refusals:
    """Collects the refusals of a launch's parts, so one bad part does not hide the next one's."""

    def __init__(self) -> None:
        self.found: list[tuple[str, str]] = []

    @contextmanager
    def part(self, ref: str) -> Iterator[None]:
        """Builds one part; its refusal is kept under ``ref`` (those of its own parts under theirs) and building goes on
        after the block."""
        try:
            yield
        except LaunchRefusal as exc:
            self.found += exc.refusals
        except ValueError as exc:
            self.found.append((ref, str(exc)))

    def check(self) -> None:
        if self.found:
            raise LaunchRefusal(self.found)


def require_object(group: Any, word: str, index: int) -> None:
    """Refuses a child of the tree (an ad group, an asset group) that is not an object of answers, in words."""
    if not isinstance(group, dict):
        raise ValueError(f"{word} {index + 1} must be an object holding its answers.")


class _Ids:
    """Temporary ids in tree order: -1, -2, ..."""

    def __init__(self) -> None:
        self.n = 0

    def next(self) -> int:
        self.n += 1
        return -self.n


def _rn(cid: str, segment: str, ident: int | str) -> str:
    return f"customers/{cid}/{segment}/{ident}"


def _date(value: Any, end: bool) -> str:
    text = str(value).strip()
    return f"{text} {'23:59:59' if end else '00:00:00'}"


def _url_options(answers: dict[str, Any], fields: dict[str, Any], write_only: list[str]) -> None:
    url, hidden = settings.url_options(answers)
    fields.update(url)
    write_only += hidden


#: A lifecycle answer -> the account goal it needs (Performance Max and Shopping ask both).
LIFECYCLE = {"customer_acquisition": "new-customer", "retention": "retention"}


def refuse_lifecycle(a: dict[str, Any]) -> None:
    """CampaignGoalConfig has no operation in GoogleAdsService.Mutate, so customer acquisition or retention can't ride
    the atomic launch (F9): any answer but Google's default is refused in words."""
    for key, goal in LIFECYCLE.items():
        if a.get(key, "TARGET_ALL") != "TARGET_ALL":
            raise ValueError("Google only sets this on a campaign that already exists: launch with Google's default (bid "
                             "equally for new and existing customers), then change it on the campaign with "
                             f"manage_customer_goals. The account needs its {goal} goal for that.")


def _require(kind: str, answers: dict[str, Any], what: str) -> dict[str, Any]:
    """The answers with Google's defaults, keeping only this kind's questions: an answer another campaign type asks
    (a Search sitelink in a Performance Max tree) is never read."""
    missing = steps.missing_required(kind, answers)
    if missing:
        raise ValueError(f"{what} still needs: " + ", ".join(f"{q.key} ({q.text})" for q in missing))
    known = {q.key for q in steps.load(kind)}
    return {k: v for k, v in steps.with_defaults(kind, answers).items() if k in known}


def _criterion(cid: str, ids: _Ids, parent_key: str, parent: str, fields: dict[str, Any], name: str,
               resource: str) -> ItemChange:
    segment = "campaignCriteria" if resource == "campaign_criterion" else "adGroupCriteria"
    return ItemChange(resource=resource, key=_rn(cid, segment, f"{parent_key}~{ids.next()}"), operation="CREATE",
                      fields={parent: parent_key, **fields}, name=name)


SEARCH_BIDDING = settings.BIDDING["SEARCH"]


def campaign_items(cid: str, ids: _Ids, answers: dict[str, Any], *, kind: str, channel_type: str,
                   bidding: frozenset[str], shared_budget_ok: bool) -> tuple[list[ItemChange], str, str]:
    """The budget, campaign, conversion goals, criteria and assets of any campaign type: ``kind`` names its steps file,
    ``bidding`` the strategies it offers. A new budget is never shared; ``shared_budget_ok`` says whether the type may
    use an existing (possibly shared) budget."""
    if answers.get("status") not in (None, "PAUSED"):
        raise ValueError("A new campaign is always created paused; turning it on is its own approval.")
    a = _require(kind, answers, "The campaign")
    name = _text(a["name"], "The campaign name", 255)
    items: list[ItemChange] = []

    if a.get("budget_source", "NEW") == "NEW":  # types without the question always get a new budget
        budget_key = _rn(cid, "campaignBudgets", ids.next())
        amount = micros(a["budget_amount"], "budget")
        budget = {"name": f"{name} budget", "explicitly_shared": False, "delivery_method": a.get("delivery_method", "STANDARD")}
        if a["budget_type"] == "TOTAL":
            budget.update(period="CUSTOM_PERIOD", total_amount_micros=amount)
        else:
            budget.update(period="DAILY", amount_micros=amount)
        prioritization, hidden = settings.channel_prioritization(a.get("channel_prioritization"), channel_type)
        budget.update(prioritization)
        # A campaign's own (unshared) budget takes the campaign's name in Google, whatever name is sent: the name is
        # sent but not read back.
        items.append(ItemChange(resource="campaign_budget", key=budget_key, operation="CREATE", fields=budget,
                                name=f"budget for '{name}'", temp_id=True,
                                write_only=["name", *hidden]))
    else:
        if (a.get("channel_prioritization") or {}).get("tier2") or (a.get("channel_prioritization") or {}).get("caps"):
            raise ValueError("Channel prioritization can't be set from a launch on an existing budget; "
                             "change it in Google Ads, or create a new budget.")
        if not shared_budget_ok:
            raise ValueError(f"{channel_type.replace('_', ' ').title()} campaigns need their own budget; create a new one.")
        budget_key = _rn(cid, "campaignBudgets", str(a["budget_id"]).strip())

    campaign_id = ids.next()
    campaign_key = _rn(cid, "campaigns", campaign_id)
    bid_fields, write_only = settings.bidding(a, bidding)
    search = channel_type == "SEARCH"  # network, AI Max and text automation are Search's own settings
    own, hidden = settings.fields(["location_target_type", "location_exclude_type", "eu_political_ads"], a, cid)
    fields: dict[str, Any] = {
        "name": name,
        "status": "PAUSED",
        "advertising_channel_type": channel_type,
        "campaign_budget": budget_key,
        **bid_fields,
        **own,
    }
    if search:
        fields["network_settings.target_google_search"] = True
        automation = {k: a.get(k) or "OPTED_OUT" for k in ("text_customization", "final_url_expansion")}
        own, hidden = settings.fields(["search_partners", "display_network", "ai_max", "text_customization", "audience_mode"],
                                      {**a, **automation}, cid)
        fields.update(own)
        write_only += hidden
    if a["budget_type"] == "TOTAL":
        fields["start_date_time"] = _date(a["total_start_date"], end=False)
        fields["end_date_time"] = _date(a["total_end_date"], end=True)
    else:  # TODAY / NONE are Google's own meaning of leaving the dates out
        if a.get("start_date") not in (None, "TODAY"):
            fields["start_date_time"] = _date(a["start_date"], end=False)
        if a.get("end_date") not in (None, "NONE"):
            fields["end_date_time"] = _date(a["end_date"], end=True)
    _url_options(a, fields, write_only)
    own, hidden = settings.fields([k for k in ("term_exclusions", "messaging_restrictions", "excluded_account_assets")
                                   if a.get(k)], a, cid)
    fields.update(own)
    write_only += hidden
    items.append(ItemChange(resource="campaign", key=campaign_key, operation="CREATE", fields=fields,
                            name=f"campaign '{name}'", temp_id=True, write_only=write_only))

    goals = a.get("conversion_goals")
    if isinstance(goals, list):
        for goal in goals:
            items.append(ItemChange(
                resource="campaign_conversion_goal", operation="UPDATE", on_new=True,
                key=_rn(cid, "campaignConversionGoals", f"{campaign_id}~{goal['category']}~{goal['origin']}"),
                fields={"biddable": settings.switch(goal["biddable"], "biddable")},
                name=f"conversion goal {goal['category']} ({goal['origin']}) on '{name}'",
            ))

    items += _campaign_criteria(cid, ids, campaign_key, a, name, bid_adjustments=channel_type in ("SEARCH", "SHOPPING"))
    items += _campaign_assets(cid, ids, campaign_key, a, name)
    for item in items:
        item.ref = "campaign"
    return items, campaign_key, name


def _campaign_criteria(cid: str, ids: _Ids, campaign: str, a: dict[str, Any], name: str, *,
                       bid_adjustments: bool = True) -> list[ItemChange]:
    """``bid_adjustments`` False (Performance Max): no schedule adjustments, and a device can only be opted out."""
    out: list[ItemChange] = []

    def add(fields: dict[str, Any], label: str) -> None:
        out.append(_criterion(cid, ids, campaign, "campaign", fields, f"{label} on '{name}'", "campaign_criterion"))

    for loc in a.get("locations") or []:  # Demand Gen sets them per ad group by default
        if str(loc).upper() != "ALL":
            add({**settings.location(loc), "negative": False}, f"location {loc}")
    for loc in a.get("excluded_locations") or []:
        add({**settings.location(loc), "negative": True}, f"excluded location {loc}")
    for lang in a.get("languages") or []:
        add(settings.language(lang), f"language {lang}")
    for radius in a.get("radius_targets") or []:
        add(settings.radius(radius), f"radius {radius['radius']} {radius.get('units', 'KILOMETERS').lower()}")
    for audience in a.get("audiences") or []:
        add(settings.audience(cid, audience), f"audience {settings.audience_label(audience)}")
    for list_id in a.get("brand_inclusions") or []:
        add({**settings.brand_list(cid, list_id), "negative": False}, f"brand list {list_id}")
    for list_id in a.get("brand_exclusions") or []:
        add({**settings.brand_list(cid, list_id), "negative": True}, f"excluded brand list {list_id}")
    for kw in a.get("negative_keywords") or []:
        add({**settings.keyword(kw, f"negative keyword on '{name}'"), "negative": True}, f"negative keyword '{kw['text']}'")
    for ip in a.get("ip_exclusions") or []:
        add({**settings.ip_block(ip), "negative": True}, f"excluded IP {ip}")
    for url in a.get("url_exclusions") or []:
        add({**settings.webpage(url), "negative": True}, f"URL exclusion {url}")
    for slot in a.get("ad_schedule") if isinstance(a.get("ad_schedule"), list) else []:
        add(settings.ad_schedule(slot, bid_adjustments),
            f"ad schedule {slot['day'].title()} {slot['start_hour']}-{slot['end_hour']}")
    for device in a.get("devices") or []:
        add(settings.device(device, bid_adjustments), f"device {device['device']}")
    for item in out:
        if "webpage.conditions" in item.fields:
            item.write_only.append("webpage.conditions")
    return out


def _campaign_assets(cid: str, ids: _Ids, campaign: str, a: dict[str, Any], name: str) -> list[ItemChange]:
    out: list[ItemChange] = []

    def add(fields: dict[str, Any], field_type: str, label: str) -> None:
        asset_key = _rn(cid, "assets", ids.next())
        out.append(ItemChange(resource="asset", key=asset_key, operation="CREATE", fields=fields, name=label, temp_id=True))
        out.append(ItemChange(resource="campaign_asset", key=_rn(cid, "campaignAssets", f"{campaign}~{asset_key}~{field_type}"),
                              operation="CREATE", fields={"campaign": campaign, "asset": asset_key, "field_type": field_type},
                              name=f"{label} on '{name}'"))

    for s in a.get("sitelinks") or []:
        fields, text = settings.sitelink(s)
        add(fields, "SITELINK", f"sitelink '{text}'")
    for c in a.get("callouts") or []:
        fields, text = settings.callout(c)
        add(fields, "CALLOUT", f"callout '{text}'")
    for snippet in a.get("snippets") or []:
        add(settings.snippet(snippet), "STRUCTURED_SNIPPET", f"snippet '{snippet['header']}'")
    pictures = a.get("images") or []
    if len(pictures) > MAX_SEARCH_IMAGES:
        raise ValueError(f"{len(pictures)} images; Google takes at most {MAX_SEARCH_IMAGES} per campaign.")
    from . import images  # it builds on this module

    seen: dict[str, str] = {}
    for i, entry in enumerate(pictures):
        what = f"image {i + 1}"
        if not isinstance(entry, dict):
            raise ValueError(f"{what}: give an image as {{asset_id}} or {{image_base64, filename}}.")
        made, asset_key = images.image_ref(cid, ids, entry, "AD_IMAGE", what, seen=seen)
        if made:
            out.append(made)
        key = _rn(cid, "campaignAssets", f"{campaign}~{asset_key}~AD_IMAGE")
        if any(item.key == key for item in out):
            continue  # the same image again: Google refuses a second identical link
        out.append(ItemChange(resource="campaign_asset", key=key,
                              operation="CREATE", fields={"campaign": campaign, "asset": asset_key, "field_type": "AD_IMAGE"},
                              name=f"{what} on '{name}'"))
    return out


def _ad_fields(ad: dict[str, Any], where: str) -> dict[str, Any]:
    def assets(values: Any, kind: str, bounds: tuple[int, int], limit: int) -> list[dict[str, Any]]:
        values = list(values or [])
        if not bounds[0] <= len(values) <= bounds[1]:
            raise ValueError(f"{where}: {len(values)} {kind}s; a responsive search ad needs {bounds[0]} to {bounds[1]}.")
        out = []
        for i, value in enumerate(values, 1):
            text, pin = (value.get("text"), value.get("pin")) if isinstance(value, dict) else (value, None)
            entry = {"text": _text(text, f"{where}: {kind} {i}", limit)}
            if pin:
                entry["pinned_field"] = pinned(pin, kind, f"{where}: {kind} {i}")
            out.append(entry)
        return out

    fields = {
        "ad.final_urls": _urls(ad.get("final_urls"), where),
        "ad.responsive_search_ad.headlines": assets(ad.get("headlines"), "headline", HEADLINES, HEADLINE_CHARS),
        "ad.responsive_search_ad.descriptions": assets(ad.get("descriptions"), "description", DESCRIPTIONS, DESCRIPTION_CHARS),
    }
    if ad.get("path2") and not ad.get("path1"):
        raise ValueError(f"{where}: path 2 needs path 1.")
    for path in ("path1", "path2"):
        if ad.get(path):
            fields[f"ad.responsive_search_ad.{path}"] = _text(ad[path], f"{where}: {path}", PATH_CHARS)
    return fields


def _ad_group_items(cid: str, ids: _Ids, campaign_key: str, group: dict[str, Any], status: str,
                    index: int = 0) -> list[ItemChange]:
    require_object(group, "Ad group", index)
    a = _require("search_ad_group", group, f"Ad group '{group.get('name', '')}'")
    name = _text(a["name"], "An ad group name", 255)
    where = f"ad group '{name}'"
    key = _rn(cid, "adGroups", ids.next())
    fields: dict[str, Any] = {"name": name, "campaign": campaign_key, "status": status, "type_": "SEARCH_STANDARD",
                              "ad_rotation_mode": a.get("ad_rotation", "OPTIMIZE")}
    write_only: list[str] = []
    if a.get("default_bid") is not None:
        fields["cpc_bid_micros"] = micros(a["default_bid"], f"{where} default bid")
    if a.get("target_cpa_override") is not None:
        fields["target_cpa_micros"] = micros(a["target_cpa_override"], f"{where} target CPA")
    fields.update(settings.fields(["target_roas_override"], a, cid)[0])
    if "search_term_matching" in group and group["search_term_matching"] is not None:
        fields["ai_max_ad_group_setting.disable_search_term_matching"] = not settings.switch(group["search_term_matching"], "search_term_matching")
    if a.get("audience_mode"):
        fields["targeting_setting.target_restrictions"] = [
            {"targeting_dimension": "AUDIENCE", "bid_only": a["audience_mode"] == "OBSERVATION"}]
        write_only.append("targeting_setting.target_restrictions")
    if a.get("excluded_account_assets"):
        fields["excluded_parent_asset_field_types"] = list(a["excluded_account_assets"])
    _url_options(a, fields, write_only)
    ref = f"ad_groups[{index}]"
    items = [ItemChange(resource="ad_group", key=key, operation="CREATE", fields=fields, name=where, temp_id=True,
                        write_only=write_only, ref=ref)]

    def criterion(fields: dict[str, Any], label: str, item_ref: str = ref) -> None:
        items.append(_criterion(cid, ids, key, "ad_group", {"status": "ENABLED", **fields}, f"{label} in {where}",
                                "ad_group_criterion"))
        items[-1].ref = item_ref

    for k, kw in enumerate(a["keywords"]):
        kfields = settings.keyword(kw, where)
        if kw.get("cpc_bid") is not None:
            kfields["cpc_bid_micros"] = micros(kw["cpc_bid"], f"{where} keyword '{kw['text']}' bid")
        if kw.get("final_urls"):
            kfields["final_urls"] = _urls(kw["final_urls"], f"{where} keyword '{kw['text']}'")
        criterion(kfields, f"keyword '{kfields['keyword.text']}' ({kfields['keyword.match_type'].lower()})",
                  f"{ref}.keywords[{k}]")
    for kw in a.get("negative_keywords") or []:
        criterion({**settings.keyword(kw, where), "negative": True}, f"negative keyword '{kw['text']}'")
    for audience in a.get("audiences") or []:
        criterion(settings.audience(cid, audience), f"audience {settings.audience_label(audience)}")
    for demo in a.get("demographics") or []:
        field, value = demographic(demo, where)
        criterion({field: value, "negative": True}, f"excluded {value.lower()}")
    for list_id in a.get("brand_inclusions") or []:
        criterion(settings.brand_list(cid, list_id), f"brand list {list_id}")
    for url in a.get("url_inclusions") or []:
        criterion(settings.webpage(url), f"URL inclusion {url}")
        items[-1].write_only.append("webpage.conditions")
    for loc in a.get("locations_of_interest") or []:
        criterion(settings.location(loc), f"location of interest {loc}")

    ads = list(a["ads"])
    if len(ads) > ADS_PER_GROUP:
        raise ValueError(f"{where}: {len(ads)} responsive search ads; at most {ADS_PER_GROUP} can be enabled.")
    for i, ad in enumerate(ads, 1):
        items.append(ItemChange(
            resource="ad_group_ad", key=_rn(cid, "adGroupAds", f"{key}~{ids.next()}"), operation="CREATE",
            fields={"ad_group": key, "status": "PAUSED", **_ad_fields(ad, f"{where}, ad {i}")},
            name=f"ad {i} in {where}", ref=f"{ref}.ads[{i - 1}]",
        ))
    return items


def build_search_tree(cid: str, tree: dict[str, Any], *, check_cap: bool = True) -> list[ItemChange]:
    """The operations of a Search launch, in Google's order (budget, campaign, its criteria and assets, then each ad
    group with its criteria and ads)."""
    ids = _Ids()
    groups = tree.get("ad_groups") or []
    if tree.get("campaign_id"):
        campaign_key = _rn(cid, "campaigns", str(tree["campaign_id"]).strip())
        items: list[ItemChange] = []
        group_status = "PAUSED"
    else:
        if not isinstance(tree.get("campaign"), dict):
            raise ValueError("Give the campaign's answers, or campaign_id to add ad groups to a campaign that exists.")
        refused = Refusals()
        with refused.part("campaign"):
            items, campaign_key, _name = campaign_items(
                cid, ids, tree["campaign"], kind="search_campaign", channel_type="SEARCH", bidding=SEARCH_BIDDING,
                shared_budget_ok=True)
        refused.check()
        group_status = "PAUSED"
        if not groups:
            raise ValueError("A new Search campaign needs at least one ad group with keywords and an ad.")
    refused = Refusals()
    for index, group in enumerate(groups):
        with refused.part(f"ad_groups[{index}]"):
            items += _ad_group_items(cid, ids, campaign_key, group, group_status, index)
    refused.check()
    if check_cap and operation_count(items) > MAX_OPERATIONS:
        raise ValueError(f"This launch is {operation_count(items):,} operations; Google takes at most 10,000 in one request.")
    return items


def _performance_max(cid: str, tree: dict[str, Any], *, check_cap: bool = True) -> list[ItemChange]:
    from . import performance_max  # it builds on this module

    return performance_max.build(cid, tree, check_cap)


def _shopping(cid: str, tree: dict[str, Any], *, check_cap: bool = True) -> list[ItemChange]:
    from . import shopping  # it builds on this module

    return shopping.build(cid, tree, check_cap)


def _demand_gen(cid: str, tree: dict[str, Any], *, check_cap: bool = True) -> list[ItemChange]:
    from . import demand_gen  # it builds on this module

    return demand_gen.build(cid, tree, check_cap)


#: The builder of each campaign type: (customer id, tree, check_cap) -> the launch's operations.
BUILDERS: dict[str, Callable[..., list[ItemChange]]] = {"SEARCH": build_search_tree, "PERFORMANCE_MAX": _performance_max,
                                                        "SHOPPING": _shopping, "DEMAND_GEN": _demand_gen}
#: The tree key that holds each type's children (ad groups, or Performance Max's asset groups).
CHILD_KEY = {"SEARCH": "ad_groups", "PERFORMANCE_MAX": "asset_groups", "SHOPPING": "ad_groups", "DEMAND_GEN": "ad_groups"}


def check_children(campaign_type: str, tree: dict[str, Any]) -> None:
    """Refuses a tree that holds another type's children (``ad_groups`` in a Performance Max launch)."""
    if campaign_type not in CHILD_KEY:
        raise ValueError(f"campaign_type must be one of {', '.join(CHILD_KEY)}.")
    wrong = sorted(k for k in CHILD_KEY.values() if k != CHILD_KEY[campaign_type] and k in tree)
    if wrong:
        raise ValueError(f"A {campaign_type} launch holds {CHILD_KEY[campaign_type]!r}, not {wrong[0]!r}.")


def build_tree(campaign_type: str, cid: str, tree: dict[str, Any], *, check_cap: bool = True) -> list[ItemChange]:
    """The operations of a launch of ``campaign_type``, by that type's builder."""
    check_children(campaign_type, tree)
    return BUILDERS[campaign_type](cid, tree, check_cap=check_cap)


def operation_count(items: list[ItemChange]) -> int:
    return len(items)
