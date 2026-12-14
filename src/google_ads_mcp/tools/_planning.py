"""Shared helpers for the keyword research tools (KeywordPlanIdeaService). Not a tool.

Google allows about one Keyword Planner call per second per account and answers faster calls with
RESOURCE_EXHAUSTED, so every call is paced here and retried twice before a plain error. Languages
come from Google (``language_constant``), never from a table of our own.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any, TypeVar

import grpc
from google.ads.googleads.errors import GoogleAdsException

from ._errors import google_ads_error_message

T = TypeVar("T")

#: Seconds between Keyword Planner calls on one account (Google: 1 request per second per customer).
MIN_GAP = 1.0
RETRY_SLEEPS = (1, 2)
MAX_LOCATIONS = 10
NETWORKS = ("google_search", "google_search_and_partners")

# ponytail: per-process pacing; Google's own RESOURCE_EXHAUSTED + retry covers several processes at once.
_LAST_CALL: dict[str, float] = {}
_LOCK = threading.Lock()
_LANGUAGES: dict[str, tuple[str, str]] = {}


def pace(
    customer_id: str,
    *,
    now: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = time.sleep,
) -> None:
    """Wait until at least ``MIN_GAP`` seconds have passed since this account's last call."""
    with _LOCK:
        last = _LAST_CALL.get(customer_id)
        current = now()
        if last is not None and current - last < MIN_GAP:
            sleep(MIN_GAP - (current - last))
            current = now()
        _LAST_CALL[customer_id] = current


def _rate_limited(exc: BaseException) -> bool:
    # The google-ads client raises a rate limit as a bare grpc.RpcError (its interceptor does not wrap
    # RESOURCE_EXHAUSTED into a GoogleAdsException); a wrapped one keeps the RpcError on ``.error``.
    rpc = exc.error if isinstance(exc, GoogleAdsException) else exc
    code = getattr(rpc, "code", None)
    return callable(code) and code() == grpc.StatusCode.RESOURCE_EXHAUSTED


def with_retry(fn: Callable[[], T], *, sleep: Callable[[float], Any] = time.sleep) -> T:
    """``fn()``, retried on Google's rate limit; any Google error leaves as one plain sentence."""
    for attempt in range(len(RETRY_SLEEPS) + 1):
        try:
            return fn()
        except (GoogleAdsException, grpc.RpcError) as exc:
            if not _rate_limited(exc):
                if isinstance(exc, GoogleAdsException):
                    raise RuntimeError(google_ads_error_message(exc)) from exc
                raise
            if attempt == len(RETRY_SLEEPS):
                raise RuntimeError(
                    "Google is limiting keyword research calls on this account right now. Try again in a minute."
                ) from exc
            sleep(RETRY_SLEEPS[attempt])
    raise AssertionError("unreachable")


def language_resource(
    client: Any, customer_id: str, language: str | None
) -> tuple[str, str] | None:
    """``(resource name, name)`` for a language given by name or code; ``None`` = every language."""
    wanted = str(language or "").strip().lower()
    if not wanted:
        return None
    if not _LANGUAGES:
        query = (
            "SELECT language_constant.id, language_constant.code, language_constant.name "
            "FROM language_constant WHERE language_constant.targetable = TRUE"
        )
        rows = with_retry(
            lambda: list(
                client.get_service("GoogleAdsService").search(
                    customer_id=customer_id, query=query
                )
            )
        )
        for row in rows:
            lc = row.language_constant
            entry = (f"languageConstants/{lc.id}", lc.name)
            _LANGUAGES[str(lc.code).lower()] = entry
            _LANGUAGES[str(lc.name).lower()] = entry
    if wanted not in _LANGUAGES:
        raise ValueError(
            f"Unknown language '{language}'. Use a name such as English or a code such as en."
        )
    return _LANGUAGES[wanted]


def location_resources(ids: Any) -> list[str]:
    """Google location ids (digits) as resource names; place names go through ``find_locations`` first."""
    cleaned = [str(item).replace("-", "").strip() for item in ids or []]
    if len(cleaned) > MAX_LOCATIONS:
        raise ValueError(f"Give at most {MAX_LOCATIONS} locations.")
    for item in cleaned:
        if not item.isdigit():
            raise ValueError(
                f"'{item}' is not a Google location id. Call find_locations with the place name first."
            )
    return [f"geoTargetConstants/{item}" for item in cleaned]


def account_currency(client: Any, customer_id: str) -> str:
    """The account's currency code, read from Google (one query); "" when Google won't say, so the answer still comes."""
    try:
        rows = with_retry(lambda: list(client.get_service("GoogleAdsService").search(
            customer_id=customer_id, query="SELECT customer.currency_code FROM customer")))
    except (GoogleAdsException, grpc.RpcError, RuntimeError):
        return ""
    return str(rows[0].customer.currency_code) if rows else ""


def location_names(client: Any, customer_id: str, resources: list[str]) -> list[str]:
    """Place names for location resource names; a failed read leaves the id, never an error."""
    ids = [r.split("/")[-1] for r in resources]
    if not ids:
        return []
    query = (
        "SELECT geo_target_constant.id, geo_target_constant.canonical_name FROM geo_target_constant "
        f"WHERE geo_target_constant.id IN ({', '.join(ids)})"
    )
    try:
        rows = list(
            client.get_service("GoogleAdsService").search(
                customer_id=customer_id, query=query
            )
        )
        names = {
            str(r.geo_target_constant.id): r.geo_target_constant.canonical_name
            for r in rows
        }
    except (GoogleAdsException, grpc.RpcError, RuntimeError):  # a name is a nicety: fall back to the id
        names = {}
    return [names.get(i) or i for i in ids]


def network_enum(client: Any, network: str | None) -> tuple[Any, str]:
    """The Keyword Planner network: Google search only unless search partners are asked for."""
    name = str(network or NETWORKS[0]).strip().lower()
    if name not in NETWORKS:
        raise ValueError(f"network must be one of {', '.join(NETWORKS)}.")
    return getattr(client.enums.KeywordPlanNetworkEnum, name.upper()), name


def _money(micros: Any) -> float | None:
    return round(micros / 1_000_000, 2) if micros else None


def _known_months(metrics: Any) -> list[Any]:
    # MonthOfYear: UNSPECIFIED = 0, UNKNOWN = 1, JANUARY = 2 ... DECEMBER = 13.
    return [v for v in metrics.monthly_search_volumes if 2 <= int(v.month.value) <= 13]


def month_labels(metrics: Any) -> list[str]:
    """The trend's months as YYYY-MM, once per answer (every keyword in one call shares them)."""
    return [f"{v.year}-{int(v.month.value) - 1:02d}" for v in _known_months(metrics)]


def _given(metrics: Any, name: str) -> Any:
    """An optional number Google may leave out (too little data): None then, never the 0 an unset field reads as."""
    return getattr(metrics, name) if name in metrics else None


def metrics_row(text: str, metrics: Any, currency: str) -> dict[str, Any]:
    """One keyword's numbers, flat, with money in the account's currency; the trend is bare counts
    in the order of ``settings.trend_months`` (labels per keyword made a 200-idea answer too big for chat). What Google
    doesn't know (no volume, competition UNSPECIFIED / UNKNOWN) is None."""
    competition = metrics.competition.name
    return {
        "keyword": text,
        "avg_monthly_searches": _given(metrics, "avg_monthly_searches"),
        "monthly_searches": [v.monthly_searches for v in _known_months(metrics)],
        "competition": None if competition in ("UNSPECIFIED", "UNKNOWN") else competition,
        "competition_index": _given(metrics, "competition_index"),
        "top_of_page_bid_low": _money(metrics.low_top_of_page_bid_micros),
        "top_of_page_bid_high": _money(metrics.high_top_of_page_bid_micros),
        "currency": currency,
    }
