"""Tool: set_campaign_bidding_strategy — switch a campaign's standard bidding strategy.

Sets the campaign-level (standard) bidding strategy via
``CampaignService.mutate_campaigns``. The bidding strategy is a ``oneof`` on the
Campaign, so we select the chosen member (via ``copy_from`` of an empty message,
which marks the oneof present) and put its *subfield* paths in the update mask.
The mask must reference subfields (e.g. ``target_spend.cpc_bid_ceiling_micros``),
never the parent message field ``target_spend`` — Google rejects a mask that
points at a message with subfields (``FieldMaskError.FIELD_HAS_SUBFIELDS``).
Masking a subfield of the selected member is what switches the strategy; any
subfield left unset is written as its default (no target / no bid ceiling).

Supported strategies (the modern standard set):

    MANUAL_CPC                 — manual CPC (Enhanced CPC is deprecated by Google and always written off)
    MAXIMIZE_CONVERSIONS       — maximize conversions (optional ``target_cpa_micros`` = "Target CPA")
    MAXIMIZE_CONVERSION_VALUE  — maximize conversion value (optional ``target_roas`` = "Target ROAS")
    TARGET_SPEND               — maximize clicks

A switch never silently wipes what the campaign has: the current strategy is read first, and a switch
that would drop an existing target CPA, target ROAS or bid ceiling is refused unless the call passes the
new value or ``clear_existing_targets=true``. Detaching a portfolio strategy needs ``detach_portfolio=true``.

``validate_only`` performs a dry run — strongly recommended, since a strategy
switch is often rejected on ineligible campaigns (e.g. conversion-based strategies
require conversion tracking); the dry run surfaces that without applying anything.
"""

from __future__ import annotations

import json
from typing import Any

from google.ads.googleads.errors import GoogleAdsException
from mcp.types import TextContent, Tool

from ._errors import google_ads_error_message

# strategy name -> (Campaign oneof field, its message type, mutable subfield paths
# for the update mask). The mask must reference these *subfields*, never the parent
# message field: Google rejects a mask path that points at a message that has
# subfields (FieldMaskError.FIELD_HAS_SUBFIELDS). Masking a subfield of the selected
# oneof member is what actually switches the campaign to that strategy.
_STRATEGIES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "MANUAL_CPC": ("manual_cpc", "ManualCpc", ("enhanced_cpc_enabled",)),
    "MAXIMIZE_CONVERSIONS": ("maximize_conversions", "MaximizeConversions", ("target_cpa_micros",)),
    "MAXIMIZE_CONVERSION_VALUE": ("maximize_conversion_value", "MaximizeConversionValue", ("target_roas",)),
    "TARGET_SPEND": ("target_spend", "TargetSpend", ("cpc_bid_ceiling_micros",)),
}


TOOL = Tool(
    name="set_campaign_bidding_strategy",
    description=(
        "Switch a Google Ads campaign's standard bidding strategy. bidding_strategy is one of "
        "MANUAL_CPC, MAXIMIZE_CONVERSIONS, MAXIMIZE_CONVERSION_VALUE, TARGET_SPEND (maximize clicks). "
        "Optional targets: target_cpa_micros (Target CPA, MAXIMIZE_CONVERSIONS only), target_roas "
        "(Target ROAS ratio e.g. 4.0, MAXIMIZE_CONVERSION_VALUE only), cpc_bid_ceiling_micros (TARGET_SPEND only). "
        "A switch that would remove the campaign's existing target or bid ceiling is refused unless you pass "
        "the new value or clear_existing_targets=true; leaving a portfolio strategy needs detach_portfolio=true. "
        "Pass validate_only=true for a dry run — recommended, as a switch can be rejected on "
        "ineligible campaigns."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "customer_id": {"type": "string", "description": "Customer ID owning the campaign, no dashes."},
            "campaign_id": {"type": "string", "description": "Campaign ID to update (numeric campaign.id)."},
            "bidding_strategy": {
                "type": "string",
                "enum": list(_STRATEGIES),
                "description": "The standard bidding strategy to set.",
            },
            "target_cpa_micros": {
                "type": "integer",
                "description": "Target CPA in micros (MAXIMIZE_CONVERSIONS only, optional).",
            },
            "target_roas": {
                "type": "number",
                "description": "Target ROAS as a ratio, e.g. 4.0 = 400% (MAXIMIZE_CONVERSION_VALUE only, optional).",
            },
            "cpc_bid_ceiling_micros": {
                "type": "integer",
                "description": "Maximum CPC bid in micros (TARGET_SPEND only, optional).",
            },
            "clear_existing_targets": {
                "type": "boolean",
                "description": "Allow the switch to remove the campaign's existing target CPA/ROAS or bid ceiling.",
            },
            "detach_portfolio": {
                "type": "boolean",
                "description": "Allow the switch to move the campaign off its portfolio bidding strategy.",
            },
            "validate_only": {
                "type": "boolean",
                "description": "If true, validate the change without applying it. Default false.",
            },
        },
        "required": ["customer_id", "campaign_id", "bidding_strategy"],
    },
)


def _last_segment(value: Any) -> str:
    """Accept either a bare id or a full resource name; return the trailing id."""
    return str(value).rstrip("/").split("/")[-1]


_CURRENT_QUERY = (
    "SELECT campaign.bidding_strategy_type, campaign.bidding_strategy, "
    "campaign.target_cpa.target_cpa_micros, campaign.maximize_conversions.target_cpa_micros, "
    "campaign.target_roas.target_roas, campaign.maximize_conversion_value.target_roas, "
    "campaign.target_spend.cpc_bid_ceiling_micros "
    "FROM campaign WHERE campaign.id = {campaign_id}"
)


def _attr(obj: Any, path: str) -> Any:
    for part in path.split("."):
        obj = getattr(obj, part, None)
        if obj is None:
            return None
    return obj


def _number(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _current(client: Any, customer_id: str, campaign_id: str) -> dict[str, Any]:
    """What the campaign's bidding holds now: targets that a switch could wipe, and its portfolio."""
    service = client.get_service("GoogleAdsService")
    try:
        stream = service.search_stream(customer_id=customer_id, query=_CURRENT_QUERY.format(campaign_id=campaign_id))
        rows = [row for batch in stream for row in batch.results]
    except GoogleAdsException as exc:
        raise RuntimeError(google_ads_error_message(exc)) from exc
    if not rows:
        return {"target_cpa_micros": 0.0, "target_roas": 0.0, "cpc_bid_ceiling_micros": 0.0, "portfolio": ""}
    campaign = rows[0].campaign
    return {
        "target_cpa_micros": max(
            _number(_attr(campaign, "target_cpa.target_cpa_micros")),
            _number(_attr(campaign, "maximize_conversions.target_cpa_micros")),
        ),
        "target_roas": max(
            _number(_attr(campaign, "target_roas.target_roas")),
            _number(_attr(campaign, "maximize_conversion_value.target_roas")),
        ),
        "cpc_bid_ceiling_micros": _number(_attr(campaign, "target_spend.cpc_bid_ceiling_micros")),
        "portfolio": str(_attr(campaign, "bidding_strategy") or ""),
    }


def _refusal(strategy: str, arguments: dict[str, Any], current: dict[str, Any]) -> str | None:
    """Why this switch would silently lose something the campaign has now, or None."""
    if current["portfolio"] and not arguments.get("detach_portfolio"):
        return (
            f"This campaign uses the portfolio bidding strategy {current['portfolio']}; switching would move it off. "
            "Pass detach_portfolio=true to do that on purpose."
        )
    if arguments.get("clear_existing_targets"):
        return None
    keeps = {
        "target_cpa_micros": strategy == "MAXIMIZE_CONVERSIONS" and arguments.get("target_cpa_micros") is not None,
        "target_roas": strategy == "MAXIMIZE_CONVERSION_VALUE" and arguments.get("target_roas") is not None,
        "cpc_bid_ceiling_micros": strategy == "TARGET_SPEND" and arguments.get("cpc_bid_ceiling_micros") is not None,
    }
    labels = {
        "target_cpa_micros": "target CPA",
        "target_roas": "target ROAS",
        "cpc_bid_ceiling_micros": "maximum CPC bid ceiling",
    }
    for key, label in labels.items():
        if current[key] > 0 and not keeps[key]:
            return (
                f"This switch would remove the campaign's {label} ({current[key]:g}). Pass the new {key} to keep one, "
                "or clear_existing_targets=true to remove it on purpose."
            )
    return None


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    customer_id = str(arguments["customer_id"]).replace("-", "")
    campaign_id = _last_segment(arguments["campaign_id"])
    strategy = str(arguments["bidding_strategy"]).strip().upper()
    validate_only = bool(arguments.get("validate_only", False))

    if strategy not in _STRATEGIES:
        raise ValueError(f"bidding_strategy must be one of {list(_STRATEGIES)}, got {arguments.get('bidding_strategy')!r}")

    for key in ("target_cpa_micros", "target_roas", "cpc_bid_ceiling_micros"):
        if arguments.get(key) is not None and _number(arguments[key]) <= 0:
            raise ValueError(f"{key} must be greater than 0, got {arguments[key]!r}.")

    refusal = _refusal(strategy, arguments, _current(client, customer_id, campaign_id))
    if refusal:
        raise ValueError(refusal)

    service = client.get_service("CampaignService")
    operation = client.get_type("CampaignOperation")
    campaign = operation.update
    campaign.resource_name = service.campaign_path(customer_id, campaign_id)

    field, type_name, mask_subfields = _STRATEGIES[strategy]
    # Select the oneof by copying an empty message into it — this marks the member
    # present even when no target is set, which is what a bare switch (e.g. maximize
    # clicks) needs.
    client.copy_from(getattr(campaign, field), client.get_type(type_name))
    if strategy == "MANUAL_CPC":
        # Google deprecated Enhanced CPC: always off. The leaf is still masked, because masking a
        # subfield of the member is what selects ManualCpc.
        campaign.manual_cpc.enhanced_cpc_enabled = False
    elif strategy == "MAXIMIZE_CONVERSIONS" and arguments.get("target_cpa_micros") is not None:
        campaign.maximize_conversions.target_cpa_micros = int(arguments["target_cpa_micros"])
    elif strategy == "MAXIMIZE_CONVERSION_VALUE" and arguments.get("target_roas") is not None:
        campaign.maximize_conversion_value.target_roas = float(arguments["target_roas"])
    elif strategy == "TARGET_SPEND" and arguments.get("cpc_bid_ceiling_micros") is not None:
        campaign.target_spend.cpc_bid_ceiling_micros = int(arguments["cpc_bid_ceiling_micros"])

    # Mask the strategy's *subfields*, never the parent message field: a mask path
    # that points at a message with subfields is rejected (FIELD_HAS_SUBFIELDS).
    # Masking a subfield of the selected member switches the strategy; a subfield
    # left unset is written as its default (no target CPA/ROAS, no bid ceiling).
    for subfield in mask_subfields:
        operation.update_mask.paths.append(f"{field}.{subfield}")

    request = client.get_type("MutateCampaignsRequest")
    request.customer_id = customer_id
    request.operations.append(operation)
    request.validate_only = validate_only
    try:
        response = service.mutate_campaigns(request=request)
    except GoogleAdsException as exc:
        raise RuntimeError(google_ads_error_message(exc)) from exc

    results = [r.resource_name for r in response.results]
    payload = {
        "customer_id": customer_id,
        "campaign_id": campaign_id,
        "bidding_strategy": strategy,
        "validate_only": validate_only,
        "results": results,
        "mutated": (not validate_only) and bool(results),
    }
    return [TextContent(type="text", text=json.dumps(payload))]
