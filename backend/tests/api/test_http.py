"""HTTP access controls and event behavior against isolated PostgreSQL state."""

import asyncio
import base64
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.api.app import create_app
from bunnyui.api.context import Context
from bunnyui.api.events import stream
from bunnyui.domain.auth import ALL_PERMISSIONS, digest
from bunnyui.security.passwords import Argon2Passwords
from bunnyui.services.auth import AuthService
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.database import Database
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui_fixture import FixtureAdapter
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from starlette.requests import Request
from starlette.types import Message

from backend.tests.rules.support import rule

ORIGIN = "https://fixture.invalid"
PASSWORD = "synthetic-test-passphrase"
SETUP = "synthetic-setup-token"
pytestmark = pytest.mark.integration


@dataclass
class Harness:
    client: TestClient
    app: FastAPI
    context: Context
    database: Database


@pytest.fixture
def harness(database: Database) -> Iterator[Harness]:
    access = AuthService(PostgresAuthRepository(database), Argon2Passwords(), digest(SETUP))
    repository = PostgresObservationRepository(database)
    observations = ObservationService(repository)
    plugins = PluginLoader({"bunnyui.fixture": FixtureAdapter})
    adapters = plugins.load(["bunnyui.fixture"], ALL_PERMISSIONS)
    for adapter in adapters:
        adapter.start(repository)
        adapter.collect()
        adapter.stop()
    with Projector(database) as projector:
        assert projector.run_once() == 1
    app = create_app(
        access, observations, plugins, public_origin=ORIGIN, ready=database.schema_ready
    )
    context = Context(access, observations, plugins, database.schema_ready)
    with TestClient(app, base_url=ORIGIN, raise_server_exceptions=False) as client:
        yield Harness(client, app, context, database)


def claim(harness: Harness) -> dict[str, Any]:
    response = harness.client.post(
        "/api/v1/setup",
        headers={"Origin": ORIGIN},
        json={
            "setup_token": SETUP,
            "username": "owner",
            "password": PASSWORD,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def issue(harness: Harness, scopes: list[str]) -> dict[str, Any]:
    response = harness.client.post(
        "/api/v1/auth/credentials",
        headers={
            "Origin": ORIGIN,
            "Idempotency-Key": str(uuid4()),
        },
        json={"name": "Synthetic API client", "scopes": scopes},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_readiness_and_protocol_error_have_the_documented_responses(harness: Harness) -> None:
    endpoints = harness.app.openapi()["paths"]
    ready = endpoints["/readyz"]["get"]["responses"]
    assert ready["503"]["content"] == ready["200"]["content"]
    missing = endpoints["/api/v1/snapshot"]["get"]["responses"]["404"]["content"]
    assert list(missing) == ["application/problem+json"]
    timeout = endpoints["/api/v1/setup"]["post"]["responses"]["408"]["content"]
    assert timeout == missing
    response = harness.client.post("/healthz", headers={"Origin": ORIGIN})
    assert response.status_code == 405
    assert response.headers["allow"] == "GET, HEAD"
    assert response.headers["content-type"].startswith("application/problem+json")
    with harness.database.session() as session:
        session.execute(text("UPDATE alembic_version SET version_num='future'"))
    response = harness.client.get("/readyz")
    assert (response.status_code, response.json()) == (503, {"status": "unavailable"})


def test_unclaimed_surface_and_secure_cookie(harness: Harness) -> None:
    client = harness.client
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json() == {"status": "ready"}
    assert client.get("/api/v1/setup/status").json() == {"claimed": False}
    for path in [
        "/api/v1/snapshot",
        "/api/v1/workspace",
        "/api/v1/plugins",
        "/api/v1/auth/me",
        "/api/v1/auth/sessions",
        "/api/v1/auth/credentials",
        "/api/v1/auth/audit",
        "/api/v1/events",
        "/api/v1/openapi.json",
    ]:
        response = client.get(path)
        assert response.status_code == 401, path
        assert response.headers["content-type"].startswith("application/problem+json")
        assert set(response.json()) == {"status", "code", "detail", "request_id", "errors"}
        # A request for the headers alone needs the same sign-in.
        assert client.head(path).status_code == 401, path
    assert claim(harness)["permissions"] == sorted(ALL_PERMISSIONS)
    cookie = client.cookies.get("ht_session")
    assert cookie and cookie.startswith("ht_ses_")
    login = client.post(
        "/api/v1/auth/login",
        headers={"Origin": ORIGIN},
        json={"username": "owner", "password": PASSWORD},
    )
    header = login.headers["set-cookie"].lower()
    assert all(flag in header for flag in ["secure", "httponly", "samesite=strict", "path=/"])
    assert "domain=" not in header
    assert client.get("/api/v1/setup/status").json() == {"claimed": True}


def test_permission_matrix_and_bad_bearer_never_uses_cookie(harness: Harness) -> None:
    claim(harness)
    token = issue(harness, ["observe:read"])["token"]
    for value in ["Bearer invalid", "", "Basic abc", "Bearer ht_api_nonexistent"]:
        response = harness.client.get("/api/v1/snapshot", headers={"Authorization": value})
        assert response.status_code == 401
    headers = {"Authorization": f"Bearer {token}"}
    assert harness.client.get("/api/v1/snapshot", headers=headers).status_code == 200
    assert harness.client.get("/api/v1/auth/me", headers=headers).json()["session_id"] is None
    for path in ["sessions", "credentials", "audit"]:
        assert harness.client.get(f"/api/v1/auth/{path}", headers=headers).status_code == 403
    assert (
        harness.client.put(
            "/api/v1/nodes/fixture-base/watched", headers=headers, json={"watched": True}
        ).status_code
        == 403
    )
    assert harness.client.get("/api/v1/snapshot", params={"token": token}).status_code == 200
    harness.client.cookies.clear()
    assert harness.client.get("/api/v1/snapshot", params={"token": token}).status_code == 401


def test_host_origin_and_bounded_secret_safe_errors(harness: Harness) -> None:
    client = harness.client
    payload = {"setup_token": SETUP, "username": "owner", "password": PASSWORD}
    for origin in [None, "https://foreign.invalid", "null"]:
        headers = {"Origin": origin} if origin else {}
        # An unvalidated Authorization header must never bypass bootstrap CSRF checks.
        headers["Authorization"] = "Bearer invalid"
        assert client.post("/api/v1/setup", json=payload, headers=headers).status_code == 403
    assert (
        client.get(
            "/healthz", headers={"Host": "foreign.invalid", "X-Forwarded-Host": "fixture.invalid"}
        ).status_code
        == 400
    )
    claim(harness)
    for method, path, body in [
        ("POST", "/api/v1/auth/login", {"username": "owner", "password": PASSWORD}),
        ("POST", "/api/v1/auth/logout", None),
        ("PUT", "/api/v1/nodes/fixture-base/watched", {"watched": True}),
    ]:
        response = client.request(method, path, json=body)
        assert response.status_code == 403
    sentinel = "private-request-sentinel"
    invalid = client.post(
        "/api/v1/auth/login",
        headers={"Origin": ORIGIN},
        json={"username": "owner", "password": PASSWORD, sentinel: sentinel},
    )
    assert invalid.status_code == 422
    assert sentinel not in invalid.text and PASSWORD not in invalid.text
    large = client.post(
        "/api/v1/auth/login",
        content=sentinel * 2000,
        headers={"Origin": ORIGIN, "Content-Type": "application/json"},
    )
    assert large.status_code == 413 and sentinel not in large.text


def test_the_owner_changes_the_password_through_http(harness: Harness) -> None:
    claim(harness)
    path, new = "/api/v1/auth/password", "another-synthetic-passphrase"
    body = {"current_password": PASSWORD, "new_password": new}
    assert harness.client.post(path, json=body).status_code == 403
    headers = {"Origin": ORIGIN}
    wrong = harness.client.post(
        path, headers=headers, json={**body, "current_password": "wrong-synthetic-passphrase"}
    )
    # Only a lost session answers 401, because the page signs out on it.
    assert (wrong.status_code, wrong.json()["code"]) == (422, "current_password_incorrect")
    assert "synthetic-passphrase" not in wrong.text
    assert harness.client.post(path, headers=headers, json=body).status_code == 204
    assert harness.client.get("/api/v1/auth/me").status_code == 200
    signed_in = harness.client.post(
        "/api/v1/auth/login", headers=headers, json={"username": "owner", "password": new}
    )
    assert signed_in.status_code == 200


def test_watch_is_queued_idempotent_and_projector_owned(harness: Harness) -> None:
    claim(harness)
    client = harness.client
    snapshot = client.get("/api/v1/snapshot").json()
    headers = {"Origin": ORIGIN, "Idempotency-Key": str(uuid4())}
    path = "/api/v1/nodes/fixture-base/watched"
    first = client.put(path, headers=headers, json={"watched": True})
    assert first.status_code == 202
    duplicate = client.put(path, headers=headers, json={"watched": True})
    assert duplicate.json()["work_id"] == first.json()["work_id"]
    assert duplicate.json()["duplicate"] is True
    assert client.put(path, headers=headers, json={"watched": False}).status_code == 409
    assert client.put(path, headers={"Origin": ORIGIN}, json={"watched": True}).status_code == 422
    assert (
        client.put(
            "/api/v1/nodes/" + "n" * 121 + "/watched", headers=headers, json={"watched": True}
        ).status_code
        == 422
    )
    assert client.get("/api/v1/snapshot").json()["cursor"] == snapshot["cursor"]
    assert not next(
        row for row in client.get("/api/v1/snapshot").json()["nodes"] if row["id"] == "fixture-base"
    )["watched"]
    with Projector(harness.database) as projector:
        assert projector.run_once() == 1
    after = client.get("/api/v1/snapshot").json()
    assert after["cursor"] != snapshot["cursor"]
    assert next(row for row in after["nodes"] if row["id"] == "fixture-base")["watched"]


def test_credentials_once_revocation_audit_and_no_internal_hashes(harness: Harness) -> None:
    current = claim(harness)
    headers = {"Origin": ORIGIN, "Idempotency-Key": str(uuid4())}
    body = {"name": "Synthetic reader", "scopes": ["observe:read"]}
    issued = harness.client.post("/api/v1/auth/credentials", headers=headers, json=body).json()
    repeated = harness.client.post("/api/v1/auth/credentials", headers=headers, json=body).json()
    assert issued["token"].startswith("ht_api_") and repeated["token"] is None
    assert issued["id"] == repeated["id"]
    assert (
        harness.client.post(
            "/api/v1/auth/credentials", headers=headers, json={**body, "name": "Changed"}
        ).status_code
        == 409
    )
    for path in ["credentials", "sessions", "audit"]:
        response = harness.client.get(
            f"/api/v1/auth/{path}",
            params={
                "since": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
                "until": (datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
            },
        )
        assert "token_hash" not in response.text and "password_hash" not in response.text
        assert issued["token"] not in response.text
    assert (
        harness.client.delete(
            f"/api/v1/auth/credentials/{issued['id']}", headers={"Origin": ORIGIN}
        ).status_code
        == 204
    )
    assert (
        harness.client.get(
            "/api/v1/snapshot", headers={"Authorization": f"Bearer {issued['token']}"}
        ).status_code
        == 401
    )
    assert (
        harness.client.delete(
            f"/api/v1/auth/sessions/{current['session_id']}", headers={"Origin": ORIGIN}
        ).status_code
        == 204
    )
    assert harness.client.get("/api/v1/auth/me").status_code == 401


def test_admin_credential_cannot_create_credentials_even_beside_an_owner_cookie(
    harness: Harness,
) -> None:
    claim(harness)
    issued = issue(harness, ["admin"])
    headers = {
        "Authorization": f"Bearer {issued['token']}",
        "Origin": ORIGIN,
        "Idempotency-Key": str(uuid4()),
    }
    path = "/api/v1/auth/credentials"
    denied = harness.client.post(
        path, headers=headers, json={"name": "Permanent", "scopes": ["admin"]}
    )
    assert denied.status_code == 403
    problem = denied.json()
    assert problem["code"] == "browser_session_required"
    assert "cannot create another one" in problem["detail"]
    assert "ht_api_" not in denied.text
    listed = harness.client.get(path, headers=headers)
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["items"]] == [issued["id"]]


def test_auth_lists_reject_invalid_cursor_keys(harness: Harness) -> None:
    claim(harness)
    invalid = [
        ["2026-12-23T00:00:00Z", "x" * 35 + "\x00"],
        ["0001-01-01T00:00:00+01:00", str(uuid4())],
    ]
    for values in invalid:
        cursor = base64.urlsafe_b64encode(json.dumps(values).encode()).decode()
        for resource in ("sessions", "credentials", "audit"):
            query = {"after": cursor}
            if resource == "audit":
                query.update(since="2026-12-23T00:00:00Z", until="2026-12-24T00:00:00Z")
            response = harness.client.get(f"/api/v1/auth/{resource}", params=query)
            assert (response.status_code, response.json()["code"]) == (422, "invalid_cursor")


def test_openapi_marks_every_api_route_with_access_policy(harness: Harness) -> None:
    schema = harness.app.openapi()
    public = {"/healthz", "/readyz", "/api/v1/setup/status", "/api/v1/setup", "/api/v1/auth/login"}
    for path, operations in schema["paths"].items():
        for operation in operations.values():
            if path in public:
                assert operation.get("x-public") is True
            else:
                assert operation.get("x-permission") in ALL_PERMISSIONS | {"authenticated"}
    assert harness.client.get("/openapi.json").status_code == 404
    assert harness.client.get("/docs").status_code == 404


def test_sse_resync_last_event_header_and_invalid_cursor(harness: Harness) -> None:
    claim(harness)
    client = harness.client
    future = f"{uuid4()}:0"
    response = client.get(
        "/api/v1/events", params={"after": "malformed"}, headers={"Last-Event-ID": future}
    )
    assert response.status_code == 200
    assert "event: resync" in response.text and "id:" not in response.text
    assert client.get("/api/v1/events", params={"after": "malformed"}).status_code == 422
    assert client.get("/api/v1/events").status_code == 422


def test_active_stream_revokes_without_notifications(harness: Harness) -> None:
    claim(harness)
    cookie = harness.client.cookies.get("ht_session")
    principal = harness.context.auth.authenticate(None, cookie)
    snapshot = harness.context.observations.snapshot()
    epoch = snapshot.cursor.rsplit(":", 1)[0]

    async def receive() -> Message:
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []}, receive)

    async def check() -> None:
        generator = stream(harness.context, principal, f"{epoch}:0", request)
        first = await anext(generator)
        assert "fixture.loaded" in first
        harness.context.auth.repository.revoke_session(principal.id, "test", datetime.now(UTC))
        second = await asyncio.wait_for(anext(generator), timeout=2)
        assert "session_expired" in second
        assert json.loads(second.split("data: ", 1)[1]) == {"code": "authentication_required"}
        with pytest.raises(StopAsyncIteration):
            await anext(generator)

    asyncio.run(check())


def test_all_protected_routes_enforce_declared_scope(harness: Harness) -> None:
    claim(harness)
    tokens = {
        scope: issue(harness, sorted(ALL_PERMISSIONS - {scope}))["token"]
        for scope in sorted(ALL_PERMISSIONS)
    }
    valid_id = str(uuid4())
    rename = {"source_id": "fixture-source", "revision": "f" * 64, "long_name": "Meadow Base"}
    timeout = {"source_id": "fixture-source", "revision": "f" * 64, "value": 60}
    setting = "/api/v1/nodes/{id}/management/settings/{setting}"
    bodies = {
        ("POST", setting + "/reads"): {"source_id": "fixture-source"},
        ("POST", setting + "/previews"): timeout,
        ("POST", setting + "/changes"): timeout,
        ("PUT", setting + "/enrollment"): {
            "revision": "test",
            "enabled": True,
        },
        ("POST", "/api/v1/nodes/{id}/management/reads"): {"source_id": "fixture-source"},
        ("POST", "/api/v1/nodes/{id}/management/previews"): rename,
        ("POST", "/api/v1/nodes/{id}/management/changes"): rename,
        ("PUT", "/api/v1/nodes/{node_id}/identity"): {
            "revision": 0,
            "public_key": "AQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE=",
        },
        ("POST", "/api/v1/auth/password"): {
            "current_password": "wrong-synthetic-passphrase",
            "new_password": "another-synthetic-passphrase",
        },
        ("POST", "/api/v1/identity-links"): {"members": ["fictional-a", "fictional-b"]},
        ("POST", "/api/v1/identity-links/{group_id}/unlink"): {"revision": 1},
        ("PUT", "/api/v1/commands/control"): {
            "revision": 0,
            "paused": True,
            "epoch": valid_id,
        },
        ("POST", "/api/v1/commands"): {
            "node_id": "fictional-a",
            "source_id": "fictional-radio",
            "operation": "traceroute",
            "epoch": valid_id,
        },
        ("POST", "/api/v1/alerts"): {"radios": "any", "event": "first_heard"},
        ("POST", "/api/v1/alerts/offer"): {"accept": True},
        ("POST", "/api/v1/rules"): {"definition": rule()},
        ("POST", "/api/v1/rules/validate"): {"definition": rule()},
        ("POST", "/api/v1/rules/preview"): {"definition": rule()},
        ("PUT", "/api/v1/rules/{rule_id}"): {"revision": 1, "definition": rule()},
        ("POST", "/api/v1/rules/{rule_id}/enable"): {"revision": 1},
        ("POST", "/api/v1/rules/{rule_id}/disable"): {"revision": 1},
        ("POST", "/api/v1/rules/{rule_id}/pause"): {"revision": 1},
        ("POST", "/api/v1/rules/{rule_id}/resume"): {"revision": 1},
        ("PUT", "/api/v1/rules/settings"): {
            "revision": 0,
            "automation_paused": True,
            "source_budget_ms": 1000,
            "network_budget_ms": 1000,
        },
        ("POST", "/api/v1/virtual-nodes"): {"name": "Fictional", "source_id": "missing"},
        ("PUT", "/api/v1/virtual-nodes/{node_id}"): {
            "name": "Fictional",
            "source_id": "missing",
            "can_send": True,
            "revision": 1,
        },
        ("PUT", "/api/v1/virtual-nodes/{node_id}/administration"): {
            "allowed": False,
            "revision": 1,
        },
        ("PATCH", "/api/v1/storage/policy"): {
            "revision": 1,
            "limit_bytes": 1000,
            "minimum_free_bytes": 0,
        },
        ("POST", "/api/v1/auth/credentials"): {"name": "Test", "scopes": ["observe:read"]},
        ("PUT", "/api/v1/nodes/{id}/management/enrollment"): {"revision": "test", "enabled": True},
        ("PUT", "/api/v1/nodes/{id}/watched"): {"watched": True},
        ("POST", "/api/v1/networks"): {"name": "Fictional mesh"},
        ("POST", "/api/v1/mqtt/sources"): {
            "name": "Fictional source",
            "network_id": "network-fictional",
            "hostname": "broker.invalid",
            "topics": ["fictional/2/e/+/+"],
        },
        ("PUT", "/api/v1/mqtt/sources/{id}"): {
            "name": "Fictional source",
            "network_id": "network-fictional",
            "hostname": "broker.invalid",
            "topics": ["fictional/2/e/+/+"],
            "revision": 1,
        },
        ("POST", "/api/v1/direct/sources"): {
            "name": "Fictional direct source",
            "network_id": "network-fictional",
            "transport": "tcp",
            "endpoint": "gateway.invalid",
            "expected_node_id": "!11223344",
        },
        ("PUT", "/api/v1/direct/sources/{id}"): {
            "name": "Fictional direct source",
            "network_id": "network-fictional",
            "transport": "tcp",
            "endpoint": "gateway.invalid",
            "expected_node_id": "!11223344",
            "revision": 1,
        },
        ("POST", "/api/v1/meshcore/sources"): {
            "name": "Fictional companion",
            "network_id": "network-fictional",
            "source_type": "companion",
            "transport": "tcp",
            "endpoint": "companion.invalid",
            "expected_public_key": "a1" * 32,
        },
        ("PUT", "/api/v1/meshcore/sources/{id}"): {
            "name": "Fictional companion",
            "network_id": "network-fictional",
            "source_type": "companion",
            "transport": "tcp",
            "endpoint": "companion.invalid",
            "expected_public_key": "a1" * 32,
            "revision": 1,
        },
        ("PUT", "/api/v1/networks/{id}/channels"): {"name": "Fictional", "key": "AQ=="},
        ("POST", "/api/v1/mqtt/sources/{id}/nodes"): {"native_id": "!11223344"},
        ("PUT", "/api/v1/nodes/{id}/position-override"): {"longitude": 1, "latitude": 1},
        ("POST", "/api/v1/conversations"): {
            "source_id": "fictional-radio",
            "node_id": "fictional-a",
        },
        ("POST", "/api/v1/conversations/{conversation_id}/messages"): {
            "source_id": "fictional-radio",
            "text": "Fictional",
            "epoch": valid_id,
        },
        ("POST", "/api/v1/messages/search"): {"query": "fictional"},
        ("PUT", "/api/v1/message-retention"): {"revision": 0, "days": 14},
        ("PUT", "/api/v1/conversations/read"): {"up_to_sequence": 1},
        ("PUT", "/api/v1/conversations/{conversation_id}/read"): {"sequence": 1},
        ("PUT", "/api/v1/conversations/{conversation_id}/storage"): {
            "revision": 0,
            "stores_text": True,
        },
        ("PUT", "/api/v1/message-policies/{network_id}"): {"revision": 0, "store_direct": False},
        ("POST", "/api/v1/decoding-jobs"): {
            "channel_id": "fictional-channel",
            "since": "2026-12-24T00:00:00Z",
            "until": "2026-12-25T00:00:00Z",
        },
        ("POST", "/api/v1/publications"): {"virtual_node_id": valid_id, "label": "ht-fictional"},
        ("PUT", "/api/v1/publications/{publication_id}"): {"revision": 1, "wanted": True},
        ("PUT", "/api/v1/integrations/tailscale"): {"revision": 0, "key": "tskey-api-fictional"},
        ("POST", "/api/v1/analysis/preview"): {"question": "Is the mesh healthy?"},
        ("POST", "/api/v1/analysis/runs"): {"preview_id": valid_id},
        ("PUT", "/api/v1/weather/settings"): {"revision": 0, "enabled": False},
        ("PUT", "/api/v1/updates/settings"): {
            "revision": 0,
            "check_enabled": False,
            "skipped_version": None,
        },
        ("POST", "/api/v1/updates/start"): {"version": "0.1.8"},
        ("PUT", "/api/v1/web-name"): {"revision": 0, "label": "bunnyui", "sign_in": True},
        ("POST", "/api/v1/weather/sites"): {"name": "Hill", "latitude": 1.5, "longitude": 2.5},
        ("PUT", "/api/v1/weather/sites/{site_id}"): {"name": "Hill", "revision": 1},
        ("POST", "/api/v1/weather/town-searches"): {"words": "Berlin"},
        ("PUT", "/api/v1/analysis/provider"): {
            "revision": 0,
            "enabled": False,
            "model": "anthropic/claude-sonnet-5.6",
            "run_limit": 1_000_000,
            "day_limit": 5_000_000,
            "month_limit": 25_000_000,
        },
        ("PUT", "/api/v1/analysis/provider/key"): {"revision": 0, "key": "sk-or-v1-fictional"},
        ("POST", "/api/v1/radio-setup/searches"): {"transport": "serial"},
        ("POST", "/api/v1/radio-setup/checks"): {"transport": "tcp", "endpoint": "radio.invalid"},
        ("PUT", "/api/v1/radio-setup/checks/{check_id}/code"): {"code": "123456"},
        ("PUT", "/api/v1/radio-setup/checks/{check_id}/connection"): {"name": "Fictional"},
        ("POST", "/api/v1/radio-setup/internet"): {"region": "EU_868"},
    }
    schema = harness.app.openapi()
    visited: set[tuple[str, str]] = set()
    expected = {
        (method.upper(), path)
        for path, operations in schema["paths"].items()
        for method, operation in operations.items()
        if operation.get("x-permission")
    }
    for route_path, operations in schema["paths"].items():
        for verb, operation in operations.items():
            method = verb.upper()
            scope = operation.get("x-permission")
            if scope is None:
                assert operation.get("x-public") is True
                continue
            path = (
                route_path.replace("{id}", "fixture-base" if "/nodes/" in route_path else valid_id)
                .replace("{node_id}", "fixture-base")
                .replace("{group_id}", valid_id)
                .replace("{command_id}", valid_id)
                .replace("{rule_id}", valid_id)
                .replace("{notice_id}", valid_id)
                .replace("{conversation_id}", valid_id)
                .replace("{message_id}", valid_id)
                .replace("{network_id}", valid_id)
                .replace("{job_id}", valid_id)
                .replace("{publication_id}", valid_id)
                .replace("{run_id}", valid_id)
                .replace("{site_id}", valid_id)
                .replace("{thread_id}", valid_id)
                .replace("{check_id}", valid_id)
                .replace("{key}", valid_id)
                .replace("{version}", "1")
                .replace("{kind}", "nodes")
            )
            body = bodies.get((method, route_path))
            if "requestBody" in operation:
                assert body is not None, "Add a valid body fixture for this new operation"
            denied = harness.client.request(
                method, path, json=body, headers={"Authorization": "Bearer invalid"}
            )
            assert denied.status_code == 401, (method, path, denied.text)
            if scope != "authenticated":
                for required in operation.get("x-required-permissions", [scope]):
                    assert required in tokens, "Add a credential missing this declared scope"
                    # Every other permission remains granted to expose mismatched dependencies.
                    result = harness.client.request(
                        method,
                        path,
                        json=body,
                        headers={"Authorization": f"Bearer {tokens[required]}"},
                    )
                    assert result.status_code == 403, (method, path, result.text)
                    assert result.json()["code"] == "permission_denied"
            visited.add((method, route_path))
    assert visited == expected
    assert ("GET", "/api/v1/snapshot") in visited
    assert ("POST", "/api/v1/auth/credentials") in visited


def test_bounded_access_pages_and_audit_time_range(harness: Harness) -> None:
    claim(harness)
    for _ in range(3):
        issue(harness, ["observe:read"])
    client = harness.client
    first = client.get("/api/v1/auth/credentials", params={"limit": 2}).json()
    second = client.get(
        "/api/v1/auth/credentials", params={"limit": 2, "after": first["next_cursor"]}
    ).json()
    assert len(first["items"]) == 2 and len(second["items"]) == 1
    assert second["next_cursor"] is None
    assert {row["id"] for row in first["items"]}.isdisjoint(row["id"] for row in second["items"])
    assert client.get("/api/v1/auth/credentials", params={"after": "bad"}).status_code == 422
    assert client.get("/api/v1/auth/sessions", params={"limit": 201}).status_code == 422
    assert client.get("/api/v1/auth/audit").status_code == 422
    now = datetime.now(UTC)
    assert (
        client.get(
            "/api/v1/auth/audit",
            params={
                "since": now.isoformat(),
                "until": (now - timedelta(days=1)).isoformat(),
            },
        ).status_code
        == 422
    )
    query = {"since": (now - timedelta(days=1)).isoformat(), "until": now.isoformat(), "limit": 2}
    audit = client.get("/api/v1/auth/audit", params=query).json()
    assert len(audit["items"]) == 2 and audit["next_cursor"]
    more = client.get("/api/v1/auth/audit", params={**query, "after": audit["next_cursor"]}).json()
    assert {row["id"] for row in audit["items"]}.isdisjoint(row["id"] for row in more["items"])


@pytest.mark.parametrize(
    "query",
    [
        "since=2026-12-22T00:00:00Z",
        "since=2026-12-22T00:00:00&until=2026-12-23T00:00:00Z",
        "since=2026-12-23T00:00:00Z&until=2026-12-22T00:00:00Z",
        "since=2026-10-01T00:00:00Z&until=2026-12-22T00:00:00Z",
        "source=a&source=b",
    ],
)
def test_workspace_rejects_invalid_ranges_and_ambiguous_selectors(
    harness: Harness, query: str
) -> None:
    claim(harness)
    assert harness.client.get("/api/v1/workspace?" + query).status_code == 422


def test_workspace_supported_contract_and_scoped_credentials(harness: Harness) -> None:
    claim(harness)
    token = issue(harness, ["observe:read"])["token"]
    harness.client.cookies.clear()
    result = harness.client.get("/api/v1/workspace", headers={"Authorization": "Bearer " + token})
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["statistics"]["logical_packets"] == 5
    assert body["reference_time"] == "2026-12-23T12:00:00Z"
    assert body["freshness_thresholds"]["reported_neighbor_seconds"] == 46800
    assert all("body" not in row and "payload" not in row for row in body["traffic"])
    assert body["cursor"] == harness.context.observations.snapshot().cursor
    schema = harness.app.openapi()
    assert (
        schema["paths"]["/api/v1/workspace"]["get"]["operationId"]
        == "workspace_api_v1_workspace_get"
    )


def test_basemap_policy_allows_only_the_explicit_provider(harness: Harness) -> None:
    response = harness.client.get("/api/v1/setup/status")
    policy = response.headers["content-security-policy"]
    directives = {
        values[0]: values[1:] for part in policy.split(";") if (values := part.strip().split())
    }
    assert directives["connect-src"] == ["'self'", "https://tiles.openfreemap.org"]
    assert directives["img-src"] == ["'self'", "data:", "https://tiles.openfreemap.org"]
    assert directives["worker-src"] == ["'self'"]
    assert directives["script-src"] == ["'self'"]
    assert directives["object-src"] == ["'none'"]


def test_workspace_query_budget_is_a_stable_problem(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bunnyui.storage import replay

    claim(harness)
    monkeypatch.setattr(replay, "MAX_QUERY_RECORDS", 3)
    response = harness.client.get("/api/v1/workspace")
    assert response.status_code == 422
    assert response.json()["code"] == "workspace_query_too_large"
    assert "Narrow the time range" in response.json()["detail"]
    assert "replay record budget" not in response.text


@pytest.mark.parametrize(
    "query",
    [
        "protcol=meshcore",
        "source=fixture-misspelled",
        "network=fixture-misspelled",
        "node=fixture-misspelled",
    ],
)
def test_workspace_unknown_selector_is_a_typed_problem(harness: Harness, query: str) -> None:
    claim(harness)
    response = harness.client.get("/api/v1/workspace?" + query)
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_workspace_filter"
    assert body["errors"][0]["field"] in {"query", "source", "network", "node"}
    assert "misspelled" not in response.text


@pytest.mark.parametrize("query", ["protocol=bogus", "connection=bogus", "evidence=bogus"])
def test_workspace_closed_selector_values_fail_clearly(harness: Harness, query: str) -> None:
    claim(harness)
    response = harness.client.get("/api/v1/workspace?" + query)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"
    assert "bogus" not in response.text


@pytest.mark.parametrize(
    "query",
    [
        "protocol=meshcore&source=fixture-meshtastic-radio",
        "source=fixture-mqtt&connection=serial",
        "connection=tcp",
        "evidence=traceroute&source=fixture-mqtt",
    ],
)
def test_workspace_valid_empty_filter_combination_remains_success(
    harness: Harness, query: str
) -> None:
    claim(harness)
    response = harness.client.get("/api/v1/workspace?" + query)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["statistics"]["logical_packets"] == body["statistics"]["receptions"] == 0
    assert body["nodes"] == body["traffic"] == body["links"] == []
