"""Tool: manage_negative_keywords — negative keywords at campaign, ad group or shared-list level.

Inputs copied from Google's own Ads MCP server (googleads/google-ads-mcp PR #153, ``manage_negative_keywords``) so
moving to it later is a rename. The preview warns, as Google's does, about a one-word broad negative, names the active
keywords a new negative would block, and for a shared list names the campaigns it reaches. Negatives already there are
skipped. REMOVE refuses anything that is not a negative keyword.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area, _engine
from ._engine import ItemChange

MAX_KEYWORDS = 5000
MATCH_TYPES = ("EXACT", "PHRASE", "BROAD")
#: level -> (criterion resource, parent field, criterion path segment, parent path segment)
LEVELS = {
    "CAMPAIGN": ("campaign_criterion", "campaign", "campaignCriteria", "campaigns"),
    "AD_GROUP": ("ad_group_criterion", "ad_group", "adGroupCriteria", "adGroups"),
    "SHARED_SET": ("shared_criterion", "shared_set", "sharedCriteria", "sharedSets"),
}

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {}  # adds and removes negatives

TOOL = Tool(
    name="manage_negative_keywords",
    description=(
        "Add (CREATE) or remove (REMOVE) negative keywords at level CAMPAIGN, AD_GROUP or SHARED_SET. CREATE: target_id "
        "(the campaign, ad group or shared list) and keywords [{text, match_type EXACT/PHRASE/BROAD}] (up to 5,000); "
        "already-present negatives are skipped. REMOVE: target_id + criterion_ids, or criterion_resource_names; refuses "
        "positive keywords. The preview warns on one-word broad negatives, names active keywords a negative would "
        "block, and names the campaigns a shared list reaches." + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["CREATE", "REMOVE"]},
            "level": {"type": "string", "enum": list(LEVELS)},
            "target_id": {"type": "string"},
            "keywords": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}, "match_type": {"type": "string", "enum": list(MATCH_TYPES)}},
                    "required": ["text", "match_type"],
                },
            },
            "criterion_ids": {"type": "array", "items": {"type": "string"}},
            "criterion_resource_names": {"type": "array", "items": {"type": "string"}},
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "operation", "level"],
    },
)


def blocks(negative: str, match: str, positive: str) -> bool:
    """Whether a negative keyword stops searches a positive keyword's text would match (Google's matching, simplified)."""
    neg, pos = negative.lower().split(), positive.lower().split()
    if match == "EXACT":
        return neg == pos
    if match == "PHRASE":
        return any(pos[i : i + len(neg)] == neg for i in range(len(pos) - len(neg) + 1))
    return set(neg) <= set(pos)


def _search(client: Any, cid: str, query: str) -> list[Any]:
    service = client.get_service("GoogleAdsService")
    return list(service.search(customer_id=cid, query=query))


def _existing(client: Any, cid: str, level: str, parent: str) -> dict[tuple[str, str], str]:
    """(text lowercased, match type) -> resource name of each negative already on ``parent``."""
    resource, parent_field, _, _ = LEVELS[level]
    negative = "" if level == "SHARED_SET" else f" AND {resource}.negative = TRUE"
    query = (
        f"SELECT {resource}.resource_name, {resource}.keyword.text, {resource}.keyword.match_type FROM {resource} "
        f"WHERE {resource}.{parent_field} = '{parent}' AND {resource}.type = 'KEYWORD'{negative}"
    )
    out = {}
    for row in _search(client, cid, query):
        found = getattr(row, resource)
        out[(str(found.keyword.text).lower(), str(_engine._plain(found.keyword.match_type)))] = str(found.resource_name)
    return out


def _attached(client: Any, cid: str, shared_set: str) -> list[tuple[str, str]]:
    query = (
        "SELECT campaign.resource_name, campaign.name FROM campaign_shared_set "
        f"WHERE campaign_shared_set.shared_set = '{shared_set}' AND campaign_shared_set.status = 'ENABLED'"
    )
    return [(row.campaign.resource_name, str(row.campaign.name)) for row in _search(client, cid, query)]


def _positives(client: Any, cid: str, scope: str) -> list[tuple[str, str]]:
    query = (
        "SELECT ad_group_criterion.keyword.text, ad_group_criterion.keyword.match_type, campaign.name, ad_group.name "
        "FROM ad_group_criterion WHERE ad_group_criterion.type = 'KEYWORD' AND ad_group_criterion.negative = FALSE "
        f"AND ad_group_criterion.status = 'ENABLED' AND {scope}"
    )
    return [(str(r.ad_group_criterion.keyword.text), f"{r.campaign.name} / {r.ad_group.name}") for r in _search(client, cid, query)]


def _create(client: Any, cid: str, level: str, target: str, keywords: Any) -> tuple[list[ItemChange], list[dict]]:
    resource, parent_field, criteria, parents = LEVELS[level]
    if not isinstance(keywords, list) or not 1 <= len(keywords) <= MAX_KEYWORDS:
        raise ValueError(f"Give 1 to {MAX_KEYWORDS:,} keywords.")
    parent = f"customers/{cid}/{parents}/{target}"
    parent_name = str(_area.current(client, cid, parent_field, parent, ["name"]).get("name") or parent)
    existing = _existing(client, cid, level, parent)
    reach: list[str] = []
    if level == "SHARED_SET":
        attached = _attached(client, cid, parent)
        reach = [name for _, name in attached]
        scope = "campaign.resource_name IN (" + ", ".join(f"'{rn}'" for rn, _ in attached) + ")" if attached else ""
    elif level == "CAMPAIGN":
        scope = f"campaign.resource_name = '{parent}'"
    else:
        scope = f"ad_group_criterion.ad_group = '{parent}'"
    positives = _positives(client, cid, scope) if scope else []
    changes, skipped = [], []
    for index, keyword in enumerate(keywords):
        text = str((keyword or {}).get("text") or "").strip()
        match = str((keyword or {}).get("match_type") or "").upper()
        if not text or match not in MATCH_TYPES:
            raise ValueError("Each keyword needs text and match_type (EXACT, PHRASE or BROAD).")
        there = existing.get((text.lower(), match))
        if there is not None:
            skipped.append({"text": text, "match_type": match, "reason": "already a negative here",
                            **({"criterion_id": there.rsplit("~", 1)[-1]} if there else {})})
            continue
        existing[(text.lower(), match)] = ""  # added by this call
        warnings = []
        if match == "BROAD" and len(text.split()) == 1:
            warnings.append(f"A one-word broad negative blocks every search containing '{text}'.")
        hit = [f"{pos} ({where})" for pos, where in positives if blocks(text, match, pos)]
        if hit:
            more = f" and {len(hit) - 5} more" if len(hit) > 5 else ""
            warnings.append(f"Blocks active keywords: {', '.join(hit[:5])}{more}.")
        if reach:
            warnings.append(f"The shared list applies to {len(reach)} campaigns: {', '.join(reach)}.")
        fields: dict[str, Any] = {parent_field: parent}
        if level != "SHARED_SET":
            fields["negative"] = True
        fields.update({"keyword.text": text, "keyword.match_type": match})
        changes.append(
            ItemChange(resource=resource, key=f"customers/{cid}/{criteria}/{target}~-{index + 1}", operation="CREATE",
                       fields=fields, entity=f"Negative keyword on {parent_name}", name=f"{text} ({match.lower()})",
                       warnings=warnings, labels={"keyword.text": "negative keyword", "keyword.match_type": "match type",
                                                  "negative": ""})
        )
    return changes, skipped


def _remove(client: Any, cid: str, level: str, arguments: dict[str, Any]) -> list[ItemChange]:
    resource, _, criteria, _ = LEVELS[level]
    keys = [_area.resource_name(rn, cid, criteria) for rn in arguments.get("criterion_resource_names") or [] if str(rn).strip()]
    if not keys:
        target = _area.digits(arguments.get("target_id"), "target_id")
        keys = [f"customers/{cid}/{criteria}/{target}~{_area.digits(c, 'criterion_id')}" for c in arguments.get("criterion_ids") or []]
    if not keys:
        raise ValueError("Give criterion_ids with target_id, or criterion_resource_names.")
    for key in keys:
        if not key.startswith(f"customers/{cid}/{criteria}/"):
            raise ValueError(f"{key} is not a {level.lower()} criterion of this account.")
    checks = ["type"] if level == "SHARED_SET" else ["type", "negative"]
    probes = [ItemChange(resource=resource, key=key, operation="UPDATE", fields=dict.fromkeys(checks)) for key in keys]
    now = _engine.read_current(client, cid, probes)
    for key in keys:
        found = now.get(key)
        if found is None:
            raise ValueError(f"{key} was not found in this account.")
        if found.get("type") != "KEYWORD" or (level != "SHARED_SET" and found.get("negative") is not True):
            raise ValueError(f"{key} is not a negative keyword; positive keywords are removed with manage_keywords.")
    reads = [] if level == "SHARED_SET" else ["status"]
    return [ItemChange(resource=resource, key=key, operation="REMOVE", entity="Negative keyword", name_field="keyword.text", reads=reads)
            for key in keys]


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    operation = str(arguments.get("operation") or "").upper()
    level = str(arguments.get("level") or "").upper()
    if level not in LEVELS:
        raise ValueError("level must be CAMPAIGN, AD_GROUP or SHARED_SET.")
    if operation == "CREATE":
        target = _area.digits(arguments.get("target_id"), "target_id")
        changes, skipped = _create(client, cid, level, target, arguments.get("keywords"))
        return _area.respond(client, arguments, cid, changes, {"skipped": skipped} if skipped else None)
    if operation == "REMOVE":
        return _area.respond(client, arguments, cid, _remove(client, cid, level, arguments))
    raise ValueError("operation must be CREATE or REMOVE.")
