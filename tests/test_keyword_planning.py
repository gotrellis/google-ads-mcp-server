"""Keyword research: shared helpers (pacing, retry, language lookup, row shaping) and the three tools.

Run with: ``uv run python -m unittest tests.test_keyword_planning``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from google.ads.googleads.errors import GoogleAdsException

from google_ads_mcp.tools import _planning


def _google_error(code_name: str, message: str = "boom") -> GoogleAdsException:
    error = SimpleNamespace(code=lambda: SimpleNamespace(name=code_name))
    failure = SimpleNamespace(errors=[SimpleNamespace(message=message)])
    return GoogleAdsException(error, None, failure, "req-1")


def _languages_client(rows=None):
    rows = rows or [
        SimpleNamespace(language_constant=SimpleNamespace(id=1000, code="en", name="English")),
        SimpleNamespace(language_constant=SimpleNamespace(id=1002, code="fr", name="French")),
    ]
    service = mock.Mock()
    service.search.return_value = rows
    client = mock.Mock()
    client.get_service.return_value = service
    return client, service


def _month(name: str) -> SimpleNamespace:
    return SimpleNamespace(name=name)


def _metrics(**overrides):
    base = {
        "avg_monthly_searches": 33100,
        "monthly_search_volumes": [
            SimpleNamespace(year=2026, month=_month("OCTOBER"), monthly_searches=27100),
            SimpleNamespace(year=2026, month=_month("NOVEMBER"), monthly_searches=33100),
        ],
        "competition": SimpleNamespace(name="HIGH"),
        "competition_index": 100,
        "low_top_of_page_bid_micros": 768090,
        "high_top_of_page_bid_micros": 3500000,
    }
    return SimpleNamespace(**{**base, **overrides})


class PaceTests(unittest.TestCase):
    def setUp(self):
        _planning._LAST_CALL.clear()

    def test_pace_waits_between_calls_on_one_account(self):
        clock = iter([100.0, 100.3, 100.3])
        sleeps: list[float] = []
        _planning.pace("111", now=lambda: next(clock), sleep=sleeps.append)
        _planning.pace("111", now=lambda: next(clock), sleep=sleeps.append)
        self.assertEqual([round(s, 2) for s in sleeps], [0.7])

    def test_another_account_does_not_wait(self):
        sleeps: list[float] = []
        _planning.pace("111", now=lambda: 100.0, sleep=sleeps.append)
        _planning.pace("222", now=lambda: 100.1, sleep=sleeps.append)
        self.assertEqual(sleeps, [])


class RetryTests(unittest.TestCase):
    def test_retry_then_plain_error(self):
        calls: list[int] = []
        sleeps: list[float] = []

        def fn():
            calls.append(1)
            raise _google_error("RESOURCE_EXHAUSTED")

        with self.assertRaisesRegex(RuntimeError, "limiting keyword research calls"):
            _planning.with_retry(fn, sleep=sleeps.append)
        self.assertEqual((len(calls), sleeps), (3, [1, 2]))

    def test_other_google_errors_are_plain_once(self):
        with self.assertRaisesRegex(RuntimeError, "Google Ads API error.*Too long"):
            _planning.with_retry(lambda: (_ for _ in ()).throw(_google_error("INVALID_ARGUMENT", "Too long")))

    def test_a_retry_that_succeeds_returns(self):
        outcomes = iter([_google_error("RESOURCE_EXHAUSTED"), "ok"])

        def fn():
            item = next(outcomes)
            if isinstance(item, Exception):
                raise item
            return item

        self.assertEqual(_planning.with_retry(fn, sleep=lambda _s: None), "ok")


class LanguageTests(unittest.TestCase):
    def setUp(self):
        _planning._LANGUAGES.clear()

    def test_language_by_name_or_code(self):
        client, service = _languages_client()
        for given in ("English", "en", "EN"):
            self.assertEqual(
                _planning.language_resource(client, "111", given), ("languageConstants/1000", "English")
            )
        service.search.assert_called_once()
        self.assertIn("language_constant.targetable = TRUE", service.search.call_args.kwargs["query"])

    def test_no_language_means_all(self):
        client, service = _languages_client()
        self.assertIsNone(_planning.language_resource(client, "111", ""))
        service.search.assert_not_called()

    def test_unknown_language_is_named(self):
        client, _ = _languages_client()
        with self.assertRaisesRegex(ValueError, "Unknown language 'Klingon'"):
            _planning.language_resource(client, "111", "Klingon")


class LocationAndNetworkTests(unittest.TestCase):
    def test_location_ids_are_digits_max_10(self):
        self.assertEqual(_planning.location_resources(["2840", " 2124 "]), ["geoTargetConstants/2840", "geoTargetConstants/2124"])
        self.assertEqual(_planning.location_resources(None), [])
        with self.assertRaisesRegex(ValueError, "find_locations"):
            _planning.location_resources(["United States"])
        with self.assertRaisesRegex(ValueError, "at most 10"):
            _planning.location_resources([str(n) for n in range(11)])

    def test_network_defaults_to_google_search(self):
        client = mock.Mock()
        client.enums.KeywordPlanNetworkEnum.GOOGLE_SEARCH = "GS"
        client.enums.KeywordPlanNetworkEnum.GOOGLE_SEARCH_AND_PARTNERS = "GSP"
        self.assertEqual(_planning.network_enum(client, None), ("GS", "google_search"))
        self.assertEqual(_planning.network_enum(client, "google_search_and_partners"), ("GSP", "google_search_and_partners"))
        with self.assertRaisesRegex(ValueError, "network"):
            _planning.network_enum(client, "youtube")


class MetricsRowTests(unittest.TestCase):
    def test_metrics_row_converts_micros(self):
        row = _planning.metrics_row("wool rugs", _metrics(), "USD")
        self.assertEqual(
            row,
            {
                "keyword": "wool rugs",
                "avg_monthly_searches": 33100,
                "monthly_searches": [
                    {"month": "2026-10", "searches": 27100},
                    {"month": "2026-11", "searches": 33100},
                ],
                "competition": "HIGH",
                "competition_index": 100,
                "top_of_page_bid_low": 0.77,
                "top_of_page_bid_high": 3.5,
                "currency": "USD",
            },
        )

    def test_a_zero_bid_is_unknown_not_free(self):
        row = _planning.metrics_row("x", _metrics(low_top_of_page_bid_micros=0, high_top_of_page_bid_micros=0), "")
        self.assertEqual((row["top_of_page_bid_low"], row["top_of_page_bid_high"]), (None, None))


if __name__ == "__main__":
    unittest.main()

