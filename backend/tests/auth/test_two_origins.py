"""Signing in and changing something work at both addresses, and only from the same one."""

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.api.app import create_app
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.storage.observations import PostgresObservationRepository
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import ASGIApp, Receive, Scope, Send

from .support import PASSWORD, SETUP_TOKEN, USERNAME, AuthContext

pytestmark = pytest.mark.integration
LOCAL = "http://127.0.0.1:4180"
REMOTE = "https://bunnyui.fictional.ts.net"
SOCKET = Path("/run/fictional/web.sock")
# These routes read their body before the origin. Every other one refuses the origin first.
BODIES = {
    "/api/v1/setup": {"setup_token": SETUP_TOKEN, "username": USERNAME, "password": PASSWORD},
    "/api/v1/auth/login": {"username": USERNAME, "password": PASSWORD},
    "/api/v1/auth/password": {"current_password": PASSWORD, "new_password": PASSWORD + "-2"},
}
PHONE, OTHER_PHONE = "100.64.0.9", "100.64.0.10"


@pytest.fixture
def app(auth: AuthContext) -> FastAPI:
    auth.claim()
    return create_app(
        auth.service,
        ObservationService(PostgresObservationRepository(auth.database)),
        PluginLoader({}),
        public_origin=LOCAL,
        allow_insecure_http=True,
        ready=auth.database.schema_ready,
        web_socket=SOCKET,
    )


def through_socket(app: ASGIApp) -> ASGIApp:
    """Name the server as Uvicorn does for a Unix socket."""

    async def wrapped(scope: Scope, receive: Receive, send: Send) -> None:
        await app({**scope, "server": (str(SOCKET), None), "client": None}, receive, send)

    return wrapped


@pytest.fixture
def local(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url=LOCAL, client=("127.0.0.1", 50000)) as client:
        yield client


@pytest.fixture
def remote(app: FastAPI) -> Iterator[TestClient]:
    headers = {"X-Forwarded-For": PHONE}
    with TestClient(through_socket(app), base_url=REMOTE, headers=headers) as client:
        yield client


def sign_in(client: TestClient, origin: str, **headers: str) -> Any:
    return client.post(
        "/api/v1/auth/login",
        headers={"Origin": origin, **headers},
        json={"username": USERNAME, "password": PASSWORD},
    )


def test_a_person_signs_in_at_each_address(local: TestClient, remote: TestClient) -> None:
    here = sign_in(local, LOCAL)
    there = sign_in(remote, REMOTE)
    assert (here.status_code, there.status_code) == (200, 200)
    assert "; secure" not in here.headers["set-cookie"].lower()
    for part in ("; secure", "; httponly", "; samesite=strict"):
        assert part in there.headers["set-cookie"].lower()
    assert "domain=" not in there.headers["set-cookie"].lower()
    assert local.get("/api/v1/auth/me").status_code == 200
    assert remote.get("/api/v1/auth/me").status_code == 200
    gone = remote.post("/api/v1/auth/logout", headers={"Origin": REMOTE})
    assert gone.status_code == 204 and "; secure" in gone.headers["set-cookie"].lower()
    assert local.get("/api/v1/auth/me").status_code == 200


def test_the_limits_see_each_device(auth: AuthContext, remote: TestClient) -> None:
    def wrong(address: str) -> int:
        return remote.post(
            "/api/v1/auth/login",
            headers={"Origin": REMOTE, "X-Forwarded-For": address},
            json={"username": USERNAME, "password": "synthetic-wrong-password"},
        ).status_code

    assert [wrong(OTHER_PHONE) for _ in range(11)] == [401] * 10 + [429]
    assert sign_in(remote, REMOTE).status_code == 200


def changing_routes(app: FastAPI) -> list[tuple[str, str]]:
    found = [
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
        if method in {"post", "put", "patch", "delete"}
    ]
    assert len(found) > 50
    return found


def test_no_route_accepts_the_origin_of_the_other_address(
    auth: AuthContext, app: FastAPI, local: TestClient, remote: TestClient
) -> None:
    assert sign_in(local, LOCAL).status_code == sign_in(remote, REMOTE).status_code == 200
    for method, path in changing_routes(app):
        # Each session may send only so many requests in a minute.
        auth.clock.instant += timedelta(minutes=1)
        address = path.replace("{", "").replace("}", "")
        for client, other in ((local, REMOTE), (remote, LOCAL)):
            for origin in (other, "https://elsewhere.invalid", "null", None):
                headers = {"Idempotency-Key": str(uuid4())}
                if origin is not None:
                    headers["Origin"] = origin
                answer = client.request(method, address, headers=headers, json=BODIES.get(path, {}))
                assert answer.status_code == 403, (method, path, answer.text)
                assert answer.json()["code"] == "origin_denied", (method, path)


def test_a_change_works_at_its_own_address(local: TestClient, remote: TestClient) -> None:
    for client, origin in ((local, LOCAL), (remote, REMOTE)):
        assert sign_in(client, origin).status_code == 200
        made = client.post(
            "/api/v1/auth/credentials",
            headers={"Origin": origin, "Idempotency-Key": str(uuid4())},
            json={"name": "Synthetic API client", "scopes": ["observe:read"]},
        )
        assert made.status_code == 201, made.text
