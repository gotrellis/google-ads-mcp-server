"""Absolute safety ceilings for the write engine (defense-in-depth backstops).

The parent (clio-idx) enforces the real, tighter ceilings; these only reject
clearly out-of-range values on any path (incl. a direct chat-agent call), so a
fat-fingered or injected value never reaches a live account.

The ceilings are set in US dollars and scaled to the account's currency by
``FACTORS``, so an ordinary budget in won, rupiah or dong is not taken for a typo.
"""

from __future__ import annotations

import functools
import logging
import os

logger = logging.getLogger(__name__)

# Upper bound for a per-click bid (cpc_bid_micros), in US dollar micros.
# Default 10_000_000_000 (~$10,000 CPC) — far above any sane bid, so it only
# trips on a unit confusion (dollars passed as micros) or a gross typo.
# Override via GOOGLE_ADS_MAX_CPC_BID_MICROS (dollar micros; scaled like the default).
_DEFAULT_MAX_CPC_BID_MICROS = 10_000_000_000

# Upper bound for a budget or target amount, in US dollar micros; default 10_000_000_000_000 (~$10M), like the old
# budget tool. Override via GOOGLE_ADS_MAX_AMOUNT_MICROS (dollar micros; scaled like the default).
_DEFAULT_MAX_AMOUNT_MICROS = 10_000_000_000_000

#: Currency (Google Ads' codes) -> units per US dollar, rounded to the nearest power of ten. A backstop, not a rate:
#: rounding moves a ceiling at most about 3x either way, and it sits far above an ordinary amount.
#: Currencies near the dollar (or worth more) are 1.
FACTORS: dict[str, int] = {
    **dict.fromkeys((
        "AED", "AUD", "BGN", "BHD", "BND", "BOB", "CAD", "CHF", "EUR", "FJD", "GBP", "ILS", "JOD", "KWD", "MAD", "MYR",
        "NZD", "OMR", "PEN", "PLN", "QAR", "RON", "SAR", "SGD", "TND", "USD",
    ), 1),
    **dict.fromkeys(("BRL", "CNY", "CZK", "DKK", "GTQ", "HKD", "MXN", "NOK", "SEK", "TWD", "ZAR"), 10),
    **dict.fromkeys((
        "DOP", "DZD", "EGP", "INR", "ISK", "JMD", "JPY", "KES", "LKR", "PHP", "PKR", "RSD", "RUB", "THB", "TRY", "UAH",
        "UYU",
    ), 100),
    **dict.fromkeys(("ARS", "CLP", "HUF", "KRW", "KZT", "NGN", "TZS"), 1_000),
    **dict.fromkeys(("COP", "IDR", "UGX", "UZS", "VND"), 10_000),
}


@functools.cache
def _factor(currency: str) -> int:
    code = str(currency or "").strip().upper()
    if code not in FACTORS:  # once per currency (cached)
        logger.warning("No safety-ceiling factor for currency %r; using the US dollar ceilings.", code)
    return FACTORS.get(code, 1)


def _base(env: str, default: int) -> int:
    try:
        value = int(os.environ.get(env, ""))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def max_cpc_bid_micros(currency: str) -> int:
    """Upper bound for cpc_bid_micros in ``currency``: the dollar ceiling (env or default) scaled by ``FACTORS``."""
    return _base("GOOGLE_ADS_MAX_CPC_BID_MICROS", _DEFAULT_MAX_CPC_BID_MICROS) * _factor(currency)


def max_amount_micros(currency: str) -> int:
    """Upper bound for a budget or target amount in ``currency``: the dollar ceiling (env or default) scaled."""
    return _base("GOOGLE_ADS_MAX_AMOUNT_MICROS", _DEFAULT_MAX_AMOUNT_MICROS) * _factor(currency)
