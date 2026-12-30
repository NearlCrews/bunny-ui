"""From a picked radio to a source: the stored steps, their rights, and the web addresses."""

import asyncio
import base64
import os
import time
from collections.abc import Iterator
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from typing import Any, cast
from uuid import uuid4

import pytest
from bunnyui.api.app import create_app
from bunnyui.domain.auth import digest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.observations import utc_now
from bunnyui.domain.radio_settings import RadioTransport
from bunnyui.domain.radio_setup import (
    CHECK_PERIOD,
    CHECK_RETENTION,
    FoundRadio,
    RadioAddress,
    RadioFacts,
    RadioSearch,
    public_topics,
)
from bunnyui.domain.sources import SourceError
from bunnyui.runtime.config import Config
from bunnyui.runtime.direct_source import DirectCollector
from bunnyui.runtime.radio_check import RadioCheckKeeper
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.security.passwords import Argon2Passwords
from bunnyui.security.secret_fingerprints import HmacSecretFingerprinter
from bunnyui.security.secrets import (
    HpkeSecretOpener,
    HpkeSecretSealer,
    MappingPrivateKeys,
    generate_key_pair,
)
from bunnyui.services.auth import AuthService
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.services.radio_setup import RadioSetupService, code_binding
from bunnyui.services.sources import SourceService
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import IngestionReceiptRow
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.radio_setup import PostgresRadioChecks, PostgresRadioSetup
from bunnyui.storage.radio_setup_tables import RadioCheckRow
from bunnyui.storage.rule_tables import RuleRow
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.source_tables import NetworkRow, SourceConfigurationRow
from bunnyui.storage.sources import PostgresSourceRepository
from direct.fake_gateway import LOCAL, PEER, FakeGateway
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import undefer

pytestmark = pytest.mark.integration
ORIGIN = "https://radio-fixture.invalid"
NODE = f"!{LOCAL:08x}"
FACTS = RadioFacts(NODE, "Harbor Light", "2.8.3.65961e2")
USB = "/dev/serial/by-id/usb-Fictional_Board_0001-if00"
BLUETOOTH = "02:00:00:00:00:01"
CONNECTORS = "connectors-1"


class Finder:
    def __init__(self) -> None:
        self.radios: tuple[FoundRadio, ...] = ()

    def search(self, transport: RadioTransport) -> RadioSearch:
        return RadioSearch(transport, "ready", self.radios)


class Setup:
    """The app, as a browser uses it, and the connectors beside it."""

    def __init__(self, database: Database, client: TestClient, finder: Finder, key: bytes) -> None:
        self.database, self.client, self.finder = database, client, finder
        self.checks = PostgresRadioChecks(database)
        self.opener = HpkeSecretOpener(MappingPrivateKeys({"fixture-v1": key}))

    def send(self, method: str, path: str, body: object = None, *, key: str | None = None) -> Any:
        return self.client.request(
            method,
            "/api/v1" + path,
            json=body,
            headers={"Origin": ORIGIN, "Idempotency-Key": key or str(uuid4())},
        )

    def ask(self, method: str, path: str, body: object = None, *, key: str | None = None) -> Any:
        response = self.send(method, path, body, key=key)
        assert response.status_code < 300, response.text
        return response.json()

    def refused(self, method: str, path: str, body: object = None) -> tuple[int, str]:
        response = self.send(method, path, body)
        assert response.status_code >= 400, response.text
        return response.status_code, response.json()["code"]

    def begin(self, **address: Any) -> str:
        body = {"transport": "serial", "endpoint": USB, **address}
        return self.ask("POST", "/radio-setup/checks", body)["id"]

    def found(self, facts: RadioFacts = FACTS, **address: Any) -> str:
        """Let the connectors answer a new check."""
        check_id = self.begin(**address)
        (claimed,) = self.checks.claim(CONNECTORS, 2)
        assert claimed.id == check_id
        assert self.checks.succeed(check_id, CONNECTORS, facts)
        return check_id

    def connect(self, check_id: str, name: str = "Harbor Light", **body: Any) -> Any:
        path = f"/radio-setup/checks/{check_id}/connection"
        return self.ask("PUT", path, {"name": name, **body})

    def sources(self) -> dict[str, dict[str, Any]]:
        with self.database.session() as session:
            return {
                row.id: dict(row.settings)
                for row in session.scalars(select(SourceConfigurationRow))
            }

    def change(self, check_id: str, **values: Any) -> None:
        with self.database.session() as session:
            row = session.get(RadioCheckRow, check_id)
            assert row is not None
            for name, value in values.items():
                setattr(row, name, value)

    def fixture(self, active: bool) -> None:
        with self.database.session() as session:
            state = session.get(RuntimeState, 1)
            assert state is not None
            state.fixture_mode = active


@pytest.fixture
def setup(database: Database) -> Iterator[Setup]:
    public, private = generate_key_pair()
    sealer, finder = HpkeSecretSealer("fixture-v1", public), Finder()
    sources = SourceService(
        PostgresSourceRepository(database), sealer, HmacSecretFingerprinter(bytes(range(32)))
    )
    app = create_app(
        AuthService(PostgresAuthRepository(database), Argon2Passwords(), digest("fixture-setup")),
        ObservationService(PostgresObservationRepository(database)),
        PluginLoader({}),
        public_origin=ORIGIN,
        ready=database.schema_ready,
        source_service=sources,
        radio_setup_service=RadioSetupService(
            PostgresRadioSetup(database), sources, sealer, finder
        ),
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
        value = Setup(database, client, finder, private)
        value.fixture(False)
        yield value


def test_an_empty_installation_gets_a_mesh_and_a_running_radio(setup: Setup) -> None:
    check_id = setup.found()
    check = setup.ask("GET", f"/radio-setup/checks/{check_id}")
    assert (check["state"], check["name"], check["node_id"]) == ("found", "Harbor Light", NODE)
    connection = setup.connect(check_id, "  Harbor Light  ")
    ((source_id, settings),) = setup.sources().items()
    assert connection["source_id"] == source_id
    assert settings["enabled"] is True and settings["name"] == "Harbor Light"
    assert settings["expected_node_id"] == NODE and settings["endpoint"] == USB
    assert settings["handshake_timeout_seconds"] == 90
    # Nothing that sends or that shares positions is on by default.
    assert not settings["mqtt_command_radio"] and not settings["mqtt_proxy_enabled"]
    with setup.database.session() as session:
        (network,) = session.scalars(select(NetworkRow))
        assert (network.id, network.name) == (connection["network_id"], "My mesh")
        actions = set(session.scalars(select(AuditRow.action)))
        alerts = {row.alert: row.status for row in session.scalars(select(RuleRow))}
    assert {"radio.check", "network.create", "direct.source.save"} <= actions
    # The same press turns the default alerts on.
    assert alerts == {"battery": "enabled", "quiet": "enabled", "connection": "enabled"}
    # A lost answer and a second press give the same source.
    assert setup.connect(check_id, "Another name") == connection
    assert setup.ask("GET", f"/radio-setup/checks/{check_id}")["source_id"] == source_id
    assert len(setup.sources()) == 1


def test_a_second_radio_joins_the_same_mesh_or_asks_which(setup: Setup) -> None:
    first = setup.connect(setup.found())
    other = RadioFacts("!00000002", "Second", "2.8.3.65961e2")
    second = setup.connect(setup.found(other, transport="tcp", endpoint="192.168.77.20"))
    assert second["network_id"] == first["network_id"]
    network = setup.ask("POST", "/networks", {"name": "Another mesh"})
    third = setup.found(
        RadioFacts("!00000003", "Third", "2.8.3.65961e2"), transport="tcp", endpoint="192.168.77.21"
    )
    path = f"/radio-setup/checks/{third}/connection"
    assert setup.refused("PUT", path, {"name": "Third"}) == (409, "network_choice_required")
    assert setup.connect(third, "Third", network_id=network["id"])["network_id"] == network["id"]


def test_a_radio_that_returns_keeps_its_source(setup: Setup) -> None:
    first = setup.connect(setup.found())
    saved = DirectSettings(**setup.sources()[first["source_id"]])
    body = {key: value for key, value in asdict(replace(saved, enabled=False)).items()}
    allowed = setup.ask("GET", "/direct/sources")[0]["settings"].keys()
    path = "/direct/sources/" + first["source_id"]
    setup.ask("PUT", path, {**{k: v for k, v in body.items() if k in allowed}, "revision": 1})
    # With a second mesh, the radio still knows where it was.
    setup.ask("POST", "/networks", {"name": "Another mesh"})
    returned = setup.found(transport="ble", endpoint=BLUETOOTH)
    shown = setup.ask("GET", f"/radio-setup/checks/{returned}")
    assert shown["network_id"] == first["network_id"]
    again = setup.connect(returned, "Harbor Light 2")
    assert again["network_id"] == first["network_id"]
    assert again["source_id"] == first["source_id"] and again["revision"] == 3
    settings = setup.sources()[first["source_id"]]
    assert (settings["transport"], settings["endpoint"]) == ("ble", BLUETOOTH)
    assert settings["enabled"] is True and settings["handshake_timeout_seconds"] == 300


def test_a_radio_that_is_connected_meanwhile_is_refused(setup: Setup) -> None:
    first, second = setup.found(), ""
    setup.connect(first)
    second = setup.found(transport="tcp", endpoint="192.168.77.20")
    path = f"/radio-setup/checks/{second}/connection"
    assert setup.refused("PUT", path, {"name": "Twin"}) == (409, "radio_ownership_conflict")
    assert len(setup.sources()) == 1


def test_a_search_shows_which_radios_are_connected(setup: Setup) -> None:
    source = setup.connect(setup.found())["source_id"]
    setup.finder.radios = (
        FoundRadio("serial", USB, "Board", serial_ending="0001"),
        FoundRadio("serial", USB + "x", "Other", serial_ending="0002"),
        # The same radio, as the local network announces it.
        FoundRadio("tcp", "192.168.77.20", "HL", node_id=NODE),
    )
    answer = setup.ask("POST", "/radio-setup/searches", {"transport": "serial"})
    # The one that a person can still pick comes first.
    assert [
        (radio["name"], radio["source_id"], radio["source_name"]) for radio in answer["radios"]
    ] == [
        ("Other", None, None),
        ("Board", source, "Harbor Light"),
        ("HL", source, "Harbor Light"),
    ]
    assert answer["state"] == "ready"
    with setup.database.session() as session:
        row = session.get(SourceConfigurationRow, source)
        assert row is not None
        row.settings = {**row.settings, "enabled": False}
    # A radio that is turned off can be picked again, and keeps the name that a person knows.
    answer = setup.ask("POST", "/radio-setup/searches", {"transport": "serial"})
    assert [
        (radio["name"], radio["source_id"], radio["source_name"]) for radio in answer["radios"]
    ] == [
        ("Board", None, "Harbor Light"),
        ("Other", None, None),
        ("HL", None, "Harbor Light"),
    ]


def test_a_new_check_replaces_the_one_before(setup: Setup) -> None:
    key = str(uuid4())
    body = {"transport": "tcp", "endpoint": "192.168.77.20"}
    first = setup.ask("POST", "/radio-setup/checks", body, key=key)
    # A repeated request is one check.
    assert setup.ask("POST", "/radio-setup/checks", body, key=key)["id"] == first["id"]
    (claimed,) = setup.checks.claim(CONNECTORS, 2)
    assert setup.checks.waiting(claimed.id, CONNECTORS)
    second = setup.begin()
    assert setup.ask("GET", f"/radio-setup/checks/{first['id']}")["state"] == "canceled"
    # The connectors notice it, and cannot revive the check.
    assert not setup.checks.waiting(claimed.id, CONNECTORS)
    assert not setup.checks.advance(claimed.id, CONNECTORS, "reading")
    assert not setup.checks.succeed(claimed.id, CONNECTORS, FACTS)
    assert [check.id for check in setup.checks.claim(CONNECTORS, 2)] == [second]


def test_the_code_is_sealed_used_once_and_only_when_asked(setup: Setup) -> None:
    check_id = setup.begin(transport="ble", endpoint=BLUETOOTH)
    path = f"/radio-setup/checks/{check_id}/code"
    assert setup.refused("PUT", path, {"code": "012345"}) == (409, "bluetooth_code_not_expected")
    setup.checks.claim(CONNECTORS, 2)
    assert setup.checks.advance(check_id, CONNECTORS, "code_needed")
    assert setup.refused("PUT", path, {"code": "12345x"}) == (422, "invalid_bluetooth_code")
    answer = setup.ask("PUT", path, {"code": "012 345"})
    assert answer["state"] == "pairing" and "012345" not in str(answer)
    assert setup.checks.take_code(check_id, "another-process") is None
    sealed = setup.checks.take_code(check_id, CONNECTORS)
    assert sealed is not None
    assert setup.opener.open(sealed, code_binding(check_id)) == b"012345"
    assert setup.checks.take_code(check_id, CONNECTORS) is None


def test_a_canceled_check_forgets_its_code(setup: Setup) -> None:
    check_id = setup.begin(transport="ble", endpoint=BLUETOOTH)
    setup.checks.claim(CONNECTORS, 2)
    setup.checks.advance(check_id, CONNECTORS, "code_needed")
    setup.ask("PUT", f"/radio-setup/checks/{check_id}/code", {"code": "012345"})
    assert setup.ask("DELETE", f"/radio-setup/checks/{check_id}")["state"] == "canceled"
    assert setup.checks.take_code(check_id, CONNECTORS) is None
    # A second request changes nothing.
    assert setup.ask("DELETE", f"/radio-setup/checks/{check_id}")["state"] == "canceled"
    path = f"/radio-setup/checks/{check_id}/connection"
    assert setup.refused("PUT", path, {"name": "Late"}) == (409, "radio_check_not_ready")


def test_a_failed_check_names_the_source_that_has_the_radio(setup: Setup) -> None:
    source = setup.connect(setup.found())["source_id"]
    check_id = setup.begin(transport="tcp", endpoint="192.168.77.20")
    setup.checks.claim(CONNECTORS, 2)
    (used,) = setup.checks.radios_in_use()
    assert (used.source_id, used.identity, used.address) == (
        source,
        NODE,
        RadioAddress("serial", USB),
    )
    assert setup.checks.fail(check_id, CONNECTORS, "radio_already_connected", source)
    answer = setup.ask("GET", f"/radio-setup/checks/{check_id}")
    assert (answer["state"], answer["code"], answer["source_id"]) == (
        "failed",
        "radio_already_connected",
        source,
    )


def test_a_check_ends_in_time_and_leaves_after_a_day(setup: Setup) -> None:
    check_id = setup.begin()
    setup.change(check_id, expires_at=utc_now() - timedelta(seconds=1))
    answer = setup.ask("GET", f"/radio-setup/checks/{check_id}")
    assert (answer["state"], answer["code"]) == ("failed", "check_expired")
    assert setup.checks.claim(CONNECTORS, 2) == ()

    second = setup.begin()
    (claimed,) = setup.checks.claim("earlier-process", 2)
    setup.checks.recover(CONNECTORS)
    assert claimed.id == second
    assert setup.ask("GET", f"/radio-setup/checks/{second}")["code"] == "check_failed"

    def later() -> datetime:
        return utc_now() + CHECK_RETENTION + CHECK_PERIOD

    PostgresRadioChecks(setup.database, later).recover(CONNECTORS)
    for old in (check_id, second):
        assert setup.refused("GET", f"/radio-setup/checks/{old}") == (404, "radio_check_not_found")


def test_fictional_data_and_a_real_radio_do_not_mix(setup: Setup) -> None:
    setup.fixture(True)
    body = {"transport": "serial", "endpoint": USB}
    assert setup.refused("POST", "/radio-setup/checks", body) == (409, "fixture_source_active")


def test_only_an_administrator_adds_a_radio(setup: Setup) -> None:
    scopes = ["observe:read", "radio:command"]
    body = {"name": "Reader", "scopes": scopes}
    token = setup.ask("POST", "/auth/credentials", body)["token"]
    check = "/checks/" + setup.found()
    requests: dict[tuple[str, str], object] = {
        ("POST", "/searches"): {"transport": "serial"},
        ("POST", "/checks"): {"transport": "serial", "endpoint": USB},
        ("GET", check): None,
        ("DELETE", check): None,
        ("PUT", check + "/code"): {"code": "012345"},
        ("PUT", check + "/connection"): {"name": "Harbor Light"},
        ("POST", "/internet"): {"region": "US"},
    }
    prefix = "/api/v1/radio-setup"
    paths = cast(FastAPI, setup.client.app).openapi()["paths"]
    # A new request of the guided steps needs its own line above.
    assert {
        (method.upper(), path.removeprefix(prefix).replace("/checks/{check_id}", check))
        for path, methods in paths.items()
        if path.startswith(prefix)
        for method in methods
    } == set(requests)
    for (method, path), value in requests.items():
        assert refused_for(setup, token, method, "/radio-setup" + path, value)
    assert setup.ask("GET", "/radio-setup" + check)["state"] == "found"
    assert setup.sources() == {}


def refused_for(setup: Setup, token: str, method: str, path: str, body: object) -> bool:
    answer = TestClient(setup.client.app, base_url=ORIGIN).request(
        method,
        "/api/v1" + path,
        json=body,
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "fictional"},
    )
    return (answer.status_code, answer.json()["code"]) == (403, "permission_denied")


def test_a_returning_radio_that_may_send_needs_the_right_to_send(setup: Setup) -> None:
    source = setup.connect(setup.found())["source_id"]
    allowed = setup.ask("GET", "/direct/sources")[0]["settings"].keys()
    saved = {key: value for key, value in setup.sources()[source].items() if key in allowed}
    off = saved | {"enabled": False, "mqtt_command_radio": True, "revision": 1}
    setup.ask("PUT", "/direct/sources/" + source, off)
    body = {"name": "Administrator", "scopes": ["admin"]}
    token = setup.ask("POST", "/auth/credentials", body)["token"]
    path = f"/radio-setup/checks/{setup.found()}/connection"
    assert refused_for(setup, token, "PUT", path, {"name": "Harbor Light"})
    assert setup.sources()[source]["enabled"] is False
    assert setup.ask("PUT", path, {"name": "Harbor Light"})["source_id"] == source


def test_another_radio_at_the_confirmed_address_is_not_heard(setup: Setup, tmp_path: Path) -> None:
    """The collector uses the settings that the guided steps saved, and nothing else."""

    async def scenario() -> tuple[str | None, FakeGateway]:
        async with FakeGateway() as gateway:
            check = setup.found(transport="tcp", endpoint="127.0.0.1", port=gateway.port)
            source = setup.connect(check)["source_id"]
            # The address belongs to another radio before BunnyUI connects.
            gateway.identity = PEER
            sources = SourceRuntimeRepository(setup.database)
            started = sources.start_generation(source, 1)
            collector = DirectCollector(
                setup.database,
                started,
                ObservationSpool(tmp_path / "spool", epoch=started.epoch),
                lambda: True,
                fingerprinter=HmacObservationFingerprinter(bytes(range(32)), "fictional-v1"),
            )
            await asyncio.wait_for(collector.run(asyncio.Event(), lambda: None), 20)
            return collector.health.code, gateway

    code, gateway = asyncio.run(scenario())
    assert code == "radio_identity_mismatch"
    gateway.assert_safe_outbound()
    with setup.database.session() as session:
        assert not session.scalar(select(func.count()).select_from(IngestionReceiptRow))


def test_a_mesh_without_a_radio_comes_from_the_public_server(setup: Setup) -> None:
    key = str(uuid4())
    first = setup.ask("POST", "/radio-setup/internet", {"region": "EU_868"}, key=key)
    assert setup.ask("POST", "/radio-setup/internet", {"region": "EU_868"}, key=key) == first
    ((source_id, settings),) = setup.sources().items()
    assert source_id == first["source_id"] and settings["enabled"] is True
    assert settings["hostname"] == "mqtt.meshtastic.org" and settings["name"] == "MQTT, EU 868"
    assert settings["topics"] == [
        "msh/EU_868/2/e/LongFast/#",
        "msh/EU_868/+/2/e/LongFast/#",
    ]
    (channel,) = setup.ask("GET", f"/networks/{first['network_id']}/channels")
    assert channel["name"] == "LongFast"
    # A person who corrects the region changes the same source.
    again = setup.ask(
        "POST",
        "/radio-setup/internet",
        {
            "region": "US",
            "server": {
                "hostname": "broker.invalid",
                "username": "fictional",
                "password": "fictional-private-password",
            },
            "replaces": {"source_id": source_id, "revision": first["revision"]},
        },
    )
    assert again["source_id"] == source_id and again["revision"] == 2
    ((_, settings),) = setup.sources().items()
    assert (settings["hostname"], settings["port"], settings["tls"]) == (
        "broker.invalid",
        8883,
        True,
    )
    assert settings["allow_insecure"] is False
    assert "fictional-private-password" not in setup.client.get("/api/v1/mqtt/sources").text
    body = {"region": "Atlantis"}
    assert setup.refused("POST", "/radio-setup/internet", body) == (422, "invalid_region")


def test_one_area_of_a_region_has_its_own_topics(setup: Setup) -> None:
    path = "/radio-setup/internet"
    first = setup.ask("POST", path, {"region": "US", "area": "MI"})
    ((_, settings),) = setup.sources().items()
    assert settings["name"] == "MQTT, US, MI"
    assert settings["topics"] == ["msh/US/MI/2/e/LongFast/#", "msh/US/MI/+/2/e/LongFast/#"]
    replaces = {"source_id": first["source_id"], "revision": first["revision"]}
    setup.ask("POST", path, {"region": "EU_868", "area": "NO/Østlandet", "replaces": replaces})
    ((_, settings),) = setup.sources().items()
    assert settings["topics"][0] == "msh/EU_868/NO/Østlandet/2/e/LongFast/#"


@pytest.mark.parametrize(
    "area", ["#", "+", "MI/", "/MI", "MI//detroit", "MI/2", "two words", "MI\n", "ø" * 13]
)
def test_an_area_that_no_radio_can_use_is_refused(area: str) -> None:
    with pytest.raises(SourceError, match="invalid_area"):
        public_topics("US", area)


def test_a_refused_answer_about_the_internet_leaves_nothing(setup: Setup) -> None:
    path = "/radio-setup/internet"
    area = {"region": "US", "area": "MI/#"}
    assert setup.refused("POST", path, area) == (422, "invalid_area")
    address = {"region": "US", "server": {"hostname": "mqtt://broker"}}
    assert setup.refused("POST", path, address) == (422, "invalid_broker_address")
    server = {"hostname": "broker.invalid", "username": "two\nlines", "password": ""}
    login = {"region": "US", "server": server}
    assert setup.refused("POST", path, login) == (422, "invalid_broker_credentials")
    no_username = {
        "region": "US",
        "server": {"hostname": "broker.invalid", "password": "fictional"},
    }
    assert setup.refused("POST", path, no_username) == (422, "broker_username_required")
    gone = {"region": "US", "replaces": {"source_id": "source-gone", "revision": 1}}
    assert setup.refused("POST", path, gone) == (404, "source_not_found")
    assert setup.ask("GET", "/networks") == [] and not setup.sources()


def test_internet_setup_refreshes_the_source_and_adds_the_channel_together(setup: Setup) -> None:
    network = setup.ask("POST", "/networks", {"name": "Cabin"})["id"]
    source = setup.ask(
        "POST",
        "/mqtt/sources",
        {
            "name": "Manual broker",
            "network_id": network,
            "hostname": "broker.invalid",
            "topics": ["fictional/#"],
        },
    )
    path = "/radio-setup/internet"
    key = str(uuid4())
    body = {"region": "US", "replaces": {"source_id": source["id"], "revision": source["revision"]}}
    saved = setup.ask("POST", path, body, key=key)
    assert saved == {
        "source_id": source["id"],
        "revision": source["revision"] + 1,
        "network_id": network,
    }
    assert setup.ask("POST", path, body, key=key) == saved
    assert setup.ask("GET", "/mqtt/sources")[0]["revision"] == saved["revision"]
    assert [row["name"] for row in setup.ask("GET", f"/networks/{network}/channels")] == [
        "LongFast"
    ]

    other = setup.ask("POST", "/networks", {"name": "Other"})["id"]
    stale = {**body, "network_id": other}
    assert setup.refused("POST", path, stale) == (409, "revision_conflict")
    assert setup.ask("GET", f"/networks/{other}/channels") == []
    assert setup.sources()[source["id"]]["network_id"] == network


def test_failed_internet_setup_rolls_back_the_default_network(setup: Setup) -> None:
    setup.fixture(True)
    assert setup.refused("POST", "/radio-setup/internet", {"region": "US"}) == (
        409,
        "fixture_source_active",
    )
    assert setup.ask("GET", "/networks") == [] and not setup.sources()


def test_automatic_mesh_creation_obeys_the_catalog_limit(setup: Setup) -> None:
    with setup.database.session() as session:
        session.add_all(
            NetworkRow(id=f"mesh-{i}", name=f"Mesh {i}", protocol="meshcore") for i in range(128)
        )
    assert setup.refused("POST", "/radio-setup/internet", {"region": "US"}) == (
        409,
        "network_limit",
    )
    assert len(setup.ask("GET", "/networks")) == 128
    assert not setup.sources()


def test_retry_with_a_new_network_still_returns_the_original_connection(setup: Setup) -> None:
    path, key, body = "/radio-setup/internet", str(uuid4()), {"region": "US"}
    saved = setup.ask("POST", path, body, key=key)
    setup.ask("POST", "/networks", {"name": "Other"})
    assert setup.ask("POST", path, body, key=key) == saved
    assert set(setup.sources()) == {saved["source_id"]}


def test_two_callers_can_use_the_same_request_key(setup: Setup) -> None:
    path, key = "/radio-setup/internet", str(uuid4())
    first = setup.ask("POST", path, {"region": "US"}, key=key)
    body = {"name": "fictional-script", "scopes": ["admin"]}
    token = setup.ask("POST", "/auth/credentials", body)["token"]
    with TestClient(setup.client.app, base_url=ORIGIN) as script:
        answer = script.post(
            "/api/v1" + path,
            headers={"Authorization": f"Bearer {token}", "Idempotency-Key": key},
            json={"region": "EU_868"},
        )
    assert answer.status_code == 201, answer.text
    assert answer.json()["source_id"] != first["source_id"]


def test_the_internet_belongs_to_the_mesh_that_a_person_chose(setup: Setup) -> None:
    first = setup.ask("POST", "/networks", {"name": "Cabin"})
    second = setup.ask("POST", "/networks", {"name": "Home"})
    path = "/radio-setup/internet"
    assert setup.refused("POST", path, {"region": "US"}) == (409, "network_choice_required")
    saved = setup.ask("POST", path, {"region": "US", "network_id": second["id"]})
    assert saved["network_id"] == second["id"]
    # Without a choice, changed answers stay in the mesh of the connection.
    replaces = {"source_id": saved["source_id"], "revision": saved["revision"]}
    again = setup.ask("POST", path, {"region": "EU_868", "replaces": replaces})
    assert (again["source_id"], again["network_id"]) == (saved["source_id"], second["id"])
    assert setup.ask("GET", f"/networks/{first['id']}/channels") == []
    unknown = {"region": "US", "network_id": "network-gone"}
    assert setup.refused("POST", path, unknown) == (404, "network_not_found")


def test_a_new_server_without_a_login_never_gets_the_old_one(setup: Setup) -> None:
    def login() -> tuple[str | None, bytes | None]:
        with setup.database.session() as session:
            row = session.scalars(
                select(SourceConfigurationRow).options(
                    undefer(SourceConfigurationRow.secret_ciphertext)
                )
            ).one()
            return row.secret_key_id, row.secret_ciphertext

    path = "/radio-setup/internet"
    saved = setup.ask("POST", path, {"region": "US"})
    assert None not in login()

    def change(**server: object) -> dict[str, Any]:
        replaces = {"source_id": saved["source_id"], "revision": saved["revision"]}
        return {"region": "US", "server": server, "replaces": replaces}

    key = str(uuid4())
    body = change(hostname="broker.invalid")
    saved = setup.ask("POST", path, body, key=key)
    assert login() == (None, None)
    assert setup.ask("POST", path, body, key=key) == saved
    saved = setup.ask(
        "POST", path, change(hostname="broker.invalid", username="fictional", password="fictional")
    )
    kept = login()
    # Another way to the same server needs the login again, and the stored one stays.
    for server in (
        {"hostname": "broker.invalid", "port": 1883, "tls": False},
        {"hostname": "Broker.invalid"},
    ):
        assert setup.refused("POST", path, change(**server)) == (409, "secret_reentry_required")
        assert login() == kept


def test_a_check_that_could_not_start_ends(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object) -> None:
        raise OSError("no process")

    config = Config(setup.database.engine.url, "fixture", fixture_mode=False)
    keeper = RadioCheckKeeper(config, setup.database, lambda: True)
    monkeypatch.setattr(keeper, "_start", broken)
    check_id = setup.begin()
    with pytest.raises(OSError):
        keeper.step()
    keeper.step()
    answer = setup.ask("GET", f"/radio-setup/checks/{check_id}")
    assert (answer["state"], answer["code"]) == ("failed", "check_failed")


def test_the_connectors_check_a_real_connection_in_their_own_process(
    setup: Setup, tmp_path: Path
) -> None:
    """The whole path without a radio: a spawned process reads a fictional gateway."""
    stop, ready = Event(), Event()
    ports: list[int] = []

    async def serve() -> None:
        async with FakeGateway(live_once=False) as gateway:
            ports.append(gateway.port)
            ready.set()
            while not stop.is_set():
                await asyncio.sleep(0.05)

    gateway = Thread(target=lambda: asyncio.run(serve()), daemon=True)
    gateway.start()
    assert ready.wait(5)
    key = tmp_path / "observation-key"
    key.write_bytes(base64.b64encode(bytes(range(32))))
    os.chmod(key, 0o600)
    (tmp_path / "radio-locks").mkdir(mode=0o700)
    config = Config(setup.database.engine.url, "fixture", fixture_mode=False, runtime_dir=tmp_path)
    keeper = RadioCheckKeeper(config, setup.database, lambda: True)
    check_id = setup.begin(transport="tcp", endpoint="127.0.0.1", port=ports[0])
    try:
        deadline = time.monotonic() + 30
        while (answer := setup.ask("GET", f"/radio-setup/checks/{check_id}"))["state"] in {
            "queued",
            "opening",
            "reading",
        }:
            assert time.monotonic() < deadline, answer
            keeper.step()
            time.sleep(0.1)
    finally:
        keeper.close()
        stop.set()
        gateway.join(5)
    assert (answer["state"], answer["name"], answer["node_id"]) == (
        "found",
        "Fictional Radio",
        NODE,
    )
