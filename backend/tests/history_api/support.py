"""An HTTP client over the real history services, with fictional evidence and page helpers."""

import base64
import json
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import uuid4

from bunnyui.api.app import create_app
from bunnyui.domain.auth import digest
from bunnyui.security.passwords import Argon2Passwords
from bunnyui.services.analytics import AnalyticsService
from bunnyui.services.auth import AuthService
from bunnyui.services.fleet import FleetService
from bunnyui.services.history import HistoryService
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.services.workspace_pages import WorkspacePageService
from bunnyui.storage.analytics import PostgresAnalyticsRepository
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.database import Database
from bunnyui.storage.fleet import PostgresFleetRepository
from bunnyui.storage.history import PostgresHistoryRepository
from bunnyui.storage.models import NodeProjection, RuntimeState, SourceProjection
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui.storage.workspace_pages import PostgresWorkspacePageRepository
from bunnyui_fixture import fixture_batch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.tests.retention.support import NETWORK, SOURCE

ORIGIN = "https://fixture.invalid"
SETUP = "synthetic-setup-token"
MAX_PAGES = 100


@dataclass
class Harness:
    """A signed-in owner's client. Pass credential headers to act as an API client."""

    client: TestClient
    app: FastAPI
    database: Database

    def get(self, path: str, authentication: dict[str, str] | None = None, /, **params: Any) -> Any:
        # Keep test authentication separate from the public query selectors.
        headers = params.pop("headers", authentication or {})
        # An empty mapping could replace a query string that the path already has.
        return self.client.get("/api/v1" + path, params=params or None, headers=headers)

    def read(self, path: str, **params: Any) -> dict[str, Any]:
        response = self.get(path, **params)
        assert response.status_code == 200, response.text
        return response.json()

    def credential(self, *scopes: str) -> dict[str, str]:
        response = self.client.post(
            "/api/v1/auth/credentials",
            headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
            json={"name": "Synthetic API client", "scopes": list(scopes)},
        )
        assert response.status_code == 201, response.text
        return {"Authorization": f"Bearer {response.json()['token']}"}


@contextmanager
def open_harness(database: Database, **services: Any) -> Generator[Harness]:
    app = create_app(
        AuthService(PostgresAuthRepository(database), Argon2Passwords(), digest(SETUP)),
        ObservationService(PostgresObservationRepository(database)),
        PluginLoader({}),
        public_origin=ORIGIN,
        ready=database.schema_ready,
        fleet_service=FleetService(PostgresFleetRepository(database)),
        history_service=HistoryService(PostgresHistoryRepository(database)),
        workspace_page_service=WorkspacePageService(PostgresWorkspacePageRepository(database)),
        analytics_service=AnalyticsService(PostgresAnalyticsRepository(database)),
        **services,
    )
    with TestClient(app, base_url=ORIGIN, raise_server_exceptions=False) as client:
        claimed = client.post(
            "/api/v1/setup",
            headers={"Origin": ORIGIN},
            json={
                "setup_token": SETUP,
                "username": "owner",
                "password": "synthetic-test-passphrase",
            },
        )
        assert claimed.status_code == 200, claimed.text
        yield Harness(client, app, database)


def install_fixture(database: Database) -> None:
    PostgresObservationRepository(database).submit_fixture(fixture_batch(), "history-api")
    with Projector(database) as projector:
        assert projector.run_once() == 1


def expect_problem(response: Any, status: int, code: str) -> None:
    assert (response.status_code, response.json()["code"]) == (status, code), response.text


# Evidence


def source_row(id: str = SOURCE) -> SourceProjection:
    return SourceProjection(
        id=id, name=id, protocol="meshtastic", state="unknown", capabilities=["observe"]
    )


def node_row(id: str, name: str | None = None, network_id: str = NETWORK) -> NodeProjection:
    """Describe a node of SOURCE. Store that source in an earlier transaction."""
    return NodeProjection(
        id=id,
        name=name or id,
        protocol="meshtastic",
        network_id=network_id,
        source_id=SOURCE,
        watched=False,
    )


# Pages


@dataclass(frozen=True)
class Traversal:
    items: list[Any]
    pages: list[dict[str, Any]]


def traverse(harness: Harness, path: str, limit: int, **params: Any) -> Traversal:
    """Follow every cursor, and require each page to describe the same complete list."""
    pages: list[dict[str, Any]] = []
    position: dict[str, str] = {}
    while True:
        page = harness.read(path, limit=limit, **params, **position)
        pages.append(page)
        assert len(pages) <= MAX_PAGES
        assert page["changed_since_start"] is False
        assert (page["cursor"], page["range"]) == (pages[0]["cursor"], pages[0]["range"])
        if page["next_cursor"] is None:
            assert len(page["items"]) <= limit
            break
        # A short page before the end would hide a record that the next page skips.
        assert len(page["items"]) == limit
        position = {"page_cursor": page["next_cursor"]}
    items = [item for page in pages for item in page["items"]]
    if "total" in pages[0]:
        assert {page["total"] for page in pages} == {len(items)}
    return Traversal(items, pages)


def pack(data: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def forge(token: str, position: int, value: object) -> str:
    """Replace one field of a token: version, kind, cursor, digest, range, or key."""
    data = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    data[position] = value
    return pack(data)


def token_field(token: str, position: int) -> Any:
    return json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))[position]


# Stored state


def advance_cursor(database: Database) -> None:
    with database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.sequence += 1


def restore_epoch(database: Database) -> None:
    with Projector(database) as projector:
        projector.reset_epoch()


def audits(database: Database, action: str) -> list[tuple[str, str, str]]:
    """Return the actor, target, and result of each entry, oldest first."""
    with database.session() as session:
        rows = session.scalars(
            select(AuditRow).where(AuditRow.action == action).order_by(AuditRow.occurred_at)
        )
        return [(row.actor_id, row.target_id, row.result) for row in rows]


def utc(value: datetime) -> str:
    return value.isoformat()


def without_marker(token: str) -> str:
    """Rebuild a pre-revision cursor for the same traversal position."""
    fields = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    assert (fields[0], len(fields)) == (2, 7)
    return pack([1, *fields[1:6]])
