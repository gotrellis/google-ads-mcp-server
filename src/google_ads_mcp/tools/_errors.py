"""Format Google Ads API errors into concise, actionable messages.

Tool ``call`` functions let exceptions propagate (see ``server.py``): the MCP
SDK turns a raised exception into a ``CallToolResult`` with ``isError=True`` and
the exception's string as the text content, which is how the parent (clio-idx)
detects failures. A raw ``GoogleAdsException`` stringifies to a verbose,
multi-line proto dump, so this collapses it to the per-error messages plus the
request id — what a human (or the parent's error UI) actually needs.
"""

from __future__ import annotations

from google.ads.googleads.errors import GoogleAdsException


def google_ads_error_message(exc: GoogleAdsException) -> str:
    """Return a one-or-more-line summary of a ``GoogleAdsException``.

    Reads ``exc.failure.errors[].message`` (the actionable text, e.g.
    "Too low.", "Resource was not found.") and the request id. Falls back to
    ``str(exc)`` if the failure carries no per-error messages.
    """
    request_id = getattr(exc, "request_id", None)
    errors = getattr(getattr(exc, "failure", None), "errors", []) or []
    if any(_is_eu_declaration_error(err) for err in errors):
        suffix = f" (request_id={request_id})" if request_id else ""
        return (
            "EU political advertising declaration required: Google refuses changes on this account until "
            "every campaign declares whether it contains EU political advertising (update_campaign "
            "contains_eu_political_advertising). Find them with "
            f"campaign.missing_eu_political_advertising_declaration = true.{suffix}"
        )
    messages = [
        err.message
        for err in getattr(getattr(exc, "failure", None), "errors", []) or []
        if getattr(err, "message", None)
    ]
    detail = "; ".join(messages) if messages else str(exc)
    if request_id:
        return f"Google Ads API error (request_id={request_id}): {detail}"
    return f"Google Ads API error: {detail}"


_EU_DECLARATION_CODE = "EU_POLITICAL_ADVERTISING_DECLARATION_REQUIRED"


def _is_eu_declaration_error(err: object) -> bool:
    mutate_error = getattr(getattr(err, "error_code", None), "mutate_error", None)
    name = getattr(mutate_error, "name", mutate_error)
    return name == _EU_DECLARATION_CODE
