"""Tool: manage_account — account-wide tracking settings and Google's auto-apply of recommendations.

Auto-tagging, the account tracking template and the account final URL suffix are the account's own (the template and
suffix go through ``settings``, the one definition the campaign tools use). Auto-apply is one subscription per
recommendation type. Account admin (users, access, manager links, billing, naming) is done in Google Ads (D74).
"""

from __future__ import annotations

from typing import Any

from mcp.types import TextContent, Tool

from .. import settings
from . import _area
from ._engine import ItemChange

#: v26 resource -> the fields this tool changes on items that exist (tests/test_change_coverage.py).
CHANGES: dict[str, frozenset[str]] = {
    "Customer": frozenset({"auto_tagging_enabled", "tracking_url_template", "final_url_suffix"}),
    "RecommendationSubscription": frozenset({"status"}),
}

TOOL = Tool(
    name="manage_account",
    description=(
        "Account-wide settings (operation UPDATE; give any of): auto_tagging (true|false: Google adds the click id "
        "to landing page URLs so Analytics can attribute; turning it off breaks that), tracking_template and "
        "final_url_suffix (the account's; '' removes it; a campaign or ad's own wins), recommendation_auto_apply "
        "({RECOMMENDATION_TYPE: true|false}: Google applies that kind of recommendation by itself; false turns it "
        "off). Send recommendation_auto_apply on its own, not with the others. Users, access, manager links, "
        "billing and the account's name are not changed from here: an admin does that in Google Ads."
        + _area.PREVIEW_NOTE
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": ["UPDATE"]},
            "auto_tagging": {"type": "boolean"},
            "tracking_template": {"type": "string"},
            "final_url_suffix": {"type": "string"},
            "recommendation_auto_apply": {
                "type": "object",
                "description": "Recommendation type (Google's name, e.g. KEYWORD, TARGET_CPA_OPT_IN) -> true to apply by itself, false to stop.",
                "additionalProperties": {"type": "boolean"},
            },
            **_area.COMMON_PROPERTIES,
        },
        "required": ["customer_id"],
    },
)

LABELS = {"auto_tagging_enabled": "auto-tagging", "tracking_url_template": "account tracking template",
          "final_url_suffix": "account final URL suffix"}


def _auto_apply(client: Any, cid: str, wanted: Any) -> list[ItemChange]:
    if not isinstance(wanted, dict) or not wanted or not all(isinstance(v, bool) for v in wanted.values()):
        raise ValueError("recommendation_auto_apply is {RECOMMENDATION_TYPE: true|false}, e.g. {\"KEYWORD\": false}.")
    keys = {}
    for kind in wanted:
        text = str(kind).strip().upper()
        if not text.replace("_", "").isalpha():
            raise ValueError(f"'{kind}' is not a recommendation type (Google's name, e.g. KEYWORD).")
        keys[kind] = f"customers/{cid}/recommendationSubscriptions/{text}"
    there = {k: _area.current(client, cid, "recommendation_subscription", rn, ["status"]) for k, rn in keys.items()}
    out = []
    for kind, on in wanted.items():
        text, status = str(kind).strip().upper(), "ENABLED" if on else "PAUSED"
        word = text.lower().replace("_", " ")
        base = dict(resource="recommendation_subscription", key=keys[kind], entity="Auto-apply", name=word,
                    labels={"status": "auto-apply", "type_": "recommendation type"})
        if there[kind]:
            out.append(ItemChange(operation="UPDATE", fields={"status": status}, **base))
        elif on:
            out.append(ItemChange(operation="CREATE", fields={"type_": text, "status": status}, **base,
                                  warnings=["Google will apply this kind of recommendation without asking."]))
    return out


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    cid = _area.customer_id(arguments)
    if str(arguments.get("operation") or "UPDATE").upper() != "UPDATE":
        raise ValueError("Only UPDATE is offered: account admin is done by an admin in Google Ads, not from Qore.")
    if "recommendation_auto_apply" in arguments:
        if any(k in arguments for k in ("auto_tagging", "tracking_template", "final_url_suffix")):
            raise ValueError("Send recommendation_auto_apply on its own, apart from the tracking settings.")
        return _area.respond(client, arguments, cid, _auto_apply(client, cid, arguments["recommendation_auto_apply"]))
    fields, _ = settings.fields(("tracking_template", "final_url_suffix"), arguments, cid)
    warnings = []
    if arguments.get("auto_tagging") is not None:
        fields["auto_tagging_enabled"] = settings.switch(arguments["auto_tagging"], "auto_tagging")
        if not fields["auto_tagging_enabled"]:
            warnings.append("Without auto-tagging, clicks carry no Google click id and Analytics can't attribute them to Google Ads.")
    if not fields:
        raise ValueError("Nothing to change: give auto_tagging, tracking_template, final_url_suffix or recommendation_auto_apply.")
    if "tracking_url_template" in fields:
        warnings.append("Applies to every campaign and ad that has no tracking template of its own.")
    return _area.respond(client, arguments, cid, [ItemChange(
        resource="customer", key=f"customers/{cid}", operation="UPDATE", fields=fields, entity="Account",
        name_field="descriptive_name", labels=LABELS, warnings=warnings)])
