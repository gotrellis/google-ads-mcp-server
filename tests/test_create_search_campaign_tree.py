"""Tests for create_search_campaign_tree.

Run with: ``uv run python -m unittest discover -s tests``
"""

from __future__ import annotations

import copy
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from google.ads.googleads.client import GoogleAdsClient
from google.auth.credentials import AnonymousCredentials

from google_ads_mcp.tools import create_search_campaign_tree as tree_tool
from google_ads_mcp.tools.create_search_campaign_tree import (
    build_operations,
    validate_tree,
)


def _ad(**overrides):
    ad = {
        "headlines": ["Fast running shoes", "Free returns", "Shop the range"],
        "descriptions": [
            "Light, quick and comfortable.",
            "Order today, delivered tomorrow.",
        ],
        "final_url": "https://example.com/shoes",
    }
    ad.update(overrides)
    return ad


def _tree(**overrides):
    tree = {
        "customer_id": "1234567890",
        "campaign": {
            "name": "Shoes - Search",
            "daily_budget_micros": 50_000_000,
            "bidding_strategy": "MAXIMIZE_CONVERSIONS",
            "network": "SEARCH",
            "locations": ["2840"],
            "languages": ["1000"],
            "contains_eu_political_advertising": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
            "negative_keywords": [{"text": "free", "match_type": "PHRASE"}],
        },
        "ad_groups": [
            {
                "name": "Running shoes",
                "cpc_bid_micros": 1_500_000,
                "ads": [_ad()],
                "keywords": [{"text": "running shoes", "match_type": "EXACT"}],
            }
        ],
    }
    tree.update(overrides)
    return tree


def _paths(arguments):
    return [entry["path"] for entry in validate_tree(arguments)]


class ValidateTreeTests(unittest.TestCase):
    def test_valid_new_campaign_tree(self):
        self.assertEqual(validate_tree(_tree()), [])

    def test_tool_is_named_and_defaults_to_validate_only(self):
        self.assertEqual(tree_tool.TOOL.name, "create_search_campaign_tree")
        self.assertIs(
            tree_tool.TOOL.input_schema["properties"]["validate_only"]["default"], True
        )

    def test_no_root(self):
        tree = _tree()
        del tree["campaign"]
        self.assertIn("root", _paths(tree))

    def test_two_roots(self):
        self.assertIn("root", _paths(_tree(existing_campaign_id="55")))

    def test_new_campaign_requires_eu_declaration(self):
        tree = _tree()
        del tree["campaign"]["contains_eu_political_advertising"]
        self.assertIn("campaign.contains_eu_political_advertising", _paths(tree))

    def test_headline_too_long(self):
        tree = _tree()
        tree["ad_groups"][0]["ads"][0]["headlines"][2] = "x" * 31
        self.assertIn("ad_groups[0].ads[0].headlines[2]", _paths(tree))

    def test_too_few_headlines(self):
        tree = _tree()
        tree["ad_groups"][0]["ads"][0]["headlines"] = ["One", "Two"]
        self.assertIn("ad_groups[0].ads[0].headlines", _paths(tree))

    def test_too_many_headlines(self):
        tree = _tree()
        tree["ad_groups"][0]["ads"][0]["headlines"] = [
            f"Headline {i}" for i in range(16)
        ]
        self.assertIn("ad_groups[0].ads[0].headlines", _paths(tree))

    def test_too_few_descriptions(self):
        tree = _tree()
        tree["ad_groups"][0]["ads"][0]["descriptions"] = ["Only one."]
        self.assertIn("ad_groups[0].ads[0].descriptions", _paths(tree))

    def test_description_too_long(self):
        tree = _tree()
        tree["ad_groups"][0]["ads"][0]["descriptions"][1] = "x" * 91
        self.assertIn("ad_groups[0].ads[0].descriptions[1]", _paths(tree))

    def test_path_too_long(self):
        tree = _tree()
        tree["ad_groups"][0]["ads"][0]["path1"] = "x" * 16
        self.assertIn("ad_groups[0].ads[0].path1", _paths(tree))

    def test_missing_final_url(self):
        tree = _tree()
        del tree["ad_groups"][0]["ads"][0]["final_url"]
        self.assertIn("ad_groups[0].ads[0].final_url", _paths(tree))

    def test_keyword_too_long(self):
        tree = _tree()
        tree["ad_groups"][0]["keywords"][0]["text"] = "x" * 81
        self.assertIn("ad_groups[0].keywords[0].text", _paths(tree))

    def test_keyword_too_many_words(self):
        tree = _tree()
        tree["ad_groups"][0]["keywords"][0]["text"] = " ".join(["word"] * 11)
        self.assertIn("ad_groups[0].keywords[0].text", _paths(tree))

    def test_bad_match_type(self):
        tree = _tree()
        tree["ad_groups"][0]["keywords"][0]["match_type"] = "FUZZY"
        self.assertIn("ad_groups[0].keywords[0].match_type", _paths(tree))

    def test_cpc_over_ceiling(self):
        tree = _tree()
        tree["ad_groups"][0]["cpc_bid_micros"] = 2_000
        with mock.patch.dict("os.environ", {"GOOGLE_ADS_MAX_CPC_BID_MICROS": "1000"}):
            self.assertIn("ad_groups[0].cpc_bid_micros", _paths(tree))

    def test_budget_over_ceiling(self):
        with mock.patch.dict("os.environ", {"GOOGLE_ADS_MAX_BUDGET_MICROS": "1000"}):
            self.assertIn("campaign.daily_budget_micros", _paths(_tree()))

    def test_duplicate_ad_group_names(self):
        tree = _tree()
        tree["ad_groups"].append(copy.deepcopy(tree["ad_groups"][0]))
        paths = _paths(tree)
        self.assertIn("ad_groups[0].name", paths)
        self.assertIn("ad_groups[1].name", paths)

    def test_campaign_negatives_need_a_new_campaign(self):
        tree = _tree()
        tree.pop("campaign")
        tree["existing_campaign_id"] = "55"
        tree["negative_keywords"] = [{"text": "free", "match_type": "EXACT"}]
        self.assertIn("negative_keywords", _paths(tree))

    def test_existing_ad_group_root_takes_ads_and_keywords_not_ad_groups(self):
        tree = {
            "customer_id": "1234567890",
            "existing_ad_group_id": "8",
            "ads": [_ad()],
            "ad_groups": [],
        }
        self.assertIn("ad_groups", _paths(tree))
        valid = {
            "customer_id": "1234567890",
            "existing_ad_group_id": "8",
            "ads": [_ad()],
            "keywords": [{"text": "trail shoes", "match_type": "PHRASE"}],
        }
        self.assertEqual(validate_tree(valid), [])

    def test_existing_campaign_root_needs_ad_groups(self):
        tree = {"customer_id": "1234567890", "existing_campaign_id": "55"}
        self.assertIn("ad_groups", _paths(tree))

    def test_bad_network(self):
        tree = _tree()
        tree["campaign"]["network"] = "DISPLAY"
        self.assertIn("campaign.network", _paths(tree))

    def test_target_cpa_only_with_maximize_conversions(self):
        tree = _tree()
        tree["campaign"]["bidding_strategy"] = "MANUAL_CPC"
        tree["campaign"]["target_cpa_micros"] = 10_000_000
        self.assertIn("campaign.target_cpa_micros", _paths(tree))


def _client():
    # A real client: operation building is offline, and real proto types catch wrong field names.
    return GoogleAdsClient(
        credentials=AnonymousCredentials(), developer_token="test", use_proto_plus=True
    )


def _kinds(operations):
    return [type(op).pb(op).WhichOneof("operation") for op in operations]


class BuildOperationsTests(unittest.TestCase):
    def test_order_and_paths_for_a_new_campaign(self):
        operations, paths = build_operations(_client(), "1234567890", _tree())
        self.assertEqual(
            _kinds(operations),
            [
                "campaign_budget_operation",
                "campaign_operation",
                "campaign_criterion_operation",
                "campaign_criterion_operation",
                "campaign_criterion_operation",
                "ad_group_operation",
                "ad_group_ad_operation",
                "ad_group_criterion_operation",
            ],
        )
        self.assertEqual(
            paths,
            [
                "campaign.budget",
                "campaign",
                "campaign.locations[0]",
                "campaign.languages[0]",
                "campaign.negative_keywords[0]",
                "ad_groups[0]",
                "ad_groups[0].ads[0]",
                "ad_groups[0].keywords[0]",
            ],
        )

    def test_temporary_names_link_children_to_parents(self):
        operations, _ = build_operations(_client(), "1234567890", _tree())
        budget = operations[0].campaign_budget_operation.create
        campaign = operations[1].campaign_operation.create
        location = operations[2].campaign_criterion_operation.create
        ad_group = operations[5].ad_group_operation.create
        ad = operations[6].ad_group_ad_operation.create
        keyword = operations[7].ad_group_criterion_operation.create
        self.assertEqual(
            budget.resource_name, "customers/1234567890/campaignBudgets/-1"
        )
        self.assertEqual(campaign.resource_name, "customers/1234567890/campaigns/-2")
        self.assertEqual(campaign.campaign_budget, budget.resource_name)
        self.assertEqual(location.campaign, campaign.resource_name)
        self.assertEqual(ad_group.resource_name, "customers/1234567890/adGroups/-3")
        self.assertEqual(ad_group.campaign, campaign.resource_name)
        self.assertEqual(ad.ad_group, ad_group.resource_name)
        self.assertEqual(keyword.ad_group, ad_group.resource_name)

    def test_campaign_defaults_paused_search_unshared_budget(self):
        operations, _ = build_operations(_client(), "1234567890", _tree())
        budget = operations[0].campaign_budget_operation.create
        campaign = operations[1].campaign_operation.create
        self.assertFalse(budget.explicitly_shared)
        self.assertEqual(budget.amount_micros, 50_000_000)
        self.assertEqual(campaign.status.name, "PAUSED")
        self.assertEqual(campaign.advertising_channel_type.name, "SEARCH")
        self.assertTrue(campaign.network_settings.target_google_search)
        self.assertFalse(campaign.network_settings.target_search_network)
        self.assertFalse(campaign.network_settings.target_content_network)
        self.assertEqual(
            campaign.contains_eu_political_advertising.name,
            "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
        )
        self.assertTrue(type(campaign).pb(campaign).HasField("maximize_conversions"))

    def test_budget_name_is_unique_per_launch(self):
        first = build_operations(_client(), "1234567890", _tree())[0][
            0
        ].campaign_budget_operation.create.name
        second = build_operations(_client(), "1234567890", _tree())[0][
            0
        ].campaign_budget_operation.create.name
        self.assertTrue(first.startswith("Shoes - Search budget"))
        self.assertNotEqual(first, second)

    def test_enabled_only_when_asked_and_partners_network(self):
        tree = _tree()
        tree["campaign"].update(status="ENABLED", network="SEARCH_AND_PARTNERS")
        campaign = build_operations(_client(), "1234567890", tree)[0][
            1
        ].campaign_operation.create
        self.assertEqual(campaign.status.name, "ENABLED")
        self.assertTrue(campaign.network_settings.target_search_network)

    def test_children_enabled_and_content(self):
        operations, _ = build_operations(_client(), "1234567890", _tree())
        ad_group = operations[5].ad_group_operation.create
        ad = operations[6].ad_group_ad_operation.create
        keyword = operations[7].ad_group_criterion_operation.create
        negative = operations[4].campaign_criterion_operation.create
        self.assertEqual(ad_group.status.name, "ENABLED")
        self.assertEqual(ad_group.type_.name, "SEARCH_STANDARD")
        self.assertEqual(ad_group.cpc_bid_micros, 1_500_000)
        self.assertEqual(ad.status.name, "ENABLED")
        self.assertEqual(
            ad.ad.responsive_search_ad.headlines[0].text, "Fast running shoes"
        )
        self.assertEqual(list(ad.ad.final_urls), ["https://example.com/shoes"])
        self.assertEqual(keyword.keyword.text, "running shoes")
        self.assertEqual(keyword.keyword.match_type.name, "EXACT")
        self.assertEqual(keyword.status.name, "ENABLED")
        self.assertTrue(negative.negative)
        self.assertEqual(negative.keyword.match_type.name, "PHRASE")

    def test_dates_use_date_time_fields(self):
        tree = _tree()
        tree["campaign"].update(start_date="2027-01-05", end_date="2027-02-01")
        campaign = build_operations(_client(), "1234567890", tree)[0][
            1
        ].campaign_operation.create
        self.assertTrue(campaign.start_date_time.startswith("2027-01-05"))
        self.assertTrue(campaign.end_date_time.startswith("2027-02-01"))

    def test_existing_campaign_root(self):
        tree = {
            "customer_id": "1234567890",
            "existing_campaign_id": "55",
            "ad_groups": _tree()["ad_groups"],
        }
        operations, paths = build_operations(_client(), "1234567890", tree)
        self.assertEqual(_kinds(operations)[0], "ad_group_operation")
        self.assertEqual(
            operations[0].ad_group_operation.create.campaign,
            "customers/1234567890/campaigns/55",
        )
        self.assertEqual(
            paths, ["ad_groups[0]", "ad_groups[0].ads[0]", "ad_groups[0].keywords[0]"]
        )

    def test_existing_ad_group_root(self):
        tree = {
            "customer_id": "1234567890",
            "existing_ad_group_id": "8",
            "ads": [_ad()],
            "keywords": [{"text": "trail shoes", "match_type": "PHRASE"}],
            "negative_keywords": [{"text": "cheap", "match_type": "EXACT"}],
        }
        operations, paths = build_operations(_client(), "1234567890", tree)
        self.assertEqual(
            _kinds(operations),
            [
                "ad_group_ad_operation",
                "ad_group_criterion_operation",
                "ad_group_criterion_operation",
            ],
        )
        self.assertEqual(
            operations[0].ad_group_ad_operation.create.ad_group,
            "customers/1234567890/adGroups/8",
        )
        self.assertTrue(operations[2].ad_group_criterion_operation.create.negative)
        self.assertEqual(paths, ["ads[0]", "keywords[0]", "negative_keywords[0]"])

    def test_temporary_ids_are_unique(self):
        tree = _tree()
        second = copy.deepcopy(tree["ad_groups"][0])
        second["name"] = "Trail shoes"
        tree["ad_groups"].append(second)
        operations, _ = build_operations(_client(), "1234567890", tree)
        names = [
            getattr(op, kind).create.resource_name
            for op, kind in zip(operations, _kinds(operations), strict=True)
            if getattr(op, kind).create.resource_name
        ]
        self.assertEqual(len(names), len(set(names)))


def _call_client(*, responses=None, error=None):
    client = mock.MagicMock()
    service = mock.MagicMock()
    service.campaign_budget_path.side_effect = lambda c, i: (
        f"customers/{c}/campaignBudgets/{i}"
    )
    service.campaign_path.side_effect = lambda c, i: f"customers/{c}/campaigns/{i}"
    service.ad_group_path.side_effect = lambda c, i: f"customers/{c}/adGroups/{i}"
    client.get_service.return_value = service
    request = mock.MagicMock(name="MutateGoogleAdsRequest")
    client.get_type.side_effect = lambda name: (
        request if name == "MutateGoogleAdsRequest" else mock.MagicMock(name=name)
    )
    if error is not None:
        service.mutate.side_effect = error
    else:
        service.mutate.return_value = SimpleNamespace(
            mutate_operation_responses=responses or []
        )
    return client, service, request


def _response(kind, resource_name):
    response = mock.MagicMock()
    type(response).pb = mock.MagicMock(
        return_value=SimpleNamespace(WhichOneof=lambda _f: kind)
    )
    getattr(response, kind).resource_name = resource_name
    return response


def _google_error(index, message="Too short.", field="mutate_operations"):
    from google.ads.googleads.errors import GoogleAdsException

    element = SimpleNamespace(field_name=field, index=index)
    error = SimpleNamespace(
        message=message,
        location=SimpleNamespace(field_path_elements=[element]),
        error_code=None,
    )
    exc = GoogleAdsException.__new__(GoogleAdsException)
    exc.failure = SimpleNamespace(errors=[error])
    exc.request_id = "req-1"
    exc.error = None
    exc.call = None
    return exc


def _result(content):
    return json.loads(content[0].text)


class CallTests(unittest.TestCase):
    def test_validate_only_by_default_and_single_atomic_request(self):
        client, service, request = _call_client()
        result = _result(tree_tool.call(client, _tree()))
        self.assertTrue(request.validate_only)
        self.assertFalse(request.partial_failure)
        self.assertEqual(request.customer_id, "1234567890")
        service.mutate.assert_called_once()
        self.assertIsNone(service.mutate.call_args.kwargs["retry"])
        self.assertEqual(result["status"], "valid")
        self.assertTrue(result["validate_only"])
        self.assertEqual(
            result["entities"][1], {"path": "campaign", "kind": "campaign"}
        )
        self.assertEqual(
            result["entities"][-1],
            {"path": "ad_groups[0].keywords[0]", "kind": "keyword"},
        )

    def test_local_problems_never_call_google(self):
        client, service, _ = _call_client()
        tree = _tree()
        del tree["campaign"]["contains_eu_political_advertising"]
        result = _result(tree_tool.call(client, tree))
        self.assertEqual(result["status"], "invalid")
        self.assertEqual(
            result["invalid"][0]["path"], "campaign.contains_eu_political_advertising"
        )
        service.mutate.assert_not_called()

    def test_google_refusal_maps_operation_index_to_path(self):
        client, _service, _ = _call_client(
            error=_google_error(6, "Headline is too long.")
        )
        result = _result(tree_tool.call(client, _tree()))
        self.assertEqual(result["status"], "invalid")
        self.assertEqual(
            result["invalid"],
            [{"path": "ad_groups[0].ads[0]", "reason": "Headline is too long."}],
        )

    def test_executed_tree_reports_created_ids(self):
        responses = [
            _response(
                "campaign_budget_result", "customers/1234567890/campaignBudgets/101"
            ),
            _response("campaign_result", "customers/1234567890/campaigns/202"),
            _response(
                "campaign_criterion_result",
                "customers/1234567890/campaignCriteria/202~2840",
            ),
            _response(
                "campaign_criterion_result",
                "customers/1234567890/campaignCriteria/202~1000",
            ),
            _response(
                "campaign_criterion_result",
                "customers/1234567890/campaignCriteria/202~9",
            ),
            _response("ad_group_result", "customers/1234567890/adGroups/303"),
            _response("ad_group_ad_result", "customers/1234567890/adGroupAds/303~404"),
            _response(
                "ad_group_criterion_result",
                "customers/1234567890/adGroupCriteria/303~505",
            ),
        ]
        client, _, request = _call_client(responses=responses)
        result = _result(tree_tool.call(client, {**_tree(), "validate_only": False}))
        self.assertFalse(request.validate_only)
        self.assertEqual(result["status"], "created")
        created = {entry["path"]: entry for entry in result["created"]}
        self.assertEqual(created["campaign"]["id"], "202")
        self.assertEqual(created["ad_groups[0]"]["id"], "303")
        self.assertEqual(created["ad_groups[0].ads[0]"]["id"], "404")
        self.assertEqual(created["ad_groups[0].keywords[0]"]["id"], "505")

    def test_no_answer_after_send_is_unknown_and_not_retried(self):
        from google.api_core.exceptions import DeadlineExceeded

        client, service, _ = _call_client(error=DeadlineExceeded("timed out"))
        result = _result(tree_tool.call(client, {**_tree(), "validate_only": False}))
        self.assertEqual(result["status"], "unknown")
        service.mutate.assert_called_once()

    def test_server_side_failures_after_send_are_unknown(self):
        from google.api_core.exceptions import Cancelled, InternalServerError, Unknown

        for error in (InternalServerError("boom"), Unknown("?"), Cancelled("x")):
            with self.subTest(type(error).__name__):
                client, service, _ = _call_client(error=error)
                result = _result(
                    tree_tool.call(client, {**_tree(), "validate_only": False})
                )
                self.assertEqual(result["status"], "unknown")
                service.mutate.assert_called_once()

    def test_an_unreadable_success_is_still_created(self):
        broken = mock.MagicMock()
        type(broken).pb = mock.MagicMock(
            side_effect=TypeError("unexpected response shape")
        )
        client, _, _ = _call_client(responses=[broken])
        result = _result(tree_tool.call(client, {**_tree(), "validate_only": False}))
        self.assertEqual(result["status"], "created")
        self.assertTrue(all(entry["id"] == "" for entry in result["created"]))

    def test_no_answer_on_a_dry_run_is_an_error(self):
        from google.api_core.exceptions import DeadlineExceeded

        client, _, _ = _call_client(error=DeadlineExceeded("timed out"))
        with self.assertRaises(RuntimeError):
            tree_tool.call(client, _tree())

    def test_unlocated_google_error_raises(self):
        client, _, _ = _call_client(
            error=_google_error(0, "Not authorized.", field="customer_id")
        )
        with self.assertRaisesRegex(RuntimeError, "Not authorized"):
            tree_tool.call(client, _tree())

    def test_kind_of_every_path(self):
        expected = {
            "campaign": "campaign",
            "campaign.budget": "campaign_budget",
            "campaign.locations[0]": "location",
            "campaign.languages[1]": "language",
            "campaign.negative_keywords[0]": "negative_keyword",
            "ad_groups[2]": "ad_group",
            "ad_groups[0].ads[0]": "ad",
            "ad_groups[0].keywords[3]": "keyword",
            "ad_groups[0].negative_keywords[0]": "negative_keyword",
            "ads[0]": "ad",
            "keywords[0]": "keyword",
        }
        self.assertEqual({path: tree_tool.kind_of(path) for path in expected}, expected)

    def test_registered_on_the_server(self):
        from google_ads_mcp import server

        self.assertIn(tree_tool, server.TOOL_MODULES)


if __name__ == "__main__":
    unittest.main()
