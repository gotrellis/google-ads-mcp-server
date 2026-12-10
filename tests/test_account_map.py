"""The connection's account map: which accounts a call may name, and through which manager.

Run with: ``uv run python -m unittest discover -s tests``
"""

from __future__ import annotations

import json
import unittest
from unittest import mock

from google_ads_mcp import server as server_module
from google_ads_mcp.config import ConfigError, load_config

_BASE_ENV = {
    "GOOGLE_ADS_CLIENT_ID": "client-id-123",
    "GOOGLE_ADS_CLIENT_SECRET": "client-secret-xyz",
    "GOOGLE_ADS_REFRESH_TOKEN": "rt-xyz",
    "GOOGLE_ADS_DEVELOPER_TOKEN": "dev-token-abc",
    "GOOGLE_ADS_API_VERSION": "v26",
}
_MAP = {
    "6584437513": {"login_customer_id": "5665266647", "name": "Abani Rugs", "currency_code": "USD"},
    "3000000001": {"login_customer_id": "", "name": "Own account", "currency_code": "CAD"},
}


def _dispatcher(env: dict):
    """The server's dispatch function, built under ``env`` with tool calls recorded."""
    calls: list[tuple[str, object, dict]] = []

    def fake_call(name):
        def call(client, arguments):
            calls.append((name, client, arguments))
            return []

        return call

    patches = [mock.patch.dict("os.environ", env, clear=True)]
    for mod in server_module.TOOL_MODULES:
        patches.append(mock.patch.object(mod, "call", fake_call(mod.TOOL.name)))
    return patches, calls


class AccountMapTests(unittest.TestCase):
    def _run(self, env, name, arguments):
        patches, calls = _dispatcher(env)
        built = []

        def fake_build(config, login=None):
            built.append(login)
            return f"client:{login}"

        for p in patches:
            p.start()
        self.addCleanup(mock.patch.stopall)
        with mock.patch.object(server_module, "build_client", side_effect=fake_build):
            dispatch = server_module._build_dispatch()
            for args in arguments:
                dispatch(name, args)
        return calls, built, dispatch

    def test_unknown_customer_refused(self):
        env = {**_BASE_ENV, "GOOGLE_ADS_ACCOUNTS": json.dumps(_MAP)}
        with self.assertRaises(ValueError) as ctx:
            self._run(env, "search", [{"customer_id": "3758854568"}])
        self.assertIn("3758854568 is not one of this connection's Google Ads accounts", str(ctx.exception))

    def test_currency_comes_from_the_account_map(self):
        env = {**_BASE_ENV, "GOOGLE_ADS_ACCOUNTS": json.dumps(_MAP)}
        calls, _, _ = self._run(env, "keyword_ideas", [{"customer_id": "6584437513", "keywords": ["rugs"]}])
        self.assertEqual(calls[0][2]["_account_currency"], "USD")

    def test_keyword_research_on_an_unticked_account_refused(self):
        env = {**_BASE_ENV, "GOOGLE_ADS_ACCOUNTS": json.dumps(_MAP)}
        with self.assertRaisesRegex(ValueError, "is not one of this connection's Google Ads accounts"):
            self._run(env, "keyword_volumes", [{"customer_id": "3758854568", "keywords": ["rugs"]}])

    def test_client_per_login(self):
        env = {**_BASE_ENV, "GOOGLE_ADS_ACCOUNTS": json.dumps(_MAP)}
        calls, built, _ = self._run(
            env,
            "search",
            [{"customer_id": "6584437513"}, {"customer_id": "3000000001"}, {"customer_id": "6584437513"}],
        )
        self.assertEqual(built, ["5665266647", None])
        self.assertEqual([c[1] for c in calls], ["client:5665266647", "client:None", "client:5665266647"])

    def test_customer_id_dashes_accepted(self):
        env = {**_BASE_ENV, "GOOGLE_ADS_ACCOUNTS": json.dumps(_MAP)}
        calls, built, _ = self._run(env, "search", [{"customer_id": "658-443-7513"}])
        self.assertEqual(built, ["5665266647"])

    def test_list_accessible_customers_returns_map(self):
        env = {**_BASE_ENV, "GOOGLE_ADS_ACCOUNTS": json.dumps(_MAP)}
        patches, calls = _dispatcher(env)
        for p in patches:
            p.start()
        self.addCleanup(mock.patch.stopall)
        with mock.patch.object(server_module, "build_client") as build:
            result = server_module._build_dispatch()("list_accessible_customers", {})
            build.assert_not_called()
        payload = json.loads(result[0].text)
        self.assertEqual(payload["customer_ids"], ["6584437513", "3000000001"])
        self.assertEqual(
            payload["accounts"][0], {"customer_id": "6584437513", "name": "Abani Rugs", "currency_code": "USD"}
        )
        self.assertEqual(calls, [])

    def test_no_map_keeps_legacy_login(self):
        env = {**_BASE_ENV, "GOOGLE_ADS_LOGIN_CUSTOMER_ID": "5665266647"}
        calls, built, _ = self._run(env, "search", [{"customer_id": "1111111111"}])
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(built), 1)

    def test_invalid_map_json_is_a_config_error(self):
        with mock.patch.dict("os.environ", {**_BASE_ENV, "GOOGLE_ADS_ACCOUNTS": "{nope"}, clear=True):
            with self.assertRaises(ConfigError):
                load_config()


if __name__ == "__main__":
    unittest.main()
