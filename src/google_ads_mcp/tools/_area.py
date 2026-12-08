"""What every ``manage_<area>`` tool shares: the common inputs, money conversion, and the answer. Not a tool."""

from __future__ import annotations

import json
from typing import Any

from mcp.types import TextContent

from . import _engine
from ._engine import ItemChange

#: Inputs every area tool takes, after its own ``items`` / ``operation`` (Google's Ads MCP conventions).
COMMON_PROPERTIES: dict[str, Any] = {
    "customer_id": {"type": "string", "description": "Account id, digits, from list_accessible_customers."},
    "validate_only": {
        "type": "boolean",
        "description": "Default true: preview only, nothing changes; returns change_items (current and new value per "
        "field) and a checksum. Show them to the user; apply only after approval, with validate_only=false, the same "
        "parameters and the checksum.",
    },
    "checksum": {"type": "string", "description": "From the preview; required when validate_only=false."},
    "allow_large_change": {
        "type": "boolean",
        "description": f"Allow an amount more than {_engine.JUMP_FACTOR}x up or down from its current value.",
    },
}

PREVIEW_NOTE = (
    " Preview first (validate_only, the default): nothing changes until the same call is sent with "
    "validate_only=false and the preview's checksum, after the user approves. The answer to that call says per item "
    "whether Google applied it (read back), refused it, or could not be confirmed."
)


def customer_id(arguments: dict[str, Any]) -> str:
    value = str(arguments.get("customer_id") or "").replace("-", "").strip()
    if not value.isdigit():
        raise ValueError("customer_id must be the account's digits.")
    return value


def digits(value: Any, what: str) -> str:
    text = str(value or "").replace("-", "").strip()
    if not text.isdigit():
        raise ValueError(f"{what} must be digits.")
    return text


def resource_name(value: Any, cid: str, segment: str) -> str:
    """A resource name of this account and kind (``customers/{cid}/{segment}/...``); refuses anything else, so a
    quote or another account's item never reaches a query."""
    import re

    text = str(value or "").strip()
    if not re.fullmatch(rf"customers/{cid}/{re.escape(segment)}/[A-Za-z0-9_~-]+", text):
        raise ValueError(f"'{text[:60]}' is not a {segment} resource name of this account.")
    return text


def micros(amount: Any, what: str = "amount") -> int:
    """An amount in the account's currency (e.g. 25.50) as micros; must be more than 0."""
    try:
        value = float(amount)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number in the account's currency.") from None
    if value <= 0:
        raise ValueError(f"{what} must be more than 0.")
    return round(value * 1_000_000)


def items_of(arguments: dict[str, Any]) -> list[dict[str, Any]]:
    items = arguments.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("Give items: a list of at least one item to change.")
    if not all(isinstance(item, dict) for item in items):
        raise ValueError("Each item must be an object.")
    return items


def status(value: Any) -> str:
    text = str(value or "").upper()
    if text not in ("ENABLED", "PAUSED"):
        raise ValueError("status must be ENABLED or PAUSED.")
    return text


def current(client: Any, cid: str, resource: str, key: str, paths: list[str]) -> dict[str, Any]:
    """Current values of ``paths`` on one item (empty dict when it does not exist)."""
    probe = ItemChange(resource=resource, key=key, operation="UPDATE", fields=dict.fromkeys(paths))
    return _engine.read_current(client, cid, [probe]).get(key, {})


def respond(
    client: Any,
    arguments: dict[str, Any],
    cid: str,
    changes: list[ItemChange],
    extra: dict[str, Any] | None = None,
    *,
    atomic: bool = False,
) -> list[TextContent]:
    if not changes:
        return [TextContent(type="text", text=json.dumps({"status": "NOTHING_TO_DO", "customer_id": cid, **(extra or {})}))]
    answer = _engine.run(
        client,
        cid,
        changes,
        validate_only=arguments.get("validate_only", True) is not False,
        checksum=arguments.get("checksum"),
        currency=str(arguments.get("_account_currency") or ""),
        allow_large_change=bool(arguments.get("allow_large_change")),
        atomic=atomic,
    )
    return [TextContent(type="text", text=json.dumps({**answer, **(extra or {})}))]
