"""A fictional TCP radio exercises the complete management path over its collection link."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.owner_management import OwnerQualification
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import mesh_node_id
from bunnyui.runtime.composition import Services, compose
from bunnyui.runtime.config import Config
from bunnyui.runtime.direct_source import DirectCollector
from bunnyui.runtime.source_providers import SourceCollectorContext
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.security.secrets import HpkeSecretOpener, MappingPrivateKeys
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.source_tables import SourceConfigurationRow
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, config_pb2, mesh_pb2, portnums_pb2
from bunnyui_meshtastic_direct.transport import TcpByteStream

from backend.tests.direct.fake_gateway import LOCAL, FakeGateway
from backend.tests.direct.test_runtime import (
    OBSERVATION_KEY,
    SOURCE,
    eventually,
    project,
    running,
    seed,
)
from backend.tests.history_api.support import ORIGIN, Harness, open_harness


class OwnerRadio(FakeGateway):
    def __init__(self, disconnect_after_write: bool) -> None:
        super().__init__()
        self.disconnect_after_write = disconnect_after_write
        self.owner = mesh_pb2.User(
            id=f"!{LOCAL:08x}", long_name="Meadow", short_name="MDW", public_key=bytes(range(32))
        )
        self.display = config_pb2.Config.DisplayConfig(screen_on_secs=600, flip_screen=True)
        self.requests: list[str] = []
        self.resume_reads = asyncio.Event()
        self.resume_reads.set()

    def _handshake(self, nonce: int) -> list[mesh_pb2.FromRadio]:
        frames = super()._handshake(nonce)
        device = mesh_pb2.FromRadio()
        device.config.device.role = config_pb2.Config.DeviceConfig.CLIENT
        frames.insert(1, device)
        for value in frames:
            if value.HasField("metadata"):
                value.metadata.hw_model = mesh_pb2.PORTDUINO
            elif value.HasField("node_info") and value.node_info.num == LOCAL:
                value.node_info.user.CopyFrom(self.owner)
                value.node_info.user.id = f"!{LOCAL:08x}"
        return frames

    async def on_command(self, writer: asyncio.StreamWriter, packet: mesh_pb2.MeshPacket) -> None:
        assert packet.to == LOCAL and packet.decoded.portnum == portnums_pb2.ADMIN_APP
        admin = admin_pb2.AdminMessage.FromString(packet.decoded.payload)
        variant = admin.WhichOneof("payload_variant")
        assert variant in {"get_owner_request", "set_owner", "get_config_request", "set_config"}
        self.requests.append(variant)
        frame = mesh_pb2.FromRadio()
        frame.packet.to = LOCAL
        setattr(frame.packet, "from", LOCAL)
        response = frame.packet.decoded
        response.request_id = packet.id
        if variant == "get_owner_request":
            await self.resume_reads.wait()
            response.portnum = portnums_pb2.ADMIN_APP
            response.payload = admin_pb2.AdminMessage(
                get_owner_response=self.owner
            ).SerializeToString()
        elif variant == "get_config_request":
            answer = admin_pb2.AdminMessage()
            answer.get_config_response.display.CopyFrom(self.display)
            response.portnum = portnums_pb2.ADMIN_APP
            response.payload = answer.SerializeToString()
        else:
            if variant == "set_owner":
                self.owner.CopyFrom(admin.set_owner)
            else:
                self.display.CopyFrom(admin.set_config.display)
            if self.disconnect_after_write:
                writer.close()
                return
            response.portnum = portnums_pb2.ROUTING_APP
            response.payload = mesh_pb2.Routing(
                error_reason=mesh_pb2.Routing.NONE
            ).SerializeToString()
        await self.reply(writer, [frame])


def map_serial_port(monkeypatch: pytest.MonkeyPatch, port: int) -> str:
    """Give the loopback radio a USB name that a container reaches at another path."""
    saved, mapped = "/dev/serial/by-id/usb-Fictional-if00", "/dev/host/usb-Fictional-if00"

    def mapped_path(_config: Config, endpoint: str) -> str:
        assert endpoint == saved
        return mapped

    async def stream(settings: DirectSettings) -> TcpByteStream:
        assert settings.endpoint == mapped
        return TcpByteStream(*await asyncio.open_connection("127.0.0.1", port))

    monkeypatch.setattr("bunnyui.runtime.source_providers.serial_path", mapped_path)
    monkeypatch.setattr("bunnyui_meshtastic_direct.transport._serial_stream", stream)
    return saved


def post(harness: Harness, path: str, value: dict[str, Any], status: int) -> dict[str, Any]:
    reply = harness.client.post(
        "/api/v1" + path,
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json=value,
    )
    assert reply.status_code == status, reply.text
    return reply.json()


def enroll(harness: Harness, base: str, enabled: bool) -> None:
    path = base + "/enrollment"
    reply = harness.client.put(
        "/api/v1" + path,
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json={"enabled": enabled, "revision": harness.read(path)["revision"]},
    )
    assert reply.status_code == 200 and reply.json()["enrolled"] == enabled, reply.text


async def receipt(harness: Harness, job: dict[str, Any]) -> dict[str, Any]:
    path = "/management/operations/" + job["id"]
    await eventually(lambda: harness.read(path)["state"] in {"verified", "rejected", "unknown"})
    return harness.read(path)


def prepare(
    database: Database, tmp_path: Path, source: RuntimeSource, transport: str
) -> tuple[Services, SourceCollectorContext]:
    """Compose the application for one fictional radio that is tested for every local setting."""
    tested = OwnerQualification(transport, mesh_pb2.PORTDUINO, "2.8.3.65961e2", 0)
    config = Config(
        database.engine.url,
        "fixture",
        fixture_mode=False,
        tested_radios={
            "name": {tested: None},
            "display": {tested: 600},
            "preset": {tested: None},
            "restart": {tested: None},
        },
    )
    return compose(config, database), SourceCollectorContext(
        config,
        database,
        source,
        HpkeSecretOpener(MappingPrivateKeys({})),
        ObservationSpool(tmp_path, epoch=source.epoch),
        lambda: True,
        HmacObservationFingerprinter(OBSERVATION_KEY, "fixture"),
    )


def qualified(database: Database, harness: Harness, base: str) -> bool:
    project(database)
    response = harness.get(base + "/enrollment")
    return (
        response.status_code == 200
        and response.json()["qualified"]
        and response.json()["reason"] is None
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "outcome", ["readback", "lost-reply", "revoke-before-write", "mapped-serial-port"]
)
def test_name_read_preview_apply_and_device_readback(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    async def check() -> None:
        async with OwnerRadio(outcome == "lost-reply") as radio:
            repository = seed(database, radio.port)
            transport = "tcp"
            with database.session() as session:
                session.get_one(RuntimeState, 1).transmissions_paused = False
                if outcome == "mapped-serial-port":
                    transport = "serial"
                    endpoint = map_serial_port(monkeypatch, radio.port)
                    saved_source = session.get_one(SourceConfigurationRow, SOURCE)
                    saved_source.settings = {
                        **saved_source.settings,
                        "transport": transport,
                        "endpoint": endpoint,
                    }
            source = repository.start_generation(SOURCE, 2)
            network = source.settings.network_id
            services, context = prepare(database, tmp_path, source, transport)
            target = mesh_node_id(network, LOCAL)
            base = f"/nodes/{target}/management"
            collector = services.source_providers.create_collector(context)
            assert isinstance(collector, DirectCollector)
            with open_harness(
                database, owner_management_service=services.owner_management
            ) as harness:
                async with running(collector) as first:
                    ready = partial(qualified, database, harness, base)
                    await eventually(ready)
                    assert harness.read(base)["reason"] == "owner_enrollment_required"
                    enroll(harness, base, True)
                    assert radio.requests == []
                    job = post(harness, base + "/reads", {"source_id": SOURCE}, 202)
                    initial = await receipt(harness, job)
                    assert initial["state"] == "verified", initial
                    snapshot = initial["snapshot"]
                    assert snapshot["long_name"] == "Meadow"
                    edit = {
                        "source_id": SOURCE,
                        "revision": snapshot["revision"],
                        "long_name": "Meadow Base",
                    }
                    preview = post(harness, base + "/previews", edit, 200)
                    assert (preview["before"], preview["after"]) == ("Meadow", "Meadow Base")
                    assert radio.requests == ["get_owner_request"]
                    if outcome == "revoke-before-write":
                        radio.resume_reads.clear()
                        change = post(harness, base + "/changes", edit, 202)
                        await eventually(lambda: radio.requests == ["get_owner_request"] * 2)
                        enroll(harness, base, False)
                        enroll(harness, base, True)
                        radio.resume_reads.set()
                        saved = await receipt(harness, change)
                        assert (saved["state"], saved["code"]) == (
                            "rejected",
                            "owner_enrollment_revoked",
                        )
                        reread = await receipt(
                            harness, post(harness, base + "/reads", {"source_id": SOURCE}, 202)
                        )
                        assert reread["snapshot"]["revision"] != snapshot["revision"]
                        assert (
                            post(harness, base + "/changes", edit, 409)["code"]
                            == "owner_revision_conflict"
                        )
                        assert radio.requests == ["get_owner_request"] * 3
                        assert radio.owner.long_name == "Meadow" and radio.connections == 1
                        return
                    saved = await receipt(harness, post(harness, base + "/changes", edit, 202))
                    if outcome == "lost-reply":
                        assert saved["state"] == "unknown" and saved["snapshot"] is None, saved
                        await asyncio.wait_for(asyncio.shield(first), 8)
                        reconnect = services.source_providers.create_collector(
                            replace(context, source=repository.start_generation(SOURCE, 2))
                        )
                        assert isinstance(reconnect, DirectCollector)
                        async with running(reconnect):
                            await eventually(ready)
                            reread = await receipt(
                                harness, post(harness, base + "/reads", {"source_id": SOURCE}, 202)
                            )
                            assert reread["snapshot"]["long_name"] == "Meadow Base"
                        assert radio.requests == [
                            "get_owner_request",
                            "get_owner_request",
                            "set_owner",
                            "get_owner_request",
                        ]
                        assert radio.owner.long_name == "Meadow Base"
                        return
                    assert saved["state"] == "verified", saved
                    assert saved["snapshot"]["long_name"] == radio.owner.long_name == "Meadow Base"
                    assert radio.owner.short_name == "MDW"
                    assert radio.requests == [
                        "get_owner_request",
                        "get_owner_request",
                        "set_owner",
                        "get_owner_request",
                    ]
                    assert radio.connections == 1

    asyncio.run(check())


@pytest.mark.integration
def test_display_timeout_survives_the_restart_and_can_be_restored(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The fictional radio restarts at once, so the check needs no wait for the firmware's delay.
    monkeypatch.setattr("bunnyui.storage.owner_management.RESTART_DELAY", timedelta(0))

    async def check() -> None:
        async with OwnerRadio(disconnect_after_write=False) as radio:
            repository = seed(database, radio.port)
            with database.session() as session:
                session.get_one(RuntimeState, 1).transmissions_paused = False
            source = repository.start_generation(SOURCE, 2)
            services, context = prepare(database, tmp_path, source, "tcp")
            target = mesh_node_id(source.settings.network_id, LOCAL)
            base = f"/nodes/{target}/management/settings/display"
            before = config_pb2.Config.DisplayConfig()
            before.CopyFrom(radio.display)

            async def change(harness: Harness, revision: str, seconds: int) -> str:
                """Send one change, restart the radio, and let the next connection check it."""
                nonlocal source
                edit = {"source_id": SOURCE, "revision": revision, "value": seconds}
                job = post(harness, base + "/changes", edit, 202)
                path = "/management/operations/" + job["id"]
                await eventually(lambda: harness.read(path)["state"] == "restarting")
                writes = radio.requests.count("set_config")
                await radio.disappear()
                await asyncio.wait_for(asyncio.shield(current), 8)
                assert harness.read(path)["state"] == "restarting"
                await radio.listen()
                source = repository.start_generation(SOURCE, 2)
                async with running(collect()):
                    await eventually(partial(qualified, database, harness, base))
                    saved = await receipt(harness, job)
                assert (saved["state"], saved["reading"]["value"]) == ("verified", seconds)
                assert radio.requests.count("set_config") == writes
                assert radio.display.screen_on_secs == seconds and radio.display.flip_screen
                return saved["reading"]["revision"]

            def collect() -> DirectCollector:
                collector = services.source_providers.create_collector(
                    replace(context, source=source)
                )
                assert isinstance(collector, DirectCollector)
                return collector

            with open_harness(
                database, owner_management_service=services.owner_management
            ) as harness:
                ready = partial(qualified, database, harness, base)
                async with running(collect()) as current:
                    await eventually(ready)
                    enroll(harness, base, True)
                    read = post(harness, base + "/reads", {"source_id": SOURCE}, 202)
                    first = await receipt(harness, read)
                    assert first["reading"]["value"] == 600 and radio.requests == [
                        "get_config_request"
                    ]
                    await change(harness, first["reading"]["revision"], 45)
                source = repository.start_generation(SOURCE, 2)
                async with running(collect()) as current:
                    await eventually(ready)
                    read = post(harness, base + "/reads", {"source_id": SOURCE}, 202)
                    again = await receipt(harness, read)
                    await change(harness, again["reading"]["revision"], 600)
            assert radio.display == before

    asyncio.run(check())
