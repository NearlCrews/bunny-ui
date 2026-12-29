"""Identity HTTP permissions, reviewed mutations, and safe problem responses."""

import base64
from collections.abc import Iterator
from uuid import uuid4

import pytest
from bunnyui.api.app import create_app
from bunnyui.domain.auth import digest
from bunnyui.security.passwords import Argon2Passwords
from bunnyui.services.auth import AuthService
from bunnyui.services.identities import IdentityService
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.services.sources import SourceService
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.database import Database
from bunnyui.storage.identities import PostgresIdentityRepository
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.sources import PostgresSourceRepository
from fastapi.testclient import TestClient

from backend.tests.commands.test_identity_repository import GATEWAY, KEY_A, KEY_B, TARGET, observed

pytestmark = pytest.mark.integration
ORIGIN = "https://fixture.invalid"


@pytest.fixture
def client(database: Database) -> Iterator[TestClient]:
    observed(database)
    app = create_app(
        AuthService(PostgresAuthRepository(database), Argon2Passwords(), digest("synthetic-setup")),
        ObservationService(PostgresObservationRepository(database)),
        PluginLoader({}),
        public_origin=ORIGIN,
        identity_service=IdentityService(PostgresIdentityRepository(database)),
        source_service=SourceService(PostgresSourceRepository(database), None),
    )
    with TestClient(app, base_url=ORIGIN, raise_server_exceptions=False) as opened:
        result = opened.post(
            "/api/v1/setup",
            headers={"Origin": ORIGIN},
            json={
                "setup_token": "synthetic-setup",
                "username": "owner",
                "password": "synthetic-owner-passphrase",
            },
        )
        assert result.status_code == 200
        yield opened


def headers() -> dict[str, str]:
    return {"Origin": ORIGIN, "Idempotency-Key": str(uuid4())}


def credential(client: TestClient, scopes: list[str]) -> dict[str, str]:
    result = client.post(
        "/api/v1/auth/credentials",
        headers=headers(),
        json={"name": "Synthetic identity API", "scopes": scopes},
    )
    assert result.status_code == 201, result.text
    return {"Authorization": "Bearer " + result.json()["token"]}


def test_identity_read_and_mutation_permissions_are_independent(client: TestClient) -> None:
    observer = credential(client, ["observe:read"])
    admin = credential(client, ["admin"])
    path = f"/api/v1/nodes/{TARGET}/identity"
    assert client.get(path, headers=observer).status_code == 200
    assert client.get(path, headers=admin).status_code == 403
    body = {"revision": 1, "public_key": base64.b64encode(KEY_A).decode()}
    denied = client.put(path, headers={**observer, "Idempotency-Key": str(uuid4())}, json=body)
    assert denied.status_code == 403
    accepted = client.put(path, headers={**admin, "Idempotency-Key": str(uuid4())}, json=body)
    assert accepted.status_code == 200 and accepted.json()["trust"] == "operator_pinned"


def test_identity_and_node_data_agree_after_a_pin(client: TestClient) -> None:
    path = f"/api/v1/nodes/{TARGET}"
    before = client.get(path + "/data").json()
    assert before["identity_state"] == "unverified"
    assert "identity_claim_unverified" in before["notes"]
    body = {"revision": 1, "public_key": base64.b64encode(KEY_A).decode()}
    assert client.put(path + "/identity", headers=headers(), json=body).status_code == 200
    after = client.get(path + "/data").json()
    assert after["identity_state"] == client.get(path + "/identity").json()["trust"]
    assert after["identity_state"] == "operator_pinned"
    assert "identity_claim_unverified" not in after["notes"]


def test_cookie_mutation_requires_origin_and_exact_retry_preserves_result(
    client: TestClient,
) -> None:
    path = f"/api/v1/nodes/{TARGET}/identity"
    body = {"revision": 1, "public_key": base64.b64encode(KEY_A).decode()}
    request = headers()
    denied = client.put(path, headers={"Idempotency-Key": str(uuid4())}, json=body)
    assert denied.status_code == 403
    first = client.put(path, headers=request, json=body)
    repeated = client.put(path, headers=request, json=body)
    assert first.status_code == repeated.status_code == 200
    assert first.json() == repeated.json()
    changed = client.put(
        path,
        headers=request,
        json={**body, "public_key": base64.b64encode(KEY_B).decode()},
    )
    assert changed.status_code == 409 and changed.json()["code"] == "idempotency_conflict"


@pytest.mark.parametrize("value", ["A" * 44, base64.b64encode(bytes(32)).decode()])
def test_invalid_public_key_has_safe_validation_response(client: TestClient, value: str) -> None:
    result = client.put(
        f"/api/v1/nodes/{TARGET}/identity",
        headers=headers(),
        json={"revision": 1, "public_key": value},
    )
    assert result.status_code == 422
    assert value not in result.text


def test_revision_is_strict_and_missing_node_is_not_found(client: TestClient) -> None:
    body = {"revision": True, "public_key": base64.b64encode(KEY_A).decode()}
    result = client.put(f"/api/v1/nodes/{TARGET}/identity", headers=headers(), json=body)
    assert result.status_code == 422
    assert client.get("/api/v1/nodes/missing/identity").status_code == 404


def test_link_and_unlink_are_supported_api_mutations(client: TestClient) -> None:
    result = client.post(
        "/api/v1/identity-links",
        headers=headers(),
        json={"members": [TARGET, GATEWAY]},
    )
    assert result.status_code == 201, result.text
    group = result.json()
    response = client.get(f"/api/v1/nodes/{TARGET}/identity/links")
    assert response.status_code == 200 and response.json()["groups"] == [group]
    active = client.get(f"/api/v1/nodes/{TARGET}/identity/links?active=true")
    assert active.status_code == 200 and active.json()["groups"] == [group]
    assert client.get(f"/api/v1/nodes/{TARGET}/identity/links?active=false").json()["groups"] == []
    unlinked = client.post(
        f"/api/v1/identity-links/{group['id']}/unlink",
        headers=headers(),
        json={"revision": group["revision"]},
    )
    assert unlinked.status_code == 200 and not unlinked.json()["active"]


def test_history_pages_and_link_inputs_are_bounded(client: TestClient) -> None:
    base = f"/api/v1/nodes/{TARGET}/identity"
    assert client.get(base + "/history?limit=101").status_code == 422
    assert client.get(base + "/links?after=not-a-cursor").status_code == 422
    result = client.post(
        "/api/v1/identity-links",
        headers=headers(),
        json={"members": [TARGET, TARGET]},
    )
    assert result.status_code == 422


def test_link_candidates_are_readable_scoped_bounded_and_reject_ignored_parameters(
    client: TestClient,
) -> None:
    path = f"/api/v1/nodes/{TARGET}/identity/link-candidates"
    observer = credential(client, ["observe:read"])
    admin = credential(client, ["admin"])
    result = client.get(path, headers=observer, params={"search": "!87654321"})
    assert result.status_code == 200, result.text
    assert result.json()["candidates"][0]["node_id"] == GATEWAY
    assert result.json()["candidates"][0]["native_id"] == "!87654321"
    assert result.json()["candidates"][0]["name"]
    assert client.get(path, headers=admin).status_code == 403
    for suffix in (
        "?limit=101",
        "?limit=0",
        "?search=a&search=b",
        "?network=other-network",
        "?search=" + "x" * 121,
    ):
        assert client.get(path + suffix, headers=observer).status_code == 422
    assert client.get("/api/v1/nodes/missing/identity/link-candidates").status_code == 404
