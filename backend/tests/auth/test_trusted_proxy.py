"""A forwarded client address counts only when a configured proxy supplies it."""

from typing import cast

import pytest
import uvicorn
from bunnyui.api.app import create_app
from bunnyui.domain.auth import digest
from bunnyui.runtime.config import trusted_proxies
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.storage.observations import PostgresObservationRepository
from fastapi.testclient import TestClient
from starlette.types import ASGIApp

from .support import PASSWORD, USERNAME, AuthContext

pytestmark = pytest.mark.integration
ORIGIN = "https://proxy-fixture.invalid"
PROXY = "192.0.2.10"
OWNER_ADDRESS = "198.51.100.20"
OTHER_ADDRESS = "198.51.100.66"


def served(auth: AuthContext, allowlist: str) -> ASGIApp:
    """Load the application through Uvicorn, which owns forwarded-address handling."""
    app = create_app(
        auth.service,
        ObservationService(PostgresObservationRepository(auth.database)),
        PluginLoader({}),
        public_origin=ORIGIN,
        ready=auth.database.schema_ready,
    )
    proxies = trusted_proxies(allowlist)
    # The runtime test covers these same options as passed by the app role.
    config = uvicorn.Config(
        app, proxy_headers=bool(proxies), forwarded_allow_ips=list(proxies), log_config=None
    )
    config.load()
    return cast(ASGIApp, vars(config)["loaded_app"])


def client(app: ASGIApp, peer: str) -> TestClient:
    return TestClient(app, base_url=ORIGIN, client=(peer, 50000))


def sign_in(peer: TestClient, username: str, forwarded: str) -> int:
    return peer.post(
        "/api/v1/auth/login",
        headers={"Origin": ORIGIN, "X-Forwarded-For": forwarded},
        json={"username": username, "password": PASSWORD},
    ).status_code


def test_configured_proxy_separates_clients_and_other_peers_cannot(auth: AuthContext) -> None:
    auth.claim()
    app = served(auth, f"{PROXY}/32")
    proxied = client(app, PROXY)
    for index in range(30):
        assert sign_in(proxied, f"missing-{index}", OTHER_ADDRESS) == 401
    assert sign_in(proxied, USERNAME, OTHER_ADDRESS) == 429
    # A client-supplied prefix does not replace the address that the proxy appended.
    assert sign_in(proxied, USERNAME, f"{OWNER_ADDRESS}, {OTHER_ADDRESS}") == 429
    # The same address without the proxy cannot name another one to escape its limit.
    assert sign_in(client(app, OTHER_ADDRESS), USERNAME, OWNER_ADDRESS) == 429
    assert sign_in(proxied, USERNAME, OWNER_ADDRESS) == 200


def test_forwarded_addresses_are_ignored_by_default(
    auth: AuthContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Uvicorn's own environment fallback must not enable trust behind the application setting.
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    auth.claim()
    app = served(auth, "")
    for index in range(30):
        assert auth.repository.admit_login(
            digest(f"synthetic-account-{index}"), digest("127.0.0.1"), auth.clock()
        )
    assert sign_in(client(app, "127.0.0.1"), USERNAME, OWNER_ADDRESS) == 429
    assert sign_in(client(app, OWNER_ADDRESS), USERNAME, "127.0.0.1") == 200


def test_trusted_proxy_cannot_replace_the_host_or_origin_policy(auth: AuthContext) -> None:
    auth.claim()
    proxied = client(served(auth, PROXY), PROXY)
    body = {"username": USERNAME, "password": PASSWORD}
    forwarded = {
        "X-Forwarded-For": OWNER_ADDRESS,
        "X-Forwarded-Host": "proxy-fixture.invalid",
        "X-Forwarded-Proto": "https",
    }
    foreign_host = proxied.post(
        "/api/v1/auth/login",
        headers={**forwarded, "Origin": ORIGIN, "Host": "foreign.invalid"},
        json=body,
    )
    assert foreign_host.status_code == 400 and foreign_host.json()["code"] == "host_denied"
    foreign_origin = proxied.post(
        "/api/v1/auth/login",
        headers={**forwarded, "Origin": "https://foreign.invalid"},
        json=body,
    )
    assert foreign_origin.status_code == 403
    assert foreign_origin.json()["code"] == "origin_denied"
