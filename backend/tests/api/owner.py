"""An application with one signed-in owner, and credentials with chosen permissions."""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from bunnyui.api.app import create_app
from bunnyui.domain.auth import digest
from bunnyui.security.passwords import Argon2Passwords
from bunnyui.services.auth import AuthService
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.database import Database
from bunnyui.storage.observations import PostgresObservationRepository
from fastapi.testclient import TestClient

ORIGIN = "https://bunny.invalid"
PASSWORD = "synthetic-owner-passphrase"


@dataclass
class OwnerApi:
    client: TestClient

    def call(
        self,
        method: str,
        path: str,
        value: Any = None,
        headers: dict[str, str] | None = None,
        *,
        key: str | None = None,
    ) -> Any:
        """Call a route as the owner, or with only the given credential."""
        # A separate cookie jar for a credential, so that the owner's session adds nothing.
        client = TestClient(self.client.app, base_url=ORIGIN) if headers else self.client
        return client.request(
            method,
            f"/api/v1{path}",
            headers={
                **(headers or {"Origin": ORIGIN}),
                "Idempotency-Key": key or str(uuid4()),
            },
            json=value,
        )

    def credential(self, *scopes: str) -> dict[str, str]:
        value = {"name": "Fictional client", "scopes": list(scopes)}
        response = self.call("POST", "/auth/credentials", value)
        assert response.status_code == 201, response.text
        return {"Authorization": "Bearer " + response.json()["token"]}

    def second_session(self) -> OwnerApi:
        """Sign the same owner in on another device."""
        client = TestClient(self.client.app, base_url=ORIGIN)
        response = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": PASSWORD},
        )
        assert response.status_code == 200, response.text
        return OwnerApi(client)


@contextmanager
def owner_client(database: Database, **services: Any) -> Generator[TestClient]:
    app = create_app(
        AuthService(PostgresAuthRepository(database), Argon2Passwords(), digest("synthetic-setup")),
        ObservationService(PostgresObservationRepository(database)),
        PluginLoader({}),
        public_origin=ORIGIN,
        **services,
    )
    with TestClient(app, base_url=ORIGIN, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/v1/setup",
            headers={"Origin": ORIGIN},
            json={
                "setup_token": "synthetic-setup",
                "username": "owner",
                "password": PASSWORD,
            },
        )
        assert response.status_code == 200
        yield client
