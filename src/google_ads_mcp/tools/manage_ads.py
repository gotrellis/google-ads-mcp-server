"""Tool: manage_ads — responsive search ads: status, copy, landing page; create a new one.

Google updates a responsive search ad in place (AdService) and keeps its performance data, so new copy is an update,
not create-and-pause. Headlines and descriptions are replaced as a whole list. New ads are created paused unless the
call says otherwise.
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from . import _area
from ._engine import ItemChange

LABELS = {
    "responsive_search_ad.headlines": "headlines",
    "responsive_search_ad.descriptions": "descriptions",
    "responsive_search_ad.path1": "display path 1",
    "responsive_search_ad.path2": "display path 2",
    "final_urls": "landing page",
}

TOOL = Tool(
    name="manage_ads",
    description=(
        "Change responsive search ads. UPDATE (ad_group_id + ad_id): status (ENABLED/PAUSED), headlines (3-15, each "
        "<= 30 characters), descriptions (2-4, each <= 90), final_urls, path1/path2 (<= 15); headline and description "
        "lists replace the current ones. CREATE (ad_group_id, headlines, descriptions, final_urls, optional path1/path2, "
        "status default PAUSED)." + _area.PREVIEW_NOTE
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
                    },
                    "required": ["ad_group_id"],
                },
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id", "items"],
    },
)


def _texts(values: Any, what: str, low: int, high: int, limit: int) -> list[dict[str, str]]:
    texts = [str(v).strip() for v in values or [] if str(v).strip()]
    if not low <= len(texts) <= high:
        raise ValueError(f"{what}: give {low} to {high}.")
    for text in texts:
        if len(text) > limit:
            raise ValueError(f"{what}: '{text[:20]}...' is over {limit} characters.")
    return [{"text": t} for t in texts]


def _urls(values: Any) -> list[str]:
    urls = [str(u).strip() for u in values or [] if str(u).strip()]
    if not urls or not all(u.startswith(("http://", "https://")) for u in urls):
        raise ValueError("final_urls must be full web addresses (https://...).")
    return urls


def _copy_fields(item: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if item.get("headlines") is not None:
        fields["responsive_search_ad.headlines"] = _texts(item["headlines"], "headlines", 3, 15, 30)
    if item.get("descriptions") is not None:
        fields["responsive_search_ad.descriptions"] = _texts(item["descriptions"], "descriptions", 2, 4, 90)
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
    for index, item in enumerate(_area.items_of(arguments)):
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
        copy = _copy_fields(item)
        if copy:
            warnings = []
            if "responsive_search_ad.headlines" in copy:
                warnings.append("Replaces all current headlines with the ones listed.")
            if "responsive_search_ad.descriptions" in copy:
                warnings.append("Replaces all current descriptions with the ones listed.")
            changes.append(
                ItemChange(resource="ad", key=f"customers/{cid}/ads/{ad_id}", operation="UPDATE", fields=copy,
                           entity="Responsive search ad", name=f"Ad {ad_id}", warnings=warnings, labels=LABELS)
            )
            pending.append((changes[-1], [f"Ad {ad_id} in ", (f"customers/{cid}/adGroups/{ad_group_id}", "ad group")]))
        if item.get("status") is None and not copy:
            raise ValueError(f"Ad {ad_id}: nothing to change.")
    _area.name_all(client, cid, pending)
    return _area.respond(client, arguments, cid, changes)
