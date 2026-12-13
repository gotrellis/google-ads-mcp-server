"""Keyword research: shared helpers (pacing, retry, language lookup, row shaping) and the three tools.

Run with: ``uv run python -m unittest tests.test_keyword_planning``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest import mock

import grpc
from google.ads.googleads.errors import GoogleAdsException
from google.ads.googleads.v26.common.types.keyword_plan_common import KeywordPlanHistoricalMetrics, MonthlySearchVolume

from google_ads_mcp.tools import _planning, find_locations, keyword_ideas, keyword_volumes


def _google_error(code_name: str, message: str = "boom") -> GoogleAdsException:
    error = SimpleNamespace(code=lambda: getattr(grpc.StatusCode, code_name))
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


def _metrics(**overrides):
    """Google's own message, so an answer Google leaves unset reads as Google's default (a key given None is unset)."""
    base = {
        "avg_monthly_searches": 33100,
        "monthly_search_volumes": [
            MonthlySearchVolume(year=2026, month="OCTOBER", monthly_searches=27100),
            MonthlySearchVolume(year=2026, month="NOVEMBER", monthly_searches=33100),
        ],
        "competition": "HIGH",
        "competition_index": 100,
        "low_top_of_page_bid_micros": 768090,
        "high_top_of_page_bid_micros": 3500000,
    }
    return KeywordPlanHistoricalMetrics(**{k: v for k, v in {**base, **overrides}.items() if v is not None})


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


class _RateLimited(grpc.RpcError):
    """What the google-ads client really raises on a rate limit: a bare RpcError, not a GoogleAdsException."""

    def code(self):
        return grpc.StatusCode.RESOURCE_EXHAUSTED


class RetryTests(unittest.TestCase):
    def test_a_real_rate_limit_is_retried_then_plain(self):
        calls: list[int] = []
        sleeps: list[float] = []

        def fn():
            calls.append(1)
            raise _RateLimited()

        with self.assertRaisesRegex(RuntimeError, "limiting keyword research calls"):
            _planning.with_retry(fn, sleep=sleeps.append)
        self.assertEqual((len(calls), sleeps), (3, [1, 2]))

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
    def test_month_labels_once(self):
        self.assertEqual(_planning.month_labels(_metrics()), ["2026-10", "2026-11"])

    def test_metrics_row_converts_micros(self):
        row = _planning.metrics_row("wool rugs", _metrics(), "USD")
        self.assertEqual(
            row,
            {
                "keyword": "wool rugs",
                "avg_monthly_searches": 33100,
                "monthly_searches": [27100, 33100],
                "competition": "HIGH",
                "competition_index": 100,
                "top_of_page_bid_low": 0.77,
                "top_of_page_bid_high": 3.5,
                "currency": "USD",
            },
        )

    def test_unspecified_competition_is_none_and_missing_volume_is_none(self):
        row = _planning.metrics_row("x", _metrics(avg_monthly_searches=None, competition=None, competition_index=None), "")
        self.assertEqual((row["avg_monthly_searches"], row["competition"], row["competition_index"]), (None, None, None))
        row = _planning.metrics_row("x", _metrics(avg_monthly_searches=0, competition="UNKNOWN"), "")
        self.assertEqual((row["avg_monthly_searches"], row["competition"]), (0, None))  # a real 0 stays 0

    def test_a_zero_bid_is_unknown_not_free(self):
        row = _planning.metrics_row("x", _metrics(low_top_of_page_bid_micros=0, high_top_of_page_bid_micros=0), "")
        self.assertEqual((row["top_of_page_bid_low"], row["top_of_page_bid_high"]), (None, None))


def _payload(result):
    assert len(result) == 1, result
    return json.loads(result[0].text)


def _idea(text, brand=None):
    concepts = [SimpleNamespace(name=brand, concept_group=SimpleNamespace(name="Brand", type_=SimpleNamespace(name="OTHER_BRANDS")))] if brand else []
    return SimpleNamespace(text=text, keyword_idea_metrics=_metrics(), keyword_annotations=SimpleNamespace(concepts=concepts))


class _Client:
    """A client whose services are mocks; the language lookup always knows English."""

    def __init__(self):
        self.idea_service = mock.Mock()
        self.geo_service = mock.Mock()
        self.ads_service = mock.Mock()
        self.ads_service.search.return_value = [
            SimpleNamespace(language_constant=SimpleNamespace(id=1000, code="en", name="English"))
        ]
        self.enums = SimpleNamespace(
            KeywordPlanNetworkEnum=SimpleNamespace(GOOGLE_SEARCH="GS", GOOGLE_SEARCH_AND_PARTNERS="GSP"),
            KeywordPlanKeywordAnnotationEnum=SimpleNamespace(KEYWORD_CONCEPT="CONCEPT"),
        )

    def get_service(self, name):
        return {
            "KeywordPlanIdeaService": self.idea_service,
            "GeoTargetConstantService": self.geo_service,
            "GoogleAdsService": self.ads_service,
        }[name]


class _ToolTest(unittest.TestCase):
    def setUp(self):
        _planning._LAST_CALL.clear()
        _planning._LANGUAGES.clear()
        self.client = _Client()
        patcher = mock.patch.object(_planning, "MIN_GAP", 0.0)
        patcher.start()
        self.addCleanup(patcher.stop)


class KeywordIdeasTests(_ToolTest):
    def _call(self, **arguments):
        return _payload(keyword_ideas.call(self.client, {"customer_id": "6584437513", **arguments}))

    def test_keyword_seed_request_and_rows(self):
        self.client.idea_service.generate_keyword_ideas.return_value = [_idea("wool rugs"), _idea("ikea rug", brand="IKEA")]
        out = self._call(keywords=["wool rugs"], locations=["2840"], language="English", _account_currency="USD")
        request = self.client.idea_service.generate_keyword_ideas.call_args.kwargs["request"]
        self.assertEqual(request["keyword_seed"], {"keywords": ["wool rugs"]})
        self.assertEqual(request["geo_target_constants"], ["geoTargetConstants/2840"])
        self.assertEqual(request["language"], "languageConstants/1000")
        self.assertEqual(request["keyword_plan_network"], "GS")
        self.assertEqual(request["keyword_annotation"], ["CONCEPT"])
        self.assertFalse(request["include_adult_keywords"])
        self.assertEqual(out["ideas"][0]["top_of_page_bid_low"], 0.77)
        self.assertEqual(out["ideas"][0]["currency"], "USD")
        self.assertEqual(out["ideas"][1]["concepts"], [{"name": "IKEA", "group": "Brand", "group_type": "OTHER_BRANDS"}])
        self.assertEqual(
            out["settings"],
            {
                "account": "6584437513",
                "locations": ["2840"],
                "language": "English",
                "network": "google_search",
                "months": "last 12 months (Google's default)",
                "trend_months": ["2026-10", "2026-11"],
                "seed": {"keywords": ["wool rugs"]},
            },
        )

    def test_default_is_50_ideas(self):
        self.client.idea_service.generate_keyword_ideas.return_value = [_idea(f"k{n}") for n in range(80)]
        out = self._call(keywords=["rugs"])
        self.assertEqual(len(out["ideas"]), 50)
        self.assertEqual(self.client.idea_service.generate_keyword_ideas.call_args.kwargs["request"]["page_size"], 50)

    def test_text_limit_refused_in_words(self):
        with self.assertRaisesRegex(ValueError, "^limit must be a whole number from 1 to 1000.$"):
            self._call(keywords=["rugs"], limit="lots")
        self.client.idea_service.generate_keyword_ideas.return_value = [_idea(f"k{n}") for n in range(5)]
        self.assertEqual(len(self._call(keywords=["rugs"], limit="3")["ideas"]), 3)

    def test_limit_stops_reading(self):
        self.client.idea_service.generate_keyword_ideas.return_value = [_idea(f"k{n}") for n in range(50)]
        out = self._call(keywords=["rugs"], limit=3)
        self.assertEqual([idea["keyword"] for idea in out["ideas"]], ["k0", "k1", "k2"])

    def test_keywords_and_url_together(self):
        self.client.idea_service.generate_keyword_ideas.return_value = []
        self._call(keywords=["rugs"], url="https://abanirugs.com/wool")
        request = self.client.idea_service.generate_keyword_ideas.call_args.kwargs["request"]
        self.assertEqual(request["keyword_and_url_seed"], {"keywords": ["rugs"], "url": "https://abanirugs.com/wool"})

    def test_site_seed(self):
        self.client.idea_service.generate_keyword_ideas.return_value = []
        self._call(site="abanirugs.com")
        request = self.client.idea_service.generate_keyword_ideas.call_args.kwargs["request"]
        self.assertEqual(request["site_seed"], {"site": "abanirugs.com"})

    def test_bad_seeds_refused_before_google(self):
        for arguments, message in (
            ({}, "keywords, url or site"),
            ({"keywords": ["x"] * 21}, "1 to 20"),
            ({"keywords": ["a" * 81]}, "80 characters"),
            ({"keywords": ["one two three four five six seven eight nine ten eleven"]}, "10 words"),
            ({"site": "a.com", "keywords": ["x"]}, "site"),
            ({"keywords": ["x"], "limit": 5000}, "limit"),
        ):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(ValueError, message):
                self._call(**arguments)
        self.client.idea_service.generate_keyword_ideas.assert_not_called()

    def test_legacy_connection_currency_blank(self):
        self.client.idea_service.generate_keyword_ideas.return_value = [_idea("wool rugs")]
        out = self._call(keywords=["wool rugs"])
        self.assertEqual((out["currency"], out["ideas"][0]["currency"], out["ideas"][0]["top_of_page_bid_high"]), ("", "", 3.5))


class KeywordVolumesTests(_ToolTest):
    def test_rows_with_close_variants(self):
        result = SimpleNamespace(text="wool area rug", close_variants=["wool area rugs"], keyword_metrics=_metrics())
        self.client.idea_service.generate_keyword_historical_metrics.return_value = SimpleNamespace(results=[result])
        out = _payload(
            keyword_volumes.call(
                self.client,
                {"customer_id": "6584437513", "keywords": ["wool area rug"], "network": "google_search_and_partners", "_account_currency": "CAD"},
            )
        )
        request = self.client.idea_service.generate_keyword_historical_metrics.call_args.kwargs["request"]
        self.assertEqual((request["keywords"], request["keyword_plan_network"]), (["wool area rug"], "GSP"))
        self.assertEqual(out["keywords"][0]["close_variants"], ["wool area rugs"])
        self.assertEqual(out["keywords"][0]["currency"], "CAD")
        self.assertEqual(out["settings"]["network"], "google_search_and_partners")

    def test_too_many_keywords_refused(self):
        with self.assertRaisesRegex(ValueError, "10,000"):
            keyword_volumes.call(self.client, {"customer_id": "1", "keywords": ["k"] * 10_001})
        self.client.idea_service.generate_keyword_historical_metrics.assert_not_called()


class FindLocationsTests(_ToolTest):
    def test_request_and_rows(self):
        geo = SimpleNamespace(id=1002451, name="Toronto", canonical_name="Toronto,Ontario,Canada", target_type="City", country_code="CA")
        suggestion = SimpleNamespace(search_term="Toronto", geo_target_constant=geo, reach=5600000)
        self.client.geo_service.suggest_geo_target_constants.return_value = SimpleNamespace(geo_target_constant_suggestions=[suggestion])
        out = _payload(find_locations.call(self.client, {"names": ["Toronto"], "country_code": "ca"}))
        request = self.client.geo_service.suggest_geo_target_constants.call_args.kwargs["request"]
        self.assertEqual(request, {"locale": "en", "country_code": "CA", "location_names": {"names": ["Toronto"]}})
        self.assertEqual(
            out["locations"],
            [{"query": "Toronto", "id": "1002451", "name": "Toronto,Ontario,Canada", "type": "City", "country_code": "CA", "reach": 5600000}],
        )

    def test_names_required(self):
        with self.assertRaisesRegex(ValueError, "1 to 10"):
            find_locations.call(self.client, {"names": []})


if __name__ == "__main__":
    unittest.main()

