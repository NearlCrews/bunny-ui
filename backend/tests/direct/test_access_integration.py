"""A fictional TCP radio whose preset and restarts are managed through the HTTP API."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from bunnyui.domain.sources import mesh_node_id
from bunnyui.runtime.direct_source import DirectCollector
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, config_pb2, mesh_pb2, portnums_pb2

from backend.tests.direct.fake_gateway import LOCAL
from backend.tests.direct.test_owner_integration import (
    OwnerRadio,
    enroll,
    post,
    prepare,
    qualified,
    receipt,
)
from backend.tests.direct.test_runtime import SOURCE, eventually, running, seed
from backend.tests.history_api.support import Harness, open_harness

pytestmark = pytest.mark.integration
LoRa = config_pb2.Config.LoRaConfig
CONFIRM = f"{LOCAL:08x}"[-4:]


class AccessRadio(OwnerRadio):
    """It keeps a preset, and it counts its starts."""

    def __init__(self) -> None:
        super().__init__(disconnect_after_write=False)
        self.lora = LoRa(use_preset=True, region=LoRa.US, hop_limit=3, tx_enabled=True)
        self.starts = 42
        self.node = LOCAL
        self.probes = 0

    def _handshake(self, nonce: int) -> list[mesh_pb2.FromRadio]:
        self.probes += 1
        frames = super()._handshake(nonce)
        for value in frames:
            if value.HasField("my_info"):
                value.my_info.reboot_count = self.starts
                value.my_info.my_node_num = self.node
        return frames

    async def on_command(self, writer: asyncio.StreamWriter, packet: mesh_pb2.MeshPacket) -> None:
        admin = admin_pb2.AdminMessage.FromString(packet.decoded.payload)
        variant = admin.WhichOneof("payload_variant")
        assert packet.to == LOCAL and variant is not None
        self.requests.append(variant)
        answer = admin_pb2.AdminMessage()
        if variant == "get_config_request":
            assert admin.get_config_request == admin_pb2.AdminMessage.ConfigType.LORA_CONFIG
            answer.get_config_response.lora.CopyFrom(self.lora)
        elif variant == "get_device_metadata_request":
            answer.get_device_metadata_response.firmware_version = "2.8.3.65961e2"
        elif variant == "set_config":
            self.lora.CopyFrom(admin.set_config.lora)
        else:
            assert variant == "reboot_seconds" and admin.reboot_seconds > 0
        frame = mesh_pb2.FromRadio()
        frame.packet.to = LOCAL
        setattr(frame.packet, "from", LOCAL)
        frame.packet.decoded.request_id = packet.id
        if answer.WhichOneof("payload_variant") is None:
            if self.disconnect_after_write:
                writer.close()
                return
            frame.packet.decoded.portnum = portnums_pb2.ROUTING_APP
            answered = mesh_pb2.Routing(error_reason=mesh_pb2.Routing.NONE)
            frame.packet.decoded.payload = answered.SerializeToString()
        else:
            frame.packet.decoded.portnum = portnums_pb2.ADMIN_APP
            frame.packet.decoded.payload = answer.SerializeToString()
        await self.reply(writer, [frame])


type Connect = Callable[[], Any]


@asynccontextmanager
async def managed(
    database: Database, tmp_path: Path, radio: AccessRadio, setting: str
) -> AsyncGenerator[tuple[Harness, str, Connect]]:
    """Serve the API. Each connection starts another collector for the same radio."""
    repository = seed(database, radio.port)
    with database.session() as session:
        session.get_one(RuntimeState, 1).transmissions_paused = False
    source = repository.start_generation(SOURCE, 2)
    services, context = prepare(database, tmp_path, source, "tcp")
    target = mesh_node_id(source.settings.network_id, LOCAL)

    def connect() -> Any:
        current = replace(context, source=repository.start_generation(SOURCE, 2))
        collector = services.source_providers.create_collector(current)
        assert isinstance(collector, DirectCollector)
        return running(collector)

    with open_harness(database, owner_management_service=services.owner_management) as harness:
        yield harness, f"/nodes/{target}/management/settings/{setting}", connect


async def read(harness: Harness, base: str) -> dict[str, Any]:
    return await receipt(harness, post(harness, base + "/reads", {"source_id": SOURCE}, 202))


def edit(seen: dict[str, Any], value: int, typed: str | None = CONFIRM) -> dict[str, Any]:
    revision = seen["reading"]["revision"]
    return {"source_id": SOURCE, "revision": revision, "value": value, "confirmation": typed}


def test_a_preset_needs_a_typed_confirmation_and_survives_an_interrupted_write(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The pause between two changes has its own test.
    monkeypatch.setattr("bunnyui.storage.owner_management.RADIO_INTERVAL", timedelta(0))

    async def check() -> None:
        async with (
            AccessRadio() as radio,
            managed(database, tmp_path, radio, "preset") as (harness, base, connect),
        ):
            ready = partial(qualified, database, harness, base)
            before = LoRa()
            before.CopyFrom(radio.lora)
            async with connect() as current:
                await eventually(ready)
                assert "earlier preset" in harness.read(base + "/enrollment")["note"]
                enroll(harness, base, True)
                seen = await read(harness, base)
                assert (seen["reading"]["value"], seen["reading"]["text"]) == (0, "Long Fast")
                words = harness.read(base)["form"]
                assert words["confirm"] == CONFIRM and words["recovery"]
                for typed in (None, "", "0000"):
                    refused = post(harness, base + "/changes", edit(seen, 4, typed), 422)
                    assert refused["code"] == "owner_confirmation_required"
                assert radio.requests == ["get_config_request"]
                typed = f" {CONFIRM.upper()} "
                saved = await receipt(
                    harness, post(harness, base + "/changes", edit(seen, 4, typed), 202)
                )
                assert (saved["state"], saved["reading"]["text"]) == ("verified", "Medium Fast")
                # The connection ends after the radio saved the next change.
                radio.disconnect_after_write = True
                job = post(harness, base + "/changes", edit(saved, 6), 202)
                await asyncio.wait_for(asyncio.shield(current), 8)
                lost = await receipt(harness, job)
                assert (lost["state"], lost["reading"]) == ("unknown", None)
                assert radio.lora.modem_preset == LoRa.SHORT_FAST
            radio.disconnect_after_write = False
            async with connect():
                await eventually(ready)
                # Nothing repeats the write. A new read shows what the radio kept.
                assert radio.requests.count("set_config") == 2
                again = await read(harness, base)
                assert again["reading"]["text"] == "Short Fast"
                restored = await receipt(
                    harness, post(harness, base + "/changes", edit(again, 0), 202)
                )
                assert restored["state"] == "verified" and radio.lora == before

    asyncio.run(check())


@pytest.mark.parametrize("case", ["restarted", "silent", "same-start", "another-radio"])
def test_a_restart_counts_only_with_the_same_radio_and_a_new_start(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    monkeypatch.setattr("bunnyui.storage.owner_management.RESTART_DELAY", timedelta(0))
    monkeypatch.setattr("bunnyui.runtime.direct_source.RESTART_PROBE_SECONDS", 1.0)

    async def check() -> None:
        async with (
            AccessRadio() as radio,
            managed(database, tmp_path, radio, "restart") as (harness, base, connect),
        ):
            async with connect() as current:
                await eventually(partial(qualified, database, harness, base))
                enroll(harness, base, True)
                seen = await read(harness, base)
                assert seen["reading"]["text"] == "42 starts"
                job = post(harness, base + "/changes", edit(seen, 43), 202)
                path = "/management/operations/" + job["id"]
                await eventually(lambda: harness.read(path)["state"] == "restarting")
                if case == "silent":
                    # The board restarts after the first probe, and its connection stays open.
                    before = radio.probes
                    await eventually(lambda: radio.probes > before)
                    radio.starts += 1
                else:
                    await radio.disappear()
                await asyncio.wait_for(asyncio.shield(current), 8)
            if case == "restarted":
                radio.starts += 1
            elif case == "another-radio":
                radio.node, radio.starts = LOCAL + 1, 43
            if case != "silent":
                await radio.listen()
            async with connect() as current:
                if case == "another-radio":
                    # The port now belongs to another radio, so nobody may check or settle it.
                    await asyncio.wait_for(asyncio.shield(current), 8)
                    assert harness.read(path)["state"] == "restarting"
                    monkeypatch.setattr(
                        "bunnyui.storage.owner_operations.RESTART_LIFE", timedelta(0)
                    )
                    lost = harness.read(path)
                    assert (lost["state"], lost["code"]) == ("unknown", "owner_operation_expired")
                    return
                await eventually(partial(qualified, database, harness, base))
                saved = await receipt(harness, job)
            assert radio.requests.count("reboot_seconds") == 1
            if case in ("restarted", "silent"):
                assert (saved["state"], saved["reading"]["text"]) == ("verified", "43 starts")
            else:
                assert (saved["state"], saved["code"]) == ("rejected", "owner_readback_mismatch")

    asyncio.run(check())
