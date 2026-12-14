"""Tool: list_invoices — Google's invoices for one month (InvoiceService.ListInvoices). Read-only."""

from __future__ import annotations

import json
from typing import Any

import grpc
from google.ads.googleads.errors import GoogleAdsException
from mcp.types import TextContent, Tool

from ._errors import google_ads_error_message

MAX_INVOICES = 50
_MONTHS = [
    "JANUARY",
    "FEBRUARY",
    "MARCH",
    "APRIL",
    "MAY",
    "JUNE",
    "JULY",
    "AUGUST",
    "SEPTEMBER",
    "OCTOBER",
    "NOVEMBER",
    "DECEMBER",
]

TOOL = Tool(
    name="list_invoices",
    description=(
        "Google Ads invoices issued in one `year` and `month` (1-12) for an account billed monthly: invoice number, "
        "issue and due dates, subtotal, tax and total in the invoice's own currency, and the PDF link. Without "
        "`billing_setup_id` it uses the account's approved billing setup. Up to 50 invoices. Read-only; billing "
        "changes are not possible here. Invoices cover the month before they are issued. Accounts paid by card or "
        "without billing access have none or are refused: say so."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "customer_id": {
                "type": "string",
                "description": "Account id, digits, from list_accessible_customers.",
            },
            "billing_setup_id": {
                "type": "string",
                "description": "Billing setup id; default the account's approved one.",
            },
            "year": {"type": "integer", "description": "Issue year, 2019 or later."},
            "month": {"type": "integer", "description": "Issue month, 1 to 12."},
        },
        "required": ["customer_id", "year", "month"],
    },
)


def _amount(micros: Any) -> float:
    return round((micros or 0) / 1_000_000, 2)


def call(client: Any, arguments: dict[str, Any]) -> list[TextContent]:
    customer_id = str(arguments["customer_id"]).replace("-", "").strip()
    year, month = int(arguments["year"]), int(arguments["month"])
    if year < 2019 or not 1 <= month <= 12:
        raise ValueError("year must be 2019 or later and month 1 to 12.")
    try:
        used = None
        setup = str(arguments.get("billing_setup_id") or "").replace("-", "").strip()
        if not setup:
            rows = list(
                client.get_service("GoogleAdsService").search(
                    customer_id=customer_id,
                    query="SELECT billing_setup.id FROM billing_setup WHERE billing_setup.status = 'APPROVED'",
                )
            )
            if not rows:
                return [
                    TextContent(
                        type="text",
                        text=json.dumps(
                            {
                                "invoices": [],
                                "note": "This account has no approved billing setup (it may pay by card or through a manager), so there are no invoices to list.",
                            }
                        ),
                    )
                ]
            setup = str(rows[0].billing_setup.id)
            if len(rows) > 1:
                used = f"The account has {len(rows)} approved billing setups; showing setup {setup}. Pass billing_setup_id for another."
        response = client.get_service("InvoiceService").list_invoices(
            request={
                "customer_id": customer_id,
                "billing_setup": f"customers/{customer_id}/billingSetups/{setup}",
                "issue_year": str(year),
                "issue_month": _MONTHS[month - 1],
            }
        )
    except GoogleAdsException as exc:
        raise RuntimeError(
            google_ads_error_message(exc)
            + " Invoices need billing access on the account."
        ) from exc
    except grpc.RpcError as exc:  # not a Google Ads error (the service down, a deadline): its status, in words
        code = exc.code() if callable(getattr(exc, "code", None)) else None
        status = f" ({code.name.lower().replace('_', ' ')})" if code is not None else ""
        details = exc.details() if callable(getattr(exc, "details", None)) else ""
        raise RuntimeError(
            f"Google couldn't list the invoices{status}: {(details or 'no reason given').rstrip('.')}. Try again in a minute."
        ) from exc
    invoices = list(response.invoices)
    payload = {
        "issued": f"{year}-{month:02d}",
        "invoices": [
            {
                "invoice_number": inv.id,
                "issue_date": inv.issue_date,
                "due_date": inv.due_date,
                "service_period": f"{inv.service_date_range.start_date} to {inv.service_date_range.end_date}",
                "currency": inv.currency_code,
                "subtotal": _amount(inv.subtotal_amount_micros),
                "tax": _amount(inv.tax_amount_micros),
                "total": _amount(inv.total_amount_micros),
                "pdf_url": inv.pdf_url,
            }
            for inv in invoices[:MAX_INVOICES]
        ],
    }
    if used:
        payload["billing_setup_note"] = used
    if len(invoices) > MAX_INVOICES:
        payload["note"] = (
            f"Showing the first {MAX_INVOICES} of {len(invoices)} invoices."
        )
    return [TextContent(type="text", text=json.dumps(payload))]
