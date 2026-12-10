"""Environment-variable configuration loaded at server start.

The parent process (clio-idx) passes the OAuth2 refresh-token credential
directly as environment variables — ``GOOGLE_ADS_CLIENT_ID``,
``GOOGLE_ADS_CLIENT_SECRET`` and ``GOOGLE_ADS_REFRESH_TOKEN`` — rather than
staging an authorized_user JSON file on disk. This module is the single
point that reads those vars — keep the contract here so changes on the
clio-idx side have one place to update on this side.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field


class ConfigError(RuntimeError):
    """Raised when required environment variables are missing or invalid."""


@dataclass(frozen=True)
class AccountEntry:
    """One advertiser account this connection may use, and the manager it is reached through."""

    login_customer_id: str | None
    name: str = ""
    currency_code: str = ""


@dataclass(frozen=True)
class ServerConfig:
    client_id: str
    client_secret: str
    refresh_token: str
    developer_token: str
    # ``None`` when no MCC is configured. Passing a non-numeric placeholder
    # like ``"google_ads"`` to the API surfaces as a cryptic INVALID_CUSTOMER_ID,
    # so we only honor numeric values — anything else is dropped at the source.
    login_customer_id: str | None
    # The connection's ticked accounts (``GOOGLE_ADS_ACCOUNTS``). ``None`` = no map: a connection made
    # before accounts were chosen, served on ``login_customer_id`` alone and never refused.
    accounts: dict[str, AccountEntry] | None = field(default=None)
    # The Google Ads API version every call uses (``GOOGLE_ADS_API_VERSION``, e.g. "v26"). Set by the
    # parent from one setting so a library upgrade never moves the version on its own.
    api_version: str = field(default="")


def _digits(value: object) -> str:
    text = str(value or "").replace("-", "").strip()
    return text if text.isdigit() else ""


def _parse_accounts(raw: str) -> dict[str, AccountEntry] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ConfigError(f"GOOGLE_ADS_ACCOUNTS is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("GOOGLE_ADS_ACCOUNTS must be a JSON object of customer id -> account.")
    accounts: dict[str, AccountEntry] = {}
    for customer_id, entry in data.items():
        cid = _digits(customer_id)
        if not cid or not isinstance(entry, dict):
            raise ConfigError(f"GOOGLE_ADS_ACCOUNTS has an invalid entry for {customer_id!r}.")
        accounts[cid] = AccountEntry(
            login_customer_id=_digits(entry.get("login_customer_id")) or None,
            name=str(entry.get("name") or ""),
            currency_code=str(entry.get("currency_code") or ""),
        )
    return accounts


def load_config() -> ServerConfig:
    """Read env vars and validate minimal required inputs.

    Raises:
        ConfigError: When the developer token or any of the OAuth2 credential
                     vars are absent. Each is a hard error because every API
                     call downstream would otherwise fail with a less
                     actionable message.
    """
    # The OAuth2 refresh-token credential, passed in-memory by the parent
    # process. We use the same names the official google-ads SDK recognizes.
    oauth_vars = {
        "GOOGLE_ADS_CLIENT_ID": os.environ.get("GOOGLE_ADS_CLIENT_ID", ""),
        "GOOGLE_ADS_CLIENT_SECRET": os.environ.get("GOOGLE_ADS_CLIENT_SECRET", ""),
        "GOOGLE_ADS_REFRESH_TOKEN": os.environ.get("GOOGLE_ADS_REFRESH_TOKEN", ""),
    }
    missing = [name for name, value in oauth_vars.items() if not value]
    if missing:
        raise ConfigError(
            f"Missing required OAuth credential env var(s): {', '.join(sorted(missing))}. "
            "The parent process is responsible for setting these — see clio-idx "
            "api/utils/mcp_config.py:build_google_ads_subprocess_env."
        )

    developer_token = os.environ.get("GOOGLE_ADS_DEVELOPER_TOKEN", "")
    if not developer_token:
        raise ConfigError(
            "GOOGLE_ADS_DEVELOPER_TOKEN is not set. Configure it in the parent "
            "process's Django settings and re-spawn this server."
        )

    raw_login_customer_id = os.environ.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID", "")
    login_customer_id = (
        raw_login_customer_id if raw_login_customer_id.isdigit() else None
    )

    api_version = os.environ.get("GOOGLE_ADS_API_VERSION", "").strip()
    if not api_version:
        raise ConfigError(
            "GOOGLE_ADS_API_VERSION is not set. The parent process sets it (clio-idx settings."
            "GOOGLE_ADS_API_VERSION) so the API version never follows the library default."
        )

    return ServerConfig(
        client_id=oauth_vars["GOOGLE_ADS_CLIENT_ID"],
        client_secret=oauth_vars["GOOGLE_ADS_CLIENT_SECRET"],
        refresh_token=oauth_vars["GOOGLE_ADS_REFRESH_TOKEN"],
        developer_token=developer_token,
        login_customer_id=login_customer_id,
        accounts=_parse_accounts(os.environ.get("GOOGLE_ADS_ACCOUNTS", "")),
        api_version=api_version,
    )
