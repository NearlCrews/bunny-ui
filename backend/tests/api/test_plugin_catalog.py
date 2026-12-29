"""Plugin catalog HTTP contract, access enforcement, and published provider schemas."""

from dataclasses import fields
from typing import Any, cast

from bunnyui.api.app import create_app
from bunnyui.domain.auth import ALL_PERMISSIONS, AuthError, Principal
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.sources import MqttSettings
from bunnyui.runtime.source_providers import default_source_providers
from bunnyui.services.auth import AuthService
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import EMPTY_CONFIGURATION_SCHEMA, PluginLoader
from bunnyui_fixture import FixtureAdapter
from fastapi.testclient import TestClient

ORIGIN = "https://plugins-fixture.invalid"
SECRET_FIELDS = frozenset(
    {
        "credentials",
        "username",
        "password",
        "channels",
        "channel_keys",
        "key",
        "psk",
        "secret",
        "revision",
    }
)


class StubAuth:
    def __init__(self, tokens: dict[str, Principal]) -> None:
        self._tokens = tokens

    def authenticate(self, authorization: str | None, cookie: str | None) -> Principal:
        del cookie
        if authorization is None or not authorization.startswith("Bearer "):
            raise AuthError("authentication_required")
        principal = self._tokens.get(authorization.removeprefix("Bearer "))
        if principal is None:
            raise AuthError("authentication_required")
        return principal


def _client(*, fixture_mode: bool) -> TestClient:
    tokens = {
        "reader": Principal("cred-reader", "credential", "owner", frozenset({"observe:read"})),
        "admin-only": Principal("cred-admin", "credential", "owner", frozenset({"admin"})),
    }
    plugins = PluginLoader({"bunnyui.fixture": FixtureAdapter})
    if fixture_mode:
        plugins.load(["bunnyui.fixture"], ALL_PERMISSIONS)
    for manifest in default_source_providers().manifests():
        plugins.register_provider(manifest, ALL_PERMISSIONS)
    app = create_app(
        cast(AuthService, StubAuth(tokens)),
        cast(ObservationService, None),
        plugins,
        public_origin=ORIGIN,
    )
    return TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)


def test_plugins_catalog_enforces_authentication_and_observe_permission() -> None:
    with _client(fixture_mode=True) as client:
        unauthenticated = client.get("/api/v1/plugins")
        assert unauthenticated.status_code == 401
        assert unauthenticated.headers["content-type"].startswith("application/problem+json")

        denied = client.get("/api/v1/plugins", headers={"Authorization": "Bearer admin-only"})
        assert denied.status_code == 403
        assert denied.json()["code"] == "permission_denied"


def test_plugins_catalog_exposes_distinct_fixture_and_configured_provider_contracts() -> None:
    with _client(fixture_mode=True) as client:
        response = client.get("/api/v1/plugins", headers={"Authorization": "Bearer reader"})
        assert response.status_code == 200, response.text
        items: list[dict[str, Any]] = response.json()["items"]
        by_id = {item["id"]: item for item in items}

        assert set(by_id) == {
            "bunnyui.fixture",
            "bunnyui.meshtastic_mqtt",
            "bunnyui.meshtastic_direct",
            "bunnyui.meshcore",
        }

        fixture = by_id["bunnyui.fixture"]
        assert fixture["contract_version"] == 1
        assert fixture["capabilities"] == ["observe"]
        assert fixture["required_permissions"] == ["observe:read"]
        assert fixture["lifecycle"] == ["start", "collect", "stop"]
        assert fixture["configuration_schema"] == EMPTY_CONFIGURATION_SCHEMA

        mqtt = by_id["bunnyui.meshtastic_mqtt"]
        assert mqtt["contract_version"] == 1
        assert mqtt["capabilities"] == ["observe", "validate_connection"]
        assert mqtt["required_permissions"] == ["observe:read"]
        assert mqtt["lifecycle"] == ["run"]
        mqtt_schema = mqtt["configuration_schema"]
        assert mqtt_schema["type"] == "object"
        assert mqtt_schema["additionalProperties"] is False
        assert set(mqtt_schema["properties"]) == {item.name for item in fields(MqttSettings)}
        assert set(mqtt_schema["properties"]).isdisjoint(SECRET_FIELDS)

        direct = by_id["bunnyui.meshtastic_direct"]
        assert direct["contract_version"] == 1
        assert direct["capabilities"] == ["diagnostics", "observe"]
        assert direct["required_permissions"] == ["observe:read", "radio:command"]
        assert direct["lifecycle"] == ["run"]
        direct_schema = direct["configuration_schema"]
        assert direct_schema["type"] == "object"
        assert direct_schema["additionalProperties"] is False
        assert set(direct_schema["properties"]) == {item.name for item in fields(DirectSettings)}
        assert set(direct_schema["properties"]).isdisjoint(SECRET_FIELDS)

        meshcore = by_id["bunnyui.meshcore"]
        assert meshcore["contract_version"] == 1
        assert meshcore["capabilities"] == ["observe"]
        assert meshcore["required_permissions"] == ["observe:read"]
        assert meshcore["lifecycle"] == ["run"]
        meshcore_schema = meshcore["configuration_schema"]
        assert meshcore_schema["type"] == "object"
        assert meshcore_schema["additionalProperties"] is False
        assert set(meshcore_schema["properties"]) == {
            item.name for item in fields(MeshCoreSettings)
        }
        assert set(meshcore_schema["properties"]).isdisjoint(SECRET_FIELDS)


def test_plugins_catalog_omits_fixture_adapter_outside_fixture_mode() -> None:
    with _client(fixture_mode=False) as client:
        response = client.get("/api/v1/plugins", headers={"Authorization": "Bearer reader"})
        assert response.status_code == 200, response.text
        ids = [item["id"] for item in response.json()["items"]]
        assert ids == ["bunnyui.meshtastic_mqtt", "bunnyui.meshtastic_direct", "bunnyui.meshcore"]
