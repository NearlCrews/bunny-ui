"""Owned HTTP and SQL command checks never open the fictional radio endpoint."""

from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from uuid import uuid4

import pytest
from bunnyui.api.app import create_app
from bunnyui.domain.auth import Principal, digest
from bunnyui.domain.command_routing import CommandRadio
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.observations import Protocol, utc_now
from bunnyui.domain.sources import mesh_node_id
from bunnyui.security.passwords import Argon2Passwords
from bunnyui.services.auth import AuthService
from bunnyui.services.commands import CommandService
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.command_routes import PostgresCommandRoutes
from bunnyui.storage.commands import PostgresCommandRepository
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.ingestion import PostgresIngestionRepository
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.source_tables import SourceConfigurationRow, SourceHealthRow
from fastapi.testclient import TestClient
from sqlalchemy import delete

from backend.tests.mqtt.test_ingestion import apply, delivery, observation, seed

pytestmark = pytest.mark.integration
ORIGIN = "https://fixture.invalid"
SOURCE = "fictional-source"
NETWORK = "fictional-network"
TARGET = mesh_node_id(NETWORK, 0x12345678)


@dataclass
class Harness:
    client: TestClient
    database: Database
    repository: PostgresCommandRepository

    def control(self) -> dict[str, object]:
        result = self.client.get("/api/v1/commands/control")
        assert result.status_code == 200
        return result.json()

    def resume(self) -> None:
        result = self.client.put(
            "/api/v1/commands/control",
            headers=headers(),
            json={**self.control(), "paused": False},
        )
        assert result.status_code == 200, result.text

    def intent(self) -> dict[str, object]:
        return {
            "node_id": TARGET,
            "source_id": SOURCE,
            "operation": "traceroute",
            "epoch": self.control()["epoch"],
        }

    def credential(self, scopes: list[str]) -> dict[str, str]:
        response = self.client.post(
            "/api/v1/auth/credentials",
            headers=headers(),
            json={"name": "Synthetic command client", "scopes": scopes},
        )
        assert response.status_code == 201
        return {"Authorization": "Bearer " + response.json()["token"]}


def headers() -> dict[str, str]:
    return {"Origin": ORIGIN, "Idempotency-Key": str(uuid4())}


@pytest.fixture
def harness(database: Database) -> Iterator[Harness]:
    ingress = seed(database)
    apply(
        database, ingress, delivery("command-api-node", replace(observation(), connection="serial"))
    )
    with database.session() as session:
        source = session.get(SourceConfigurationRow, SOURCE)
        assert source is not None
        source.kind = "direct"
        source.settings = asdict(
            DirectSettings(
                "Fictional radio",
                NETWORK,
                "tcp",
                "fictional-radio.invalid",
                "!87654321",
                enabled=True,
            )
        )
        session.add(
            SourceHealthRow(
                id=SOURCE,
                generation=7,
                occurred_at=utc_now(),
                payload={
                    "state": "connected",
                    "radio_node_id": "!87654321",
                    "radio_hop_limit": 3,
                    "radio_tx_enabled": True,
                    "radio_channel_indices": [0],
                    "probe_active": False,
                },
            )
        )
    repository = PostgresCommandRepository(database)
    app = create_app(
        AuthService(PostgresAuthRepository(database), Argon2Passwords(), digest("synthetic-setup")),
        ObservationService(PostgresObservationRepository(database)),
        PluginLoader({}),
        public_origin=ORIGIN,
        command_service=CommandService(repository, PostgresCommandRoutes(database)),
    )
    with TestClient(app, base_url=ORIGIN, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/v1/setup",
            headers={"Origin": ORIGIN},
            json={
                "setup_token": "synthetic-setup",
                "username": "owner",
                "password": "synthetic-owner-passphrase",
            },
        )
        assert response.status_code == 200
        yield Harness(client, database, repository)


def test_capability_and_pause_do_not_imply_transmission(harness: Harness) -> None:
    response = harness.client.get(f"/api/v1/nodes/{TARGET}/commands/capabilities")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["reason"] is None and not data["mqtt_only"]
    assert data["sources"][0]["ready"] and data["sources"][0]["channel_indices"] == [0]
    assert harness.control()["paused"] is True
    refused = harness.client.post("/api/v1/commands", headers=headers(), json=harness.intent())
    assert refused.status_code == 409 and refused.json()["code"] == "transmissions_paused"
    assert harness.repository.page().commands == ()


# Each record is its connection, whether it came through MQTT, its ingest class, and whether
# the spool delivered it late.
RF_CACHE = ("tcp", False, "device_cache", False)
RF_DELAYED = ("tcp", False, "live", True)
MQTT_SOURCE = ("mqtt", False, "live", False)
MQTT_CACHE = ("tcp", True, "device_cache", False)


@pytest.mark.parametrize(
    "records,mqtt_only",
    [
        pytest.param((), False, id="retired-detail"),
        pytest.param((RF_CACHE,), False, id="cached-rf"),
        pytest.param((RF_DELAYED,), False, id="delayed-rf"),
        pytest.param((MQTT_SOURCE,), True, id="mqtt-source-only"),
        pytest.param((MQTT_CACHE,), True, id="cached-through-mqtt"),
        pytest.param((MQTT_SOURCE, MQTT_CACHE, RF_DELAYED), False, id="mixed-rf-and-mqtt"),
        pytest.param((MQTT_SOURCE, RF_CACHE), True, id="mqtt-with-inconclusive-cache"),
    ],
)
def test_mqtt_only_needs_positive_evidence_and_unknown_reachability_stays_sendable(
    harness: Harness, records: tuple[tuple[str, bool, str, bool], ...], mqtt_only: bool
) -> None:
    with harness.database.session() as session:
        session.execute(delete(ObservationHistoryRow))
    ingress = PostgresIngestionRepository(harness.database)
    for index, (connection, via_mqtt, ingest_class, delayed) in enumerate(records):
        value = replace(
            observation(),
            packet_id=100 + index,
            connection=connection,
            via_mqtt=via_mqtt,
            ingest_class=ingest_class,
        )
        item = delivery(f"reachability-{index}", value, delayed=delayed)
        assert apply(harness.database, ingress, item)["status"] == "projected"
    harness.resume()
    view = harness.client.get(f"/api/v1/nodes/{TARGET}/commands/capabilities").json()
    assert view["mqtt_only"] is mqtt_only
    assert view["reason"] == ("no_command_radio_selected" if mqtt_only else None)
    assert view["sources"][0]["ready"] is not mqtt_only
    response = harness.client.post("/api/v1/commands", headers=headers(), json=harness.intent())
    if mqtt_only:
        assert response.status_code == 409
        assert response.json()["code"] == "no_command_radio_selected"
    else:
        assert response.status_code == 202, response.text
        assert response.json()["request"]["target"]["mqtt_only"] is False


def test_channel_names_are_only_for_those_who_can_choose_a_channel(harness: Harness) -> None:
    with harness.database.session() as session:
        health = session.get(SourceHealthRow, SOURCE)
        assert health is not None
        names = {"0": "Fictional", "5": "Turned off"}
        health.payload = {**health.payload, "radio_channel_names": names}
    routes = CommandService(harness.repository, PostgresCommandRoutes(harness.database))

    def names_for(*permissions: str) -> dict[str, str]:
        reader = Principal("reader", "session", "reader", frozenset(permissions))
        return routes.capabilities(reader, TARGET).sources[0].channel_names

    # A channel that the radio does not use has no place in the list.
    assert names_for("observe:read", "radio:command") == {"0": "Fictional"}
    assert names_for("observe:read") == {}


def test_command_permissions_and_pause_need_explicit_authority(harness: Harness) -> None:
    observe = harness.credential(["observe:read"])
    radio = harness.credential(["radio:command"])
    control = harness.control()
    response = harness.client.post(
        "/api/v1/commands",
        headers={**observe, "Idempotency-Key": str(uuid4())},
        json=harness.intent(),
    )
    assert response.status_code == 403
    denied = harness.client.put(
        "/api/v1/commands/control",
        headers={**radio, "Idempotency-Key": str(uuid4())},
        json={**control, "paused": False},
    )
    assert denied.status_code == 403 and harness.control()["paused"] is True
    assert harness.client.get("/api/v1/commands", headers=radio).status_code == 403


def test_exact_submit_retry_survives_source_disconnect_without_requeue(harness: Harness) -> None:
    harness.resume()
    intent, request = harness.intent(), headers()
    first = harness.client.post("/api/v1/commands", headers=request, json=intent)
    assert first.status_code == 202, first.text
    with harness.database.session() as session:
        source = session.get(SourceConfigurationRow, SOURCE)
        assert source is not None
        source.settings = {**source.settings, "enabled": False}
    retried = harness.client.post("/api/v1/commands", headers=request, json=intent)
    assert retried.status_code == 202 and retried.json() == first.json()
    changed = harness.client.post(
        "/api/v1/commands",
        headers=request,
        json={**intent, "operation": "request_position"},
    )
    assert changed.status_code == 409 and len(harness.repository.page().commands) == 1


def test_cancel_only_applies_before_dispatch(harness: Harness) -> None:
    harness.resume()
    created = harness.client.post("/api/v1/commands", headers=headers(), json=harness.intent())
    assert created.status_code == 202
    command_id = created.json()["request"]["id"]
    claimed = harness.repository.claim_next(
        CommandRadio(
            SOURCE,
            NETWORK,
            Protocol.MESHTASTIC,
            "!87654321",
            7,
            3,
        ),
        str(harness.control()["epoch"]),
        channels=frozenset({0}),
        mqtt_channels=frozenset(),
    )
    assert claimed is not None and claimed.request.id == command_id
    canceled = harness.client.post(f"/api/v1/commands/{command_id}/cancel", headers=headers())
    assert canceled.status_code == 409
    assert harness.client.get(f"/api/v1/commands/{command_id}").json()["state"] == "dispatched"


@pytest.mark.parametrize(
    "field,value", [("channel_index", True), ("ttl_seconds", "30"), ("hop_limit", 2.5)]
)
def test_command_numbers_are_strict(harness: Harness, field: str, value: object) -> None:
    result = harness.client.post(
        "/api/v1/commands",
        headers=headers(),
        json={**harness.intent(), field: value},
    )
    assert result.status_code == 422 and harness.repository.page().commands == ()


def test_restore_rejects_a_stale_resume_even_with_matching_revision(harness: Harness) -> None:
    old = harness.control()
    with harness.database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.epoch = uuid4()
    result = harness.client.put(
        "/api/v1/commands/control",
        headers=headers(),
        json={**old, "paused": False},
    )
    assert result.status_code == 409 and result.json()["code"] == "command_restore_epoch"
    assert harness.control()["paused"] is True


def test_disabled_channel_or_unverified_tx_does_not_enqueue(harness: Harness) -> None:
    harness.resume()
    disabled = harness.client.post(
        "/api/v1/commands",
        headers=headers(),
        json={**harness.intent(), "channel_index": 1},
    )
    assert disabled.status_code == 409 and disabled.json()["code"] == "radio_channel_disabled"
    with harness.database.session() as session:
        health = session.get(SourceHealthRow, SOURCE)
        assert health is not None
        health.payload = {**health.payload, "radio_tx_enabled": False}
    refused = harness.client.post("/api/v1/commands", headers=headers(), json=harness.intent())
    assert refused.status_code == 409
    assert refused.json()["code"] == "radio_transmit_disabled_or_unknown"
    assert harness.repository.page().commands == ()


def test_node_command_pages_keep_other_targets_out_and_reject_a_foreign_cursor(
    harness: Harness,
) -> None:
    harness.resume()
    first = harness.client.post("/api/v1/commands", headers=headers(), json=harness.intent())
    assert first.status_code == 202
    second = harness.client.post("/api/v1/commands", headers=headers(), json=harness.intent())
    assert second.status_code == 202
    page = harness.client.get("/api/v1/commands", params={"node_id": TARGET, "limit": 1})
    assert page.status_code == 200
    assert [value["request"]["id"] for value in page.json()["commands"]] == [
        second.json()["request"]["id"]
    ]
    next_page = harness.client.get(
        "/api/v1/commands",
        params={"node_id": TARGET, "after": page.json()["next_after"]},
    )
    assert next_page.status_code == 200
    assert [value["request"]["id"] for value in next_page.json()["commands"]] == [
        first.json()["request"]["id"]
    ]
    excluded = harness.client.get(
        "/api/v1/commands", params={"node_id": TARGET, "source_id": "other-source"}
    )
    assert excluded.status_code == 200 and excluded.json()["commands"] == []
    foreign = harness.client.get(
        "/api/v1/commands",
        params={
            "node_id": TARGET,
            "source_id": "other-source",
            "after": first.json()["request"]["id"],
        },
    )
    assert foreign.status_code == 422 and foreign.json()["code"] == "invalid_page_cursor"


def test_a_disabled_radio_explains_how_to_resume(harness: Harness) -> None:
    harness.resume()
    with harness.database.session() as session:
        source = session.get(SourceConfigurationRow, SOURCE)
        assert source is not None
        source.settings = {**source.settings, "enabled": False}
    response = harness.client.post("/api/v1/commands", headers=headers(), json=harness.intent())
    assert response.status_code == 409
    assert response.json()["code"] == "source_disabled"
    assert response.json()["detail"] == "Enable this source before sending a command."
