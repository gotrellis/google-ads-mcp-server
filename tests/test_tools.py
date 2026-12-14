"""Tests for the read/write tool modules.

Run with: ``uv run python -m unittest discover -s tests``
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from typing import ClassVar
from unittest import mock

from google_ads_mcp.tools import (
    check_fields,
    search,
)
from google_ads_mcp.tools._errors import google_ads_error_message


def _payload(result):
    """Extract and parse the JSON payload from a tool's TextContent result."""
    assert len(result) == 1, result
    return json.loads(result[0].text)


# ── search: query building + value formatting (pure, no SDK) ──────────────────


class BuildQueryTests(unittest.TestCase):
    def test_minimal_query(self):
        q = search._build_query(["campaign.id", "campaign.name"], "campaign")
        self.assertEqual(q, "SELECT campaign.id,campaign.name FROM campaign")

    def test_full_query(self):
        q = search._build_query(
            ["campaign.id", "metrics.clicks"],
            "campaign",
            conditions=["campaign.status = 'ENABLED'", "metrics.clicks > 0"],
            orderings=["metrics.clicks DESC"],
            limit=10,
        )
        self.assertEqual(
            q,
            "SELECT campaign.id,metrics.clicks,campaign.status FROM campaign"
            " WHERE campaign.status = 'ENABLED' AND metrics.clicks > 0"
            " ORDER BY metrics.clicks DESC"
            " LIMIT 10",
        )

    def test_a_field_used_in_a_filter_is_selected_too(self):
        # Google refuses a filter on a field the query does not select ("must be present in SELECT clause").
        q = search._build_query(
            ["asset.id"],
            "campaign_asset",
            conditions=["campaign.id = 24619224233", "asset.name LIKE '%campaign.name%'", "segments.date DURING LAST_7_DAYS"],
        )
        self.assertTrue(q.startswith("SELECT asset.id,campaign.id,asset.name FROM campaign_asset WHERE"), q)
        # segments.* would split the rows by date: a date filter never adds a column.
        self.assertNotIn("segments.date FROM", q)

    def test_empty_clauses_are_omitted(self):
        q = search._build_query(["campaign.id"], "campaign", conditions=[], orderings=[], limit=None)
        self.assertNotIn("WHERE", q)
        self.assertNotIn("ORDER BY", q)
        self.assertNotIn("LIMIT", q)

    def test_no_omit_unselected_resource_names(self):
        # This parameter must NOT be present — it drops id / resource-name fields
        # (campaign.id, campaign.campaign_budget) from the response field_mask.
        q = search._build_query(["campaign.id"], "campaign")
        self.assertNotIn("omit_unselected_resource_names", q)


class FormatRowTests(unittest.TestCase):
    def test_extracts_requested_nested_fields(self):
        # _format_row reads exactly the requested dotted paths off the row — including
        # the nested id / resource-name fields (customer.id, campaign.id,
        # campaign.campaign_budget) that the API's field_mask omits.
        row = SimpleNamespace(
            customer=SimpleNamespace(id=123),
            campaign=SimpleNamespace(
                id=55, name="Summer", campaign_budget="customers/123/campaignBudgets/9"
            ),
        )
        out = search._format_row(
            row, ["customer.id", "campaign.id", "campaign.name", "campaign.campaign_budget"]
        )
        self.assertEqual(
            out,
            {
                "customer.id": 123,
                "campaign.id": 55,
                "campaign.name": "Summer",
                "campaign.campaign_budget": "customers/123/campaignBudgets/9",
            },
        )


class FormatValueTests(unittest.TestCase):
    def test_scalar_passthrough(self):
        self.assertEqual(search._format_value(5), 5)
        self.assertEqual(search._format_value("x"), "x")

    def test_string_not_treated_as_iterable(self):
        self.assertEqual(search._format_value("abc"), "abc")

    def test_list_of_scalars(self):
        self.assertEqual(search._format_value([1, 2, 3]), [1, 2, 3])


# ── set_campaign_status ───────────────────────────────────────────────────────


class ErrorMessageTests(unittest.TestCase):
    def test_collapses_failure_errors_with_request_id(self):
        exc = SimpleNamespace(
            failure=SimpleNamespace(
                errors=[SimpleNamespace(message="Too low."), SimpleNamespace(message="Bad resource.")]
            ),
            request_id="req-1",
        )
        msg = google_ads_error_message(exc)
        self.assertIn("Too low.", msg)
        self.assertIn("Bad resource.", msg)
        self.assertIn("req-1", msg)

    def test_falls_back_to_str_when_no_messages(self):
        exc = SimpleNamespace(failure=SimpleNamespace(errors=[]), request_id=None)
        self.assertIn("Google Ads API error", google_ads_error_message(exc))


def _field(name, category="ATTRIBUTE", selectable=True, selectable_with=(), enum_values=()):
    return SimpleNamespace(
        name=name,
        category=SimpleNamespace(name=category),
        selectable=selectable,
        filterable=True,
        sortable=category != "SEGMENT",
        data_type=SimpleNamespace(name="STRING"),
        enum_values=list(enum_values),
        selectable_with=list(selectable_with),
    )


class CheckFieldsTests(unittest.TestCase):
    FIELDS: ClassVar = [
        _field("campaign", "RESOURCE", selectable_with=["metrics.clicks", "segments.date", "customer"]),
        _field("metrics.clicks", "METRIC"),
        _field("campaign.name"),
        _field("customer.currency_code"),
        _field("segments.keyword.info.text", "SEGMENT"),
    ]

    def _call(self, arguments, found=None):
        service = mock.Mock()
        service.search_google_ads_fields.return_value = self.FIELDS if found is None else found
        client = mock.Mock()
        client.get_service.return_value = service
        return check_fields.call(client, arguments), service

    def test_marks_each_field_compatible_or_not(self):
        result, service = self._call(
            {
                "resource": "campaign",
                "fields": [
                    "campaign.name",
                    "metrics.clicks",
                    "customer.currency_code",
                    "segments.keyword.info.text",
                    "metrics.clikcs",
                ],
            }
        )
        payload = _payload(result)
        compatible = {entry["name"]: entry["compatible"] for entry in payload["fields"]}
        self.assertEqual(
            compatible,
            {
                "campaign.name": True,
                "metrics.clicks": True,
                "customer.currency_code": True,
                "segments.keyword.info.text": False,
            },
        )
        self.assertEqual(payload["unknown"], ["metrics.clikcs"])
        service.search_google_ads_fields.assert_called_once()
        query = service.search_google_ads_fields.call_args.kwargs["query"]
        self.assertIn("selectable_with", query)
        self.assertIn("WHERE name IN ('campaign', 'campaign.name'", query)

    def test_without_fields_lists_what_goes_with_the_resource(self):
        result, _ = self._call({"resource": "campaign"})
        self.assertEqual(_payload(result)["selectable_with"], ["customer", "metrics.clicks", "segments.date"])

    def test_unknown_resource_is_refused_by_name(self):
        with self.assertRaisesRegex(ValueError, "Unknown resource 'campain'"):
            self._call({"resource": "campain", "fields": ["metrics.clicks"]}, found=[_field("metrics.clicks")])

    def test_check_fields_drops_empty_names(self):
        result, service = self._call({"resource": "campaign", "fields": ["campaign.name", " ", "", None]})
        self.assertEqual([entry["name"] for entry in _payload(result)["fields"]], ["campaign.name"])
        query = service.search_google_ads_fields.call_args.kwargs["query"]
        self.assertIn("WHERE name IN ('campaign', 'campaign.name')", query)

    def test_a_field_name_cannot_inject_query_text(self):
        with self.assertRaisesRegex(ValueError, "not a Google Ads field name"):
            self._call({"resource": "campaign", "fields": ["x') OR name LIKE ('%"]})
