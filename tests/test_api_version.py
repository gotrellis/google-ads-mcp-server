"""The API version comes from GOOGLE_ADS_API_VERSION, never the library default.

Run with: ``uv run python -m unittest discover -s tests``
"""

from __future__ import annotations

import unittest
from unittest import mock

from google_ads_mcp.client import build_client
from google_ads_mcp.config import ConfigError, load_config

_ENV = {
    "GOOGLE_ADS_CLIENT_ID": "c",
    "GOOGLE_ADS_CLIENT_SECRET": "s",
    "GOOGLE_ADS_REFRESH_TOKEN": "r",
    "GOOGLE_ADS_DEVELOPER_TOKEN": "d",
}


class ApiVersionTests(unittest.TestCase):
    @mock.patch("google_ads_mcp.client.GoogleAdsClient.load_from_dict")
    def test_client_uses_env_version(self, load_from_dict):
        with mock.patch.dict("os.environ", {**_ENV, "GOOGLE_ADS_API_VERSION": "v24"}, clear=True):
            build_client(load_config())
        self.assertEqual(load_from_dict.call_args.kwargs["version"], "v24")

    def test_missing_version_is_a_config_error(self):
        with mock.patch.dict("os.environ", _ENV, clear=True):
            with self.assertRaises(ConfigError) as ctx:
                load_config()
        self.assertIn("GOOGLE_ADS_API_VERSION is not set", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
