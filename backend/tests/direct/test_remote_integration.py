"""One connected radio, one that accepts it as an administrator, and one that refuses it."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from bunnyui.domain.command_routing import Operation
from bunnyui.domain.observations import utc_now
from bunnyui.domain.owner_management import OwnerQualification
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import mesh_node_id
from bunnyui.runtime.composition import compose
from bunnyui.runtime.direct_source import DirectCollector
from bunnyui.storage.command_tables import CommandRadioPacingRow
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.source_tables import NodeIdentityRow
from bunnyui_meshtastic.generated.meshtastic import (
    admin_pb2,
    config_pb2,
    mesh_pb2,
    portnums_pb2,
)

from backend.tests.commands.test_command_gateway import prepared, submit
from backend.tests.direct.fake_gateway import LOCAL, NEIGHBOR, PEER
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
FIRMWARE = "2.8.3.65961e2"
KEYS = {PEER: b"p" * 32, NEIGHBOR: b"n" * 32}
SESSION = b"fiction."


class RemoteMesh(OwnerRadio):
    """PEER lists the connected radio as an administrator. NEIGHBOR does not."""

    def __init__(self) -> None:
        super().__init__(disconnect_after_write=False)
        self.owners = {
            number: mesh_pb2.User(id=f"!{number:08x}", long_name="Ridge", public_key=key)
            for number, key in KEYS.items()
        }
        self.remote: list[tuple[int, str]] = []
        self.impostor = False
        self.silent_after_write = False
        # The target restarts after a change, so its first check gets no answer.
        self.restarts_after_write = False
        self.quiet = False
        self.changed_at = utc_now()
        self.probes = 0

    def _handshake(self, nonce: int) -> list[mesh_pb2.FromRadio]:
        self.probes += 1
        frames = super()._handshake(nonce)
        end = next(i for i, value in enumerate(frames) if value.HasField("config_complete_id"))
        for value in frames:
            if value.HasField("node_info") and value.node_info.num == PEER:
                value.node_info.user.CopyFrom(self.owners[PEER])
        other = mesh_pb2.NodeInfo(num=NEIGHBOR, user=self.owners[NEIGHBOR])
        lora = config_pb2.Config.LoRaConfig(hop_limit=3, tx_enabled=True)
        return [
            *frames[:end],
            mesh_pb2.FromRadio(node_info=other),
            mesh_pb2.FromRadio(config=config_pb2.Config(lora=lora)),
            mesh_pb2.FromRadio(channel={"index": 0, "role": 1, "settings": {"name": "Fictional"}}),
            *frames[end:],
        ]

    def _frame(self, request: mesh_pb2.MeshPacket, sender: int) -> mesh_pb2.FromRadio:
        frame = mesh_pb2.FromRadio()
        frame.packet.id = 70_000 + len(self.remote)
        frame.packet.to = LOCAL
        setattr(frame.packet, "from", sender)
        frame.packet.decoded.request_id = request.id
        if sender == LOCAL:
            frame.packet.transport_mechanism = mesh_pb2.MeshPacket.TRANSPORT_INTERNAL
        else:
            frame.packet.rx_rssi = -90
            frame.packet.transport_mechanism = mesh_pb2.MeshPacket.TRANSPORT_LORA
        return frame

    async def on_command(self, writer: asyncio.StreamWriter, packet: mesh_pb2.MeshPacket) -> None:
        if packet.to == LOCAL:
            await super().on_command(writer, packet)
            return
        if packet.decoded.portnum == portnums_pb2.TRACEROUTE_APP:
            self.remote.append((packet.to, "traceroute"))
            return
        assert packet.pki_encrypted and packet.public_key == KEYS[packet.to]
        admin = admin_pb2.AdminMessage.FromString(packet.decoded.payload)
        variant = str(admin.WhichOneof("payload_variant"))
        self.remote.append((packet.to, variant))
        # The connected radio hears its own packet repeated, and reports that first.
        heard = self._frame(packet, LOCAL)
        heard.packet.decoded.portnum = portnums_pb2.ROUTING_APP
        heard.packet.decoded.payload = mesh_pb2.Routing(
            error_reason=mesh_pb2.Routing.NONE
        ).SerializeToString()
        if self.quiet:
            await self.reply(writer, [heard])
            return
        answer = self._frame(packet, packet.to)
        routing, response = mesh_pb2.Routing(), admin_pb2.AdminMessage(session_passkey=SESSION)
        if packet.to == NEIGHBOR:
            routing.error_reason = mesh_pb2.Routing.ADMIN_PUBLIC_KEY_UNAUTHORIZED
        elif variant == "get_device_metadata_request":
            response.get_device_metadata_response.CopyFrom(
                mesh_pb2.DeviceMetadata(firmware_version=FIRMWARE, hw_model=mesh_pb2.PORTDUINO)
            )
        elif variant == "get_owner_request" and self.restarts_after_write:
            if self.remote[-2][1] == "set_owner":
                self.restarts_after_write = False
                lost = self._frame(packet, LOCAL)
                lost.packet.decoded.portnum = portnums_pb2.ROUTING_APP
                lost.packet.decoded.payload = mesh_pb2.Routing(
                    error_reason=mesh_pb2.Routing.MAX_RETRANSMIT
                ).SerializeToString()
                await self.reply(writer, [heard, lost])
                return
            response.get_owner_response.CopyFrom(self.owners[PEER])
        elif variant == "get_owner_request":
            response.get_owner_response.CopyFrom(self.owners[PEER])
        else:
            assert variant == "set_owner" and admin.session_passkey == SESSION
            self.owners[PEER].CopyFrom(admin.set_owner)
            self.changed_at = utc_now()
            if self.silent_after_write:
                await self.reply(writer, [heard])
                return
            routing.error_reason = mesh_pb2.Routing.NONE
        if response.WhichOneof("payload_variant") is None:
            answer.packet.decoded.portnum = portnums_pb2.ROUTING_APP
            answer.packet.decoded.payload = routing.SerializeToString()
            await self.reply(writer, [heard, answer])
            return
        answer.packet.decoded.portnum = portnums_pb2.ADMIN_APP
        answer.packet.decoded.payload = response.SerializeToString()
        answer.packet.pki_encrypted, answer.packet.public_key = True, KEYS[PEER]
        frames = [heard, answer]
        if self.impostor:
            # Another radio answers first, in the target's name but with its own key.
            forged = mesh_pb2.FromRadio()
            forged.CopyFrom(answer)
            forged.packet.public_key = KEYS[NEIGHBOR]
            lie = admin_pb2.AdminMessage(get_owner_response=self.owners[NEIGHBOR])
            lie.get_owner_response.long_name = "Impostor"
            forged.packet.decoded.payload = lie.SerializeToString()
            frames.insert(1, forged)
        await self.reply(writer, frames)


@asynccontextmanager
async def connected(
    database: Database, directory: Path, mesh: RemoteMesh, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[tuple[Harness, RuntimeSource]]:
    """Connect the application to the fictional mesh. Yield the start of each target's path."""
    monkeypatch.setattr("bunnyui.storage.owner_management.RADIO_INTERVAL", timedelta(0))
    source = seed(database, mesh.port).start_generation(SOURCE, 2)
    with database.session() as session:
        session.get_one(RuntimeState, 1).transmissions_paused = False
    _, context = prepare(database, directory, source, "tcp")
    sender = OwnerQualification("tcp", mesh_pb2.PORTDUINO, FIRMWARE, 0)
    config = replace(
        context.config,
        tested_radios={"remote": {sender: None, replace(sender, transport="mesh"): None}},
    )
    services = compose(config, database)
    collector = services.source_providers.create_collector(replace(context, config=config))
    assert isinstance(collector, DirectCollector)
    with open_harness(database, owner_management_service=services.owner_management) as harness:
        async with running(collector):
            yield harness, source


def setting(network: str, number: int) -> str:
    return f"/nodes/{mesh_node_id(network, number)}/management/settings/remote"


async def read(harness: Harness, base: str) -> dict[str, Any]:
    return await receipt(harness, post(harness, base + "/reads", {"source_id": SOURCE}, 202))


@pytest.mark.parametrize("case", ["verified", "impostor", "restarted", "lost-reply"])
def test_a_remote_name_is_read_changed_and_read_back(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    monkeypatch.setattr("bunnyui.runtime.virtual_node_source.APPLY_SECONDS", 0.1)

    async def check() -> None:
        async with (
            RemoteMesh() as mesh,
            connected(database, tmp_path, mesh, monkeypatch) as (harness, source),
        ):
            mesh.impostor = case == "impostor"
            mesh.restarts_after_write = case == "restarted"
            base = setting(source.settings.network_id, PEER)
            await eventually(partial(qualified, database, harness, base))
            access = harness.read(base + "/enrollment")
            assert access["source_id"] == SOURCE and KEYS[PEER].hex()[:8] in access["note"]
            assert mesh.remote == []
            enroll(harness, base, True)
            seen = await read(harness, base)
            assert (seen["state"], seen["reading"]["value"]) == ("verified", "Ridge"), seen
            assert seen["reading"]["blocked"] is None
            edit = {
                "source_id": SOURCE,
                "revision": seen["reading"]["revision"],
                "value": "Summit",
            }
            mesh.silent_after_write = case == "lost-reply"
            if mesh.silent_after_write:
                monkeypatch.setattr("bunnyui.runtime.setting_driver.REMOTE_EXCHANGE_SECONDS", 1)
            saved = await receipt(harness, post(harness, base + "/changes", edit, 202))
            writes = [variant for _, variant in mesh.remote if variant == "set_owner"]
            assert len(writes) == 1 and mesh.owners[PEER].long_name == "Summit"
            if case == "lost-reply":
                assert (saved["state"], saved["code"]) == ("unknown", "owner_remote_silent")
                assert saved["reading"] is None
            else:
                assert (saved["state"], saved["reading"]["value"]) == ("verified", "Summit"), saved
                # Every request over the mesh starts the pause of the connected radio again.
                with database.session() as session:
                    pacing = session.get_one(CommandRadioPacingRow, f"!{LOCAL:08x}")
                    assert pacing.last_send_at and pacing.last_send_at > mesh.changed_at
            # The connected radio has no new settings, so BunnyUI does not read them again.
            await asyncio.sleep(1)
            assert mesh.probes == 1
            # The connected radio itself was never asked for anything.
            assert mesh.requests == [] and mesh.owner.long_name == "Meadow"

    asyncio.run(check())


def test_a_refusal_a_changed_key_and_a_connected_radio_stay_closed(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        async with (
            RemoteMesh() as mesh,
            connected(database, tmp_path, mesh, monkeypatch) as (harness, source),
        ):
            network = source.settings.network_id
            base = setting(network, NEIGHBOR)
            await eventually(partial(qualified, database, harness, base))
            enroll(harness, base, True)
            refused = await read(harness, base)
            assert (refused["state"], refused["code"]) == ("rejected", "owner_remote_unauthorized")
            assert "administrator" in refused["explanation"]
            # A new key belongs to a radio that the owner never approved.
            with database.session() as session:
                node = session.get_one(NodeIdentityRow, mesh_node_id(network, NEIGHBOR))
                node.public_key = b"x" * 32
            assert harness.read(base)["available"] is False
            sent = len(mesh.remote)
            again = post(harness, base + "/reads", {"source_id": SOURCE}, 409)
            assert again["code"] == "owner_enrollment_mismatch" and len(mesh.remote) == sent
            local = harness.read(setting(network, LOCAL) + "/enrollment")
            assert (local["qualified"], local["reason"]) == (False, "owner_remote_connected")

    asyncio.run(check())


def test_an_ordinary_request_leaves_while_a_remote_radio_stays_quiet(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        monkeypatch.setattr("bunnyui.domain.command_pacing.RADIO_INTERVAL", timedelta(seconds=1))
        async with (
            RemoteMesh() as mesh,
            connected(database, tmp_path, mesh, monkeypatch) as (harness, source),
        ):
            mesh.quiet = True
            base = setting(source.settings.network_id, PEER)
            await eventually(partial(qualified, database, harness, base))
            service = await prepared(database, source)
            enroll(harness, base, True)
            job = post(harness, base + "/reads", {"source_id": SOURCE}, 202)
            await eventually(lambda: bool(mesh.remote))
            submit(service, source, Operation.TRACEROUTE)
            await eventually(lambda: mesh.remote[-1] == (PEER, "traceroute"))
            assert harness.read("/management/operations/" + job["id"])["state"] == "reading"

    asyncio.run(check())
