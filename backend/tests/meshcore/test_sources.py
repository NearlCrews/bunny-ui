"""MeshCore source administration, network protocols, and projected coverage."""

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.api.app import create_app
from bunnyui.domain.auth import digest
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import SourceHealth
from bunnyui.security.passwords import Argon2Passwords
from bunnyui.services.auth import AuthService
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.services.sources import SourceService
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState, SourceProjection
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.source_tables import RequestRow, SourceConfigurationRow, SourceCoverageRow
from bunnyui.storage.sources import PostgresSourceRepository
from fastapi.testclient import TestClient
from sqlalchemy import select

pytestmark = pytest.mark.integration
ORIGIN = "https://meshcore-fixture.invalid"
KEY, OTHER_KEY = "a1" * 32, "b2" * 32
BLE, SERIAL = "AA:BB:CC:DD:EE:01", "/dev/fictional-radio"


@dataclass
class Harness:
    client: TestClient
    database: Database

    def send(self, method: str, path: str, body: object = None, key: str | None = None) -> Any:
        return self.client.request(
            method,
            "/api/v1" + path,
            json=body,
            headers={"Origin": ORIGIN, "Idempotency-Key": key or str(uuid4())},
        )

    def request(self, method: str, path: str, body: object = None, key: str | None = None) -> Any:
        response = self.send(method, path, body, key)
        assert response.status_code < 300, response.text
        return response.json()

    def rejected(self, method: str, path: str, body: object, key: str | None = None) -> Any:
        response = self.send(method, path, body, key)
        assert response.status_code >= 400, response.text
        return response.status_code, response.json()["code"]

    def network(self, protocol: str) -> str:
        body = {"name": f"Fictional {protocol} mesh", "protocol": protocol}
        return self.request("POST", "/networks", body)["id"]

    def fixture_mode(self, enabled: bool) -> None:
        with self.database.session() as session:
            state = session.get(RuntimeState, 1)
            assert state is not None
            state.fixture_mode = enabled

    def project(self) -> None:
        with Projector(self.database) as projector:
            while projector.run_once():
                pass


@pytest.fixture
def harness(database: Database) -> Iterator[Harness]:
    app = create_app(
        AuthService(PostgresAuthRepository(database), Argon2Passwords(), digest("fixture-setup")),
        ObservationService(PostgresObservationRepository(database)),
        PluginLoader({}),
        public_origin=ORIGIN,
        ready=database.schema_ready,
        source_service=SourceService(PostgresSourceRepository(database), None),
    )
    with TestClient(app, base_url=ORIGIN) as client:
        claimed = client.post(
            "/api/v1/setup",
            headers={"Origin": ORIGIN},
            json={
                "setup_token": "fixture-setup",
                "username": "owner",
                "password": "fictional-owner-password",
            },
        )
        assert claimed.status_code == 200
        result = Harness(client, database)
        result.fixture_mode(False)
        yield result


def meshcore(network: str, **changes: Any) -> dict[str, Any]:
    return {
        "name": "Fictional companion",
        "network_id": network,
        "source_type": "companion",
        "transport": "tcp",
        "endpoint": "gateway.invalid",
        "expected_public_key": KEY,
        **changes,
    }


def direct(network: str, **changes: Any) -> dict[str, Any]:
    return {
        "name": "Fictional direct radio",
        "network_id": network,
        "transport": "tcp",
        "endpoint": "gateway.invalid",
        "expected_node_id": "!11223344",
        **changes,
    }


def test_network_protocol_defaults_and_old_request_receipts_are_unchanged(
    harness: Harness,
) -> None:
    key, name = str(uuid4()), "Fictional mesh"
    default = harness.request("POST", "/networks", {"name": name}, key)
    assert default["protocol"] == "meshtastic"
    explicit = {"name": name, "protocol": "meshtastic"}
    assert harness.request("POST", "/networks", explicit, key) == default
    with harness.database.session() as session:
        (stored,) = session.scalars(select(RequestRow.fingerprint))
    # Receipts from releases without a protocol choice must still match their retries.
    assert stored == hashlib.sha256(json.dumps(["network.create", name]).encode()).hexdigest()

    other = {"name": name, "protocol": "meshcore"}
    assert harness.rejected("POST", "/networks", other, key) == (409, "idempotency_conflict")
    created = harness.request("POST", "/networks", other)
    assert created["protocol"] == "meshcore" and created["id"] != default["id"]
    listed = {item["id"]: item["protocol"] for item in harness.request("GET", "/networks")}
    assert listed == {default["id"]: "meshtastic", created["id"]: "meshcore"}
    assert harness.rejected("POST", "/networks", {"name": name, "protocol": "other"})[0] == 422


def test_create_retry_revision_and_kind_checks_match_direct_sources(harness: Harness) -> None:
    network, key = harness.network("meshcore"), str(uuid4())
    body = meshcore(network, expected_public_key=KEY.upper())
    assert harness.rejected("POST", "/meshcore/sources", {**body, "revision": 1}) == (
        422,
        "invalid_revision",
    )
    created = harness.request("POST", "/meshcore/sources", body, key)
    assert created["revision"] == 1 and created["work_id"]
    assert harness.request("POST", "/meshcore/sources", body, key) == created
    assert harness.rejected("POST", "/meshcore/sources", {**body, "name": "Changed"}, key) == (
        409,
        "idempotency_conflict",
    )

    path = f"/meshcore/sources/{created['id']}"
    changed = {**body, "source_type": "repeater_status", "name": "Fictional repeater"}
    assert harness.rejected("PUT", path, changed) == (422, "revision_required")
    assert harness.request("PUT", path, {**changed, "revision": 1})["revision"] == 2
    assert harness.rejected("PUT", path, {**changed, "revision": 1}) == (409, "revision_conflict")
    assert harness.rejected("PUT", "/meshcore/sources/absent", {**body, "revision": 1}) == (
        404,
        "source_not_found",
    )
    # A source keeps its kind. Another kind's route cannot reach it.
    wrong_kind = {**direct(harness.network("meshtastic")), "revision": 2}
    assert harness.rejected("PUT", f"/direct/sources/{created['id']}", wrong_kind) == (
        404,
        "source_not_found",
    )
    assert harness.request("GET", "/direct/sources") == []
    (listed,) = harness.request("GET", "/meshcore/sources")
    assert listed["id"] == created["id"] and listed["revision"] == 2
    assert listed["settings"]["expected_public_key"] == KEY
    assert listed["capabilities"] == ["observe", "local_status"]
    assert listed["health"]["state"] == "disabled"
    with harness.database.session() as session:
        actions = session.scalars(
            select(AuditRow.action).where(AuditRow.target_id == created["id"])
        ).all()
    assert actions == ["meshcore.source.save"] * 2
    # A connection check would open the radio's only client session.
    assert harness.rejected("POST", f"/mqtt/sources/{created['id']}/checks", None) == (
        404,
        "source_not_found",
    )


@pytest.mark.parametrize("protocol", ["meshtastic", "meshcore"])
def test_radio_numbers_reject_json_booleans_and_keep_valid_numbers(
    harness: Harness, protocol: str
) -> None:
    network = harness.network(protocol)
    path = "/direct/sources" if protocol == "meshtastic" else "/meshcore/sources"
    body = direct(network) if protocol == "meshtastic" else meshcore(network)
    invalid = (422, "invalid_request")
    for name in (
        "port",
        "baudrate",
        "ingress_per_second",
        "operation_timeout_seconds",
        "handshake_timeout_seconds",
        "revision",
    ):
        for value in (True, False):
            assert harness.rejected("POST", path, {**body, name: value}) == invalid
    assert harness.request("GET", path) == []

    numbers = {
        "port": 1,
        "baudrate": 57600,
        "ingress_per_second": 1,
        "operation_timeout_seconds": 20,
        "handshake_timeout_seconds": 45.5,
    }
    saved = harness.request("POST", path, {**body, **numbers})
    (listed,) = harness.request("GET", path)
    assert numbers.items() <= listed["settings"].items()
    # A boolean must not stand in for the current revision, which is 1.
    update = {**body, **numbers, "name": "Renamed"}
    assert harness.rejected("PUT", f"{path}/{saved['id']}", {**update, "revision": True}) == invalid
    renamed = harness.request("PUT", f"{path}/{saved['id']}", {**update, "revision": 1})
    assert renamed["revision"] == 2


@pytest.mark.parametrize("protocol", ["meshtastic", "meshcore"])
def test_ambiguous_paths_and_unprintable_text_are_refused_before_storage(
    harness: Harness, protocol: str
) -> None:
    network = harness.network(protocol)
    path = "/direct/sources" if protocol == "meshtastic" else "/meshcore/sources"
    body = direct(network) if protocol == "meshtastic" else meshcore(network)
    body["transport"] = "serial"
    for endpoint in (
        "/dev/",
        "/dev//fictional",
        "/dev/./fictional",
        "/dev/serial/../fictional",
        "/dev/fictional\x00",
        "/dev/fictional\x7f",
    ):
        assert harness.rejected("POST", path, {**body, "endpoint": endpoint}) == (
            422,
            "invalid_radio_endpoint",
        )
    body["endpoint"] = "/dev/serial/by-id/fictional-radio"
    for name in ("Fictional\x00", "Fictional\x7f"):
        assert harness.rejected("POST", path, {**body, "name": name}) == (
            422,
            "invalid_source_name",
        )
    assert harness.rejected("POST", path, {**body, "name": " " * 120 + "a"})[0] == 422
    harness.request("POST", path, body)
    (listed,) = harness.request("GET", path)
    assert listed["settings"]["endpoint"] == body["endpoint"]


def test_listed_capabilities_follow_the_configured_mode(harness: Harness) -> None:
    network = harness.network("meshcore")
    expected = {
        "companion": ["observe", "traffic", "signal", "contacts"],
        "repeater_log": ["observe", "traffic", "local_status"],
        "repeater_status": ["observe", "local_status"],
    }
    for source_type in expected:
        harness.request("POST", "/meshcore/sources", meshcore(network, source_type=source_type))
    listed = harness.request("GET", "/meshcore/sources")
    assert {item["settings"]["source_type"]: item["capabilities"] for item in listed} == expected
    # Capabilities are computed. They are neither saved settings nor accepted input.
    assert all("capabilities" not in item["settings"] for item in listed)
    claimed = meshcore(network, capabilities=["transmit"])
    assert harness.rejected("POST", "/meshcore/sources", claimed) == (422, "invalid_request")


def test_every_source_and_channel_requires_a_network_of_its_own_protocol(
    harness: Harness,
) -> None:
    meshtastic, other = harness.network("meshtastic"), harness.network("meshcore")
    mqtt = {
        "name": "Fictional subscription",
        "network_id": other,
        "hostname": "broker.invalid",
        "topics": ["fictional/2/e/+/+"],
    }
    mismatch = (422, "network_protocol_mismatch")
    assert harness.rejected("POST", "/meshcore/sources", meshcore(meshtastic)) == mismatch
    assert harness.rejected("POST", "/direct/sources", direct(other)) == mismatch
    assert harness.rejected("POST", "/mqtt/sources", mqtt) == mismatch
    assert harness.rejected("POST", "/meshcore/sources", meshcore("network-absent")) == (
        404,
        "network_not_found",
    )
    with harness.database.session() as session:
        assert session.scalars(select(SourceConfigurationRow)).all() == []


def test_fixture_profile_refuses_only_an_enabled_source(harness: Harness) -> None:
    network = harness.network("meshcore")
    harness.fixture_mode(True)
    assert harness.rejected("POST", "/meshcore/sources", meshcore(network, enabled=True)) == (
        409,
        "fixture_source_active",
    )
    harness.request("POST", "/meshcore/sources", meshcore(network))


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ({"transport": "ble", "endpoint": BLE}, {"transport": "ble", "endpoint": BLE.lower()}),
        (
            {"transport": "serial", "endpoint": SERIAL},
            {"transport": "serial", "endpoint": SERIAL, "baudrate": 57600},
        ),
        ({"port": 5000}, {"endpoint": "GATEWAY.invalid", "port": 5000}),
    ],
)
def test_one_physical_endpoint_has_one_enabled_owner_across_protocols(
    harness: Harness, first: dict[str, Any], second: dict[str, Any]
) -> None:
    radio = harness.network("meshtastic")
    mesh = harness.network("meshcore")
    conflict = (409, "radio_ownership_conflict")
    owner = direct(radio, **first, enabled=True)
    saved = harness.request("POST", "/direct/sources", owner)
    contender = meshcore(mesh, **second)
    assert harness.rejected("POST", "/meshcore/sources", {**contender, "enabled": True}) == conflict
    # A disabled source owns nothing, so it can be prepared and enabled later.
    waiting = harness.request("POST", "/meshcore/sources", contender)
    path = f"/meshcore/sources/{waiting['id']}"
    enabled = {**contender, "enabled": True, "revision": 1}
    assert harness.rejected("PUT", path, enabled) == conflict
    released = {**owner, "enabled": False, "revision": 1}
    harness.request("PUT", f"/direct/sources/{saved['id']}", released)
    assert harness.request("PUT", path, enabled)["revision"] == 2
    # The same rule protects a MeshCore owner from a direct source.
    returning = {**owner, "revision": 2}
    assert harness.rejected("PUT", f"/direct/sources/{saved['id']}", returning) == conflict


def test_one_public_key_has_one_owner_but_gateway_ports_stay_distinct(harness: Harness) -> None:
    network = harness.network("meshcore")
    harness.request("POST", "/meshcore/sources", meshcore(network, enabled=True))
    same_key = meshcore(
        network, endpoint="other.invalid", expected_public_key=KEY.upper(), enabled=True
    )
    same_port = meshcore(network, expected_public_key=OTHER_KEY, enabled=True)
    for body in (same_key, same_port):
        assert harness.rejected("POST", "/meshcore/sources", body) == (
            409,
            "radio_ownership_conflict",
        )
    harness.request("POST", "/meshcore/sources", {**same_port, "port": 5001})
    # A Meshtastic radio can use another port of the same gateway.
    radio = direct(harness.network("meshtastic"), enabled=True)
    harness.request("POST", "/direct/sources", radio)


@pytest.mark.parametrize(
    ("source_type", "code", "coverage", "wording"),
    [
        ("companion", None, "connected", "RF coverage is unknown"),
        ("repeater_log", None, "connected", "RF coverage is unknown"),
        ("repeater_log", "packet_log_unobserved", "limited", "no packet log line"),
        ("repeater_status", "status_only", "limited", "does not collect packet traffic"),
        ("repeater_status", None, "limited", "does not collect packet traffic"),
    ],
)
def test_verified_session_is_not_reported_as_traffic_coverage(
    harness: Harness, source_type: str, code: str | None, coverage: str, wording: str
) -> None:
    network = harness.network("meshcore")
    body = meshcore(network, source_type=source_type, enabled=True)
    saved = harness.request("POST", "/meshcore/sources", body)
    harness.project()
    repository = SourceRuntimeRepository(harness.database)
    source = repository.start_generation(saved["id"], 1)
    assert isinstance(source.settings, MeshCoreSettings)
    verified = SourceHealth(
        state="connected",
        code=code,
        transport="tcp",
        radio_node_id="meshcore:" + KEY,
        radio_firmware="1.19.0",
        radio_verified_at=utc_now(),
    )
    assert repository.health(source, verified)
    harness.project()
    with harness.database.session() as session:
        projection = session.get(SourceProjection, source.id)
        assert projection is not None and projection.protocol == "meshcore"
        assert projection.capabilities == list(source.settings.capabilities)
        latest = session.scalars(
            select(SourceCoverageRow)
            .where(SourceCoverageRow.source_id == source.id)
            .order_by(SourceCoverageRow.since.desc())
        ).first()
        assert latest is not None and latest.state == coverage and wording in latest.note
    (listed,) = harness.request("GET", "/meshcore/sources")
    assert listed["health"]["state"] == "connected" and listed["health"]["code"] == code
    assert listed["health"]["radio_node_id"] == "meshcore:" + KEY


def test_failure_after_verification_marks_attribution_uncertain_and_keeps_identity(
    harness: Harness,
) -> None:
    body = meshcore(harness.network("meshcore"), enabled=True)
    saved = harness.request("POST", "/meshcore/sources", body)
    repository = SourceRuntimeRepository(harness.database)
    source = repository.start_generation(saved["id"], 1)
    verified_at = utc_now()
    identity = "meshcore:" + KEY
    assert repository.health(
        source,
        SourceHealth(state="connected", radio_node_id=identity, radio_verified_at=verified_at),
    )
    assert repository.health(
        source,
        SourceHealth(
            state="upstream_unavailable",
            code="radio_probe_timeout",
            radio_verified_at=verified_at,
            failure_detected_at=utc_now(),
        ),
    )
    harness.project()
    with harness.database.session() as session:
        rows = session.scalars(
            select(SourceCoverageRow).where(SourceCoverageRow.source_id == source.id)
        ).all()
    uncertain = [row for row in rows if row.kind == "uncertainty"]
    assert len(uncertain) == 1 and uncertain[0].since == verified_at
    (listed,) = harness.request("GET", "/meshcore/sources")
    assert listed["health"]["code"] == "radio_probe_timeout"
    assert listed["health"]["radio_node_id"] == identity


def test_routes_are_limited_to_administrators(harness: Harness) -> None:
    issued = harness.request(
        "POST", "/auth/credentials", {"name": "Fictional reader", "scopes": ["observe:read"]}
    )
    headers = {
        "Authorization": f"Bearer {issued['token']}",
        "Idempotency-Key": str(uuid4()),
    }
    body = meshcore("network-fictional")
    for method, path, payload in (
        ("GET", "/meshcore/sources", None),
        ("POST", "/meshcore/sources", body),
        ("PUT", "/meshcore/sources/source-fictional", {**body, "revision": 1}),
    ):
        denied = harness.client.request(method, "/api/v1" + path, json=payload, headers=headers)
        assert denied.status_code == 403 and denied.json()["code"] == "permission_denied"
