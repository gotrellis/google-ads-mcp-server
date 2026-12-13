"""Thin wrapper around the official google-ads Python client.

We construct ``GoogleAdsClient`` from the env-var-derived
``ServerConfig`` rather than from the SDK's default YAML loader so the
credentials are explicit and the contract with clio-idx stays testable.

The wrapper is intentionally small. Tool implementations call into the
underlying ``GoogleAdsClient.get_service(...)`` directly so they can use
the SDK's typed request objects without an extra abstraction layer.
"""

from __future__ import annotations

from google.ads.googleads.client import GoogleAdsClient
from google.oauth2.credentials import Credentials

from .config import ServerConfig


_FROM_CONFIG = object()


def build_client(config: ServerConfig, login_customer_id: object = _FROM_CONFIG) -> GoogleAdsClient:
    """Construct a GoogleAdsClient using OAuth refresh-token credentials.

    The official client accepts a ``credentials`` dict alongside the
    developer token. We pass the OAuth2 refresh-token credential directly
    from the env-var-derived config rather than going through
    ``google.auth.default()`` or a credentials file on disk.
    """
    init_kwargs: dict = {
        "developer_token": config.developer_token,
        "client_id": config.client_id,
        "client_secret": config.client_secret,
        "refresh_token": config.refresh_token,
        "use_proto_plus": True,
    }
    login = config.login_customer_id if login_customer_id is _FROM_CONFIG else login_customer_id
    if login:
        init_kwargs["login_customer_id"] = login

    return GoogleAdsClient.load_from_dict(init_kwargs, version=config.api_version or None)


def scoped_credentials(credentials: Credentials, scope: str) -> Credentials:
    """The connection's own OAuth credential (its refresh token), asking for ``scope`` alone: for a Google API outside
    the Google Ads client (the Data Manager API). Google refuses the refresh when the person never allowed ``scope``."""
    return Credentials(None, refresh_token=credentials.refresh_token, client_id=credentials.client_id,
                       client_secret=credentials.client_secret, token_uri=credentials.token_uri, scopes=[scope])
