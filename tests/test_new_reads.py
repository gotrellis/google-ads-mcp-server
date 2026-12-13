"""Keyword forecasts, invoices and audience insights (fake services).

Run with: ``uv run python -m unittest tests.test_new_reads``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from google_ads_mcp.tools import (
    _planning,
    audience_insights,
    keyword_forecast,
    list_invoices,
)


def _client(**services):
    client = mock.Mock()
    client.get_service.side_effect = lambda name: services[name]
    return client


def _out(result):
    return json.loads(result[0].text)


class NewReadsTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(_planning, "MIN_GAP", 0.0)
        p.start()
        self.addCleanup(p.stop)
        _planning._LAST_CALL.clear()

    def test_forecast_in_account_currency(self):
        svc = mock.Mock()
        svc.generate_keyword_forecast_metrics.return_value = NS(
            campaign_forecast_metrics=NS(
                clicks=120.46,
                cost_micros=96_500_000,
                conversions=3.2,
                average_cpc_micros=800_000,
                average_cpa_micros=30_150_000,
            )
        )
        geo = mock.Mock()  # the place names the answer shows
        geo.search.return_value = [NS(geo_target_constant=NS(id=2840, canonical_name="United States"))]
        out = _out(
            keyword_forecast.call(
                _client(KeywordPlanIdeaService=svc, GoogleAdsService=geo),
                {
                    "customer_id": "1",
                    "keywords": ["wool rug"],
                    "max_cpc": 1.5,
                    "budget": 40,
                    "match_type": "exact",
                    "locations": ["2840"],
                    "_account_currency": "CAD",
                },
            )
        )
        req = svc.generate_keyword_forecast_metrics.call_args.kwargs["request"]
        self.assertEqual(req["currency_code"], "CAD")
        self.assertEqual(
            req["campaign"]["bidding_strategy"]["manual_cpc_bidding_strategy"],
            {"max_cpc_bid_micros": 1_500_000, "daily_budget_micros": 40_000_000},
        )
        self.assertEqual(
            req["campaign"]["ad_groups"][0]["keywords"],
            [{"text": "wool rug", "match_type": "EXACT"}],
        )
        self.assertEqual(
            (out["cost"], out["clicks"], out["currency"], out["average_cpc"]),
            (96.5, 120.5, "CAD", 0.8),
        )
        self.assertEqual(out["settings"]["locations"], ["United States"])
        geo.search.side_effect = RuntimeError("read failed")  # a failed name read keeps the id
        self.assertEqual(_out(keyword_forecast.call(
            _client(KeywordPlanIdeaService=svc, GoogleAdsService=geo),
            {"customer_id": "1", "keywords": ["wool rug"], "max_cpc": 1.5, "locations": ["2840"],
             "_account_currency": "CAD"}))["settings"]["locations"], ["2840"])

    def test_forecast_without_the_account_maps_currency_reads_it(self):
        svc = mock.Mock()
        svc.generate_keyword_forecast_metrics.return_value = NS(campaign_forecast_metrics=NS(
            clicks=1, cost_micros=1_000_000, conversions=0, average_cpc_micros=1_000_000, average_cpa_micros=0))
        ads = mock.Mock()
        ads.search.return_value = [NS(customer=NS(currency_code="EUR"))]
        out = _out(keyword_forecast.call(_client(KeywordPlanIdeaService=svc, GoogleAdsService=ads),
                                         {"customer_id": "1", "keywords": ["wool rug"], "max_cpc": 1.5}))
        self.assertEqual(out["currency"], "EUR")
        self.assertEqual(svc.generate_keyword_forecast_metrics.call_args.kwargs["request"]["currency_code"], "EUR")
        ads.search.side_effect = RuntimeError("read failed")  # Google won't say: the forecast still answers
        out = _out(keyword_forecast.call(_client(KeywordPlanIdeaService=svc, GoogleAdsService=ads),
                                         {"customer_id": "1", "keywords": ["wool rug"], "max_cpc": 1.5}))
        self.assertEqual((out["currency"], out["cost"]), ("", 1.0))
        with self.assertRaisesRegex(ValueError, "max_cpc"):
            keyword_forecast.call(
                _client(), {"customer_id": "1", "keywords": ["a"], "max_cpc": 0}
            )

    def test_invoices_month(self):
        inv = NS(
            id="123",
            issue_date="2026-11-02",
            due_date="2026-12-02",
            service_date_range=NS(start_date="2026-10-01", end_date="2026-10-31"),
            currency_code="CAD",
            subtotal_amount_micros=100_000_000,
            tax_amount_micros=13_000_000,
            total_amount_micros=113_000_000,
            pdf_url="u",
        )
        isvc = mock.Mock()
        isvc.list_invoices.return_value = NS(invoices=[inv])
        ads = mock.Mock()
        ads.search.return_value = [NS(billing_setup=NS(id=77))]
        out = _out(
            list_invoices.call(
                _client(InvoiceService=isvc, GoogleAdsService=ads),
                {"customer_id": "1", "year": 2026, "month": 11},
            )
        )
        req = isvc.list_invoices.call_args.kwargs["request"]
        self.assertEqual(
            (req["billing_setup"], req["issue_year"], req["issue_month"]),
            ("customers/1/billingSetups/77", "2026", "NOVEMBER"),
        )
        self.assertEqual(
            (out["invoices"][0]["total"], out["invoices"][0]["currency"]),
            (113.0, "CAD"),
        )
        ads.search.return_value = [
            NS(billing_setup=NS(id=77)),
            NS(billing_setup=NS(id=78)),
        ]
        self.assertIn(
            "2 approved",
            _out(
                list_invoices.call(
                    _client(InvoiceService=isvc, GoogleAdsService=ads),
                    {"customer_id": "1", "year": 2026, "month": 11},
                )
            )["billing_setup_note"],
        )
        ads.search.return_value = []
        self.assertIn(
            "no approved billing setup",
            _out(
                list_invoices.call(
                    _client(InvoiceService=isvc, GoogleAdsService=ads),
                    {"customer_id": "1", "year": 2026, "month": 11},
                )
            )["note"],
        )

    def test_invoices_any_google_error_is_answered_in_words(self):
        import grpc

        class Down(grpc.RpcError):
            def code(self):
                return grpc.StatusCode.UNAVAILABLE

            def details(self):
                return "The service is currently unavailable."

        isvc = mock.Mock()
        isvc.list_invoices.side_effect = Down()
        ads = mock.Mock()
        ads.search.return_value = [NS(billing_setup=NS(id=77))]
        with self.assertRaisesRegex(RuntimeError, "^Google couldn't list the invoices \\(unavailable\\): The service is "
                                                  "currently unavailable. Try again in a minute."):
            list_invoices.call(_client(InvoiceService=isvc, GoogleAdsService=ads), {"customer_id": "1", "year": 2026, "month": 11})

    def test_audience_insights_need_a_location(self):
        for location in (None, ""):
            with self.subTest(location=location), self.assertRaisesRegex(ValueError, "^Audience insights need a location"):
                audience_insights.call(_client(), {"customer_id": "1", "location": location})

    def test_audience_insights_shape(self):
        def attr(name, share, idx):
            return NS(attribute_metadata=NS(display_name=name, attribute=NS()), metrics=NS(audience_share=share, index=idx))

        age = NS(
            attribute_metadata=NS(
                display_name="",
                attribute=NS(age_range=NS(type_=NS(name="AGE_RANGE_25_34"))),
            ),
            metrics=NS(audience_share=0.2, index=130.4),
        )
        svc = mock.Mock()
        svc.generate_audience_composition_insights.return_value = NS(
            sections=[
                NS(dimension=NS(name="AGE_RANGE"), top_attributes=[age]),
                NS(
                    dimension=NS(name="AFFINITY_USER_INTEREST"),
                    top_attributes=[attr(f"Hobby {i}", 0.05, 120) for i in range(12)],
                ),
            ]
        )
        geo = mock.Mock()
        geo.search.return_value = [
            NS(geo_target_constant=NS(id=2840, canonical_name="United States"))
        ]
        out = _out(
            audience_insights.call(
                _client(AudienceInsightsService=svc, GoogleAdsService=geo),
                {
                    "customer_id": "1",
                    "location": "2840",
                    "dimensions": ["age", "interests"],
                },
            )
        )
        req = svc.generate_audience_composition_insights.call_args.kwargs["request"]
        self.assertEqual(
            req["audience"],
            {"country_locations": [{"geo_target_constant": "geoTargetConstants/2840"}]},
        )
        self.assertEqual(req["dimensions"], ["AGE_RANGE", "AFFINITY_USER_INTEREST"])
        self.assertEqual(
            out["sections"][0]["groups"][0],
            {"name": "25-34", "share_of_audience_pct": 20.0, "index": 130},
        )
        self.assertEqual(
            (out["sections"][0]["dimension"], out["settings"]["country"]),
            ("age", "United States"),
        )
        self.assertEqual(
            [
                audience_insights._word(n)
                for n in ("AGE_RANGE_65_UP", "INCOME_RANGE_90_UP")
            ],
            ["65+", "Top 10% of household incomes"],
        )
        self.assertEqual(len(out["sections"][1]["groups"]), 10)
        self.assertIn("Top 10 of 12", out["sections"][1]["note"])


if __name__ == "__main__":
    unittest.main()
