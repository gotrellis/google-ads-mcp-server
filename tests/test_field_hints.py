"""A refused search names the real fields and resources closest to what was asked.

Seen live (2026-12-14 user-seat test): 47 calls failed on guessed names ('campaign.start_date',
'campaign.eu_political_ads_declaration', 'merchant_center_link.status', ...), and Q then guessed again. The refusal
now carries Google's own names for it to retry with.
"""

from __future__ import annotations

import re
import unittest
from types import SimpleNamespace
from unittest import mock

from google.ads.googleads.errors import GoogleAdsException
from google.ads.googleads.v26.errors.types.errors import ErrorCode, GoogleAdsError, GoogleAdsFailure
from google.ads.googleads.v26.errors.types.query_error import QueryErrorEnum

from google_ads_mcp.tools import check_fields, search

RESOURCES = ["campaign", "ad_group", "asset", "product_link", "campaign_budget", "customer"]
FIELDS = {
    "campaign": [
        ("campaign.start_date_time", True),
        ("campaign.end_date_time", True),
        ("campaign.contains_eu_political_advertising", True),
        ("campaign.bidding_strategy", True),
        ("campaign.bidding_strategy_type", True),
        ("campaign.asset_automation_settings", True),
        ("campaign.asset_automation_settings.asset_automation_type", False),
        ("campaign.name", True),
        ("campaign.id", True),
        ("campaign.campaign_budget", True),
    ],
    "asset": [("asset.name", True), ("asset.id", True), ("asset.orientation", True)],
}


def _info(name, selectable=True):
    return SimpleNamespace(name=name, selectable=selectable)


class FieldService:
    def __init__(self, fail=False):
        self.fail, self.queries = fail, []

    def search_google_ads_fields(self, query):
        self.queries.append(query)
        if self.fail:
            raise RuntimeError("metadata down")
        if "category = 'RESOURCE'" in query:
            return [_info(name) for name in RESOURCES]
        prefix = re.search(r"LIKE '([a-z_]+)\.%'", query)
        return [_info(n, s) for n, s in FIELDS.get(prefix.group(1), [])] if prefix else []


def _refusal(code, message):
    error = GoogleAdsError(message=message, error_code=ErrorCode(query_error=getattr(QueryErrorEnum.QueryError, code)))
    return GoogleAdsException(None, None, GoogleAdsFailure(errors=[error]), "r1")


def _search(exc, fields_service=None, fields=("campaign.name",)):
    ads = mock.Mock()
    ads.search_stream.side_effect = exc
    service = fields_service or FieldService()
    client = mock.Mock()
    client.get_service.side_effect = lambda name: service if name == "GoogleAdsFieldService" else ads
    with self_raises() as caught:
        search.call(client, {"customer_id": "1", "resource": "campaign", "fields": list(fields)})
    return str(caught.exception), service


def self_raises():
    return unittest.TestCase().assertRaises(RuntimeError)


class FieldHintTests(unittest.TestCase):
    def test_an_unknown_field_names_the_closest_real_ones(self):
        message, _ = _search(_refusal(
            "UNRECOGNIZED_FIELD",
            "Unrecognized fields in the query: 'campaign.start_date', 'campaign.eu_political_ads_declaration'.",
        ))
        self.assertIn("Unrecognized fields", message)  # Google's own words stay
        self.assertIn("campaign.start_date_time", message)  # by spelling
        self.assertIn("campaign.contains_eu_political_advertising", message)  # by shared words

    def test_shared_words_rank_above_a_shared_resource_prefix(self):
        """Seen live: 'campaign.budget' offered campaign.id first, campaign.campaign_budget second."""
        message, _ = _search(_refusal("UNRECOGNIZED_FIELD", "Unrecognized field in the query: 'campaign.budget'."))
        self.assertIn("closest real ones: campaign.campaign_budget", message)

    def test_a_name_with_no_real_neighbour_gets_no_suggestion(self):
        """Seen live: 'asset.ai_generated' offered asset.name, asset.orientation, asset.id."""
        message, _ = _search(_refusal("UNRECOGNIZED_FIELD", "Unrecognized field in the query: 'asset.ai_generated'."))
        self.assertNotIn("closest", message)

    def test_a_field_of_a_resource_that_does_not_exist_names_close_resources(self):
        message, _ = _search(_refusal(
            "UNRECOGNIZED_FIELD", "Unrecognized field in the query: 'merchant_center_link.status'."))
        self.assertIn("product_link", message)

    def test_a_field_that_cannot_be_selected_names_its_selectable_parent(self):
        message, _ = _search(_refusal(
            "PROHIBITED_FIELD_IN_SELECT_CLAUSE",
            "The following field may not be used in SELECT clause: "
            "'campaign.asset_automation_settings.asset_automation_type'.",
        ))
        self.assertIn("select campaign.asset_automation_settings", message)

    def test_a_syntax_refusal_says_what_conditions_allow(self):
        message, service = _search(_refusal("UNEXPECTED_INPUT", "Error in query: unexpected input OR."))
        self.assertIn("LIKE", message)
        self.assertIn("no OR", message)
        self.assertEqual(service.queries, [])  # no metadata read for a syntax error

    def test_a_failed_metadata_read_leaves_googles_message(self):
        message, _ = _search(
            _refusal("UNRECOGNIZED_FIELD", "Unrecognized field in the query: 'campaign.start_date'."),
            FieldService(fail=True),
        )
        self.assertIn("Unrecognized field in the query: 'campaign.start_date'.", message)

    def test_check_fields_names_close_resources_for_an_unknown_one(self):
        service = FieldService()
        client = mock.Mock()
        client.get_service.return_value = service
        with self.assertRaisesRegex(ValueError, "product_link"):
            check_fields.call(client, {"resource": "merchant_center_link", "fields": ["merchant_center_link.status"]})


if __name__ == "__main__":
    unittest.main()
