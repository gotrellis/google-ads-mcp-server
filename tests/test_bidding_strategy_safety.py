"""A bidding strategy switch never silently wipes a target, a bid ceiling or a portfolio.

Run with: ``uv run python -m unittest discover -s tests``
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from google_ads_mcp.tools import set_campaign_bidding_strategy as tool


def _campaign(**current):
    """A campaign row as GoogleAdsService.search_stream returns it, with the given bidding values."""
    return SimpleNamespace(
        bidding_strategy=current.get("portfolio", ""),
        target_cpa=SimpleNamespace(target_cpa_micros=current.get("tcpa", 0)),
        maximize_conversions=SimpleNamespace(target_cpa_micros=current.get("mc_tcpa", 0)),
        target_roas=SimpleNamespace(target_roas=current.get("troas", 0)),
        maximize_conversion_value=SimpleNamespace(target_roas=current.get("mcv_troas", 0)),
        target_spend=SimpleNamespace(cpc_bid_ceiling_micros=current.get("ceiling", 0)),
    )


def _client(**current):
    client = mock.MagicMock()
    ads = mock.MagicMock(name="GoogleAdsService")
    ads.search_stream.return_value = [SimpleNamespace(results=[SimpleNamespace(campaign=_campaign(**current))])]
    campaigns = mock.MagicMock(name="CampaignService")
    campaigns.campaign_path.return_value = "customers/123/campaigns/55"
    campaigns.mutate_campaigns.return_value.results = [SimpleNamespace(resource_name="customers/123/campaigns/55")]
    client.get_service.side_effect = lambda name: {"GoogleAdsService": ads, "CampaignService": campaigns}[name]
    operation = mock.MagicMock(name="CampaignOperation")
    client.get_type.side_effect = lambda name: {"CampaignOperation": operation}.get(name, mock.MagicMock(name=name))
    return client, campaigns, operation


def _args(**extra):
    return {"customer_id": "123", "campaign_id": "55", **extra}


class BiddingSwitchSafetyTests(unittest.TestCase):
    def test_switch_dropping_target_cpa_refused(self):
        client, campaigns, _ = _client(tcpa=5_000_000)
        with self.assertRaises(ValueError) as ctx:
            tool.call(client, _args(bidding_strategy="MANUAL_CPC"))
        self.assertIn("would remove the campaign's target CPA", str(ctx.exception))
        campaigns.mutate_campaigns.assert_not_called()

        client, campaigns, _ = _client(tcpa=5_000_000)
        tool.call(client, _args(bidding_strategy="MANUAL_CPC", clear_existing_targets=True))
        campaigns.mutate_campaigns.assert_called_once()

    def test_target_spend_dropping_bid_ceiling_refused(self):
        client, campaigns, _ = _client(ceiling=2_000_000)
        with self.assertRaises(ValueError):
            tool.call(client, _args(bidding_strategy="TARGET_SPEND"))
        campaigns.mutate_campaigns.assert_not_called()

        client, campaigns, operation = _client(ceiling=2_000_000)
        tool.call(client, _args(bidding_strategy="TARGET_SPEND", cpc_bid_ceiling_micros=3_000_000))
        self.assertEqual(operation.update.target_spend.cpc_bid_ceiling_micros, 3_000_000)

    def test_resetting_max_conversions_keeps_target_when_passed(self):
        client, campaigns, operation = _client(mc_tcpa=5_000_000)
        tool.call(client, _args(bidding_strategy="MAXIMIZE_CONVERSIONS", target_cpa_micros=6_000_000))
        self.assertEqual(operation.update.maximize_conversions.target_cpa_micros, 6_000_000)
        campaigns.mutate_campaigns.assert_called_once()

    def test_dropping_target_roas_refused(self):
        client, campaigns, _ = _client(mcv_troas=4.0)
        with self.assertRaises(ValueError) as ctx:
            tool.call(client, _args(bidding_strategy="MAXIMIZE_CONVERSIONS"))
        self.assertIn("target ROAS", str(ctx.exception))

    def test_portfolio_detach_refused(self):
        client, campaigns, _ = _client(portfolio="customers/123/biddingStrategies/9")
        with self.assertRaises(ValueError) as ctx:
            tool.call(client, _args(bidding_strategy="TARGET_SPEND"))
        self.assertIn("detach_portfolio=true", str(ctx.exception))
        campaigns.mutate_campaigns.assert_not_called()

        client, campaigns, _ = _client(portfolio="customers/123/biddingStrategies/9")
        tool.call(client, _args(bidding_strategy="TARGET_SPEND", detach_portfolio=True))
        campaigns.mutate_campaigns.assert_called_once()

    def test_nonpositive_target_refused(self):
        client, campaigns, _ = _client()
        with self.assertRaises(ValueError):
            tool.call(client, _args(bidding_strategy="MAXIMIZE_CONVERSIONS", target_cpa_micros=0))
        campaigns.mutate_campaigns.assert_not_called()

    def test_enhanced_cpc_never_enabled(self):
        client, _, operation = _client()
        tool.call(client, _args(bidding_strategy="MANUAL_CPC", enhanced_cpc=True))
        self.assertIs(operation.update.manual_cpc.enhanced_cpc_enabled, False)


if __name__ == "__main__":
    unittest.main()
