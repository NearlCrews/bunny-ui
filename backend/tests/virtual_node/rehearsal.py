"""Serve virtual nodes over one fake radio, so that a person can connect a real app.

    BUNNY_UI_TEST_DATABASE_CONFIG=<fixture>/connection.json \\
      uv run --locked python -m backend.tests.virtual_node.rehearsal --directory <empty directory>

It runs the real supervisor, source process, and session service on an owned database schema.
The radio, its nodes, and every message are fictional. Nothing here can reach a real radio.
Commands arrive as lines on `control.sock` in the directory: `status`, `say <text>`, `lose`,
`return`, `cut`, `open`, `quiet`, `answer`, `allow`, and `stop`.
"""

import argparse
import asyncio
import json
import os
from pathlib import Path
from threading import Event

from bunnyui.domain.observations import utc_now
from bunnyui.domain.virtual_nodes import VirtualNodeSettings
from bunnyui.runtime.config import Config
from bunnyui.runtime.source_supervisor import SourceSupervisor
from bunnyui.runtime.virtual_node_process import VirtualNodeKeeper
from bunnyui.storage.commands import PostgresCommandRepository
from bunnyui.storage.database import Database
from bunnyui.storage.projector import Projector
from bunnyui.storage.virtual_nodes import PostgresVirtualNodeRepository
from bunnyui_meshtastic.cached_packets import cached_packet_id
from bunnyui_meshtastic.generated.meshtastic import (
    admin_pb2,
    config_pb2,
    mesh_pb2,
    portnums_pb2,
    telemetry_pb2,
)
from sqlalchemy import text

from backend.tests.conftest import isolated_database
from backend.tests.direct.fake_gateway import LOCAL, NEIGHBOR, PEER
from backend.tests.direct.test_runtime import SOURCE, observation_key_file, seed

from .test_radio_sessions import WIFI, AppRadio, DatabasePath

KEYS = {LOCAL: b"\x11" * 32, PEER: b"\x22" * 32}


class RehearsalRadio(AppRadio):
    """Answers a person like a small, quiet, and entirely fictional mesh."""

    def __init__(self) -> None:
        super().__init__()
        self.next_id = 7000

    def _handshake(self, nonce: int) -> list[mesh_pb2.FromRadio]:
        values = super()._handshake(nonce)
        for value in values:
            if value.HasField("node_info"):
                info = value.node_info
                info.user.short_name = "GATE" if info.num == LOCAL else "RIDG"
                info.user.long_name = (
                    "Fictional Gateway" if info.num == LOCAL else "Fictional Ridge"
                )
                info.user.public_key = KEYS[info.num]
            elif value.HasField("metadata"):
                # An app offers the network settings only for a radio that has Wi-Fi.
                value.metadata.hasWifi = True
            elif value.config.HasField("lora"):
                # Without a region, an app asks its person to set up the radio first.
                value.config.lora.region = config_pb2.Config.LoRaConfig.US
                value.config.lora.use_preset = True
        other = mesh_pb2.NodeInfo(num=NEIGHBOR)
        other.user.id = f"!{NEIGHBOR:08x}"
        other.user.long_name, other.user.short_name = "Fictional Valley", "VALE"
        values.insert(4, mesh_pb2.FromRadio(node_info=other))
        heard = int(utc_now().timestamp()) - 60
        for value in values:
            if value.HasField("packet"):
                # The firmware gives a rebuilt packet the time that its node was last heard.
                value.packet.rx_time = heard
                value.packet.id = cached_packet_id(PEER, heard, value.packet.decoded.portnum)
            elif value.HasField("node_info") and value.node_info.num != LOCAL:
                # The iPhone app labels a node without this mark, and can hide one heard long ago.
                value.node_info.heard_on_current_lora = True
                value.node_info.last_heard = heard
        # The iPhone app ignores a channel list that does not have all eight slots of a real radio.
        slot = next(index for index, value in enumerate(values) if value.HasField("channel"))
        values[slot + 1 : slot + 1] = [
            mesh_pb2.FromRadio(channel={"index": index, "settings": {}}) for index in range(1, 8)
        ]
        return values

    async def on_command(self, writer: asyncio.StreamWriter, packet: mesh_pb2.MeshPacket) -> None:
        await super().on_command(writer, packet)
        port, body = packet.decoded.portnum, b""
        if not self.answering or packet.to == LOCAL:
            return
        if port == portnums_pb2.TEXT_MESSAGE_APP and not packet.decoded.emoji:
            body = f"Heard {len(packet.decoded.payload)} bytes".encode()
        elif not packet.decoded.want_response:
            return
        elif port == portnums_pb2.POSITION_APP:
            body = mesh_pb2.Position(
                latitude_i=420000000, longitude_i=-830000000, precision_bits=13
            ).SerializeToString()
        elif port == portnums_pb2.TELEMETRY_APP:
            metrics = telemetry_pb2.DeviceMetrics(battery_level=81, voltage=4.0)
            body = telemetry_pb2.Telemetry(device_metrics=metrics).SerializeToString()
        elif port == portnums_pb2.TRACEROUTE_APP:
            body = mesh_pb2.RouteDiscovery(
                route=[NEIGHBOR], snr_towards=[20, 16], route_back=[NEIGHBOR], snr_back=[18, 12]
            ).SerializeToString()
        elif port == portnums_pb2.NODEINFO_APP:
            body = mesh_pb2.User(
                id=f"!{PEER:08x}", long_name="Fictional Ridge", short_name="RIDG",
                public_key=KEYS[PEER],
            ).SerializeToString()  # fmt: skip
        await asyncio.sleep(1)
        self.next_id += 1
        answer = self.live_packet(port, body, self.next_id)
        if packet.to != 0xFFFFFFFF:
            answer.packet.to = LOCAL
            if packet.pki_encrypted:
                answer.packet.pki_encrypted, answer.packet.public_key = True, KEYS[PEER]
        if port != portnums_pb2.TEXT_MESSAGE_APP:
            answer.packet.decoded.request_id = packet.id
        await self.send(answer)

    def received(self) -> list[dict[str, object]]:
        """What reached the radio. Every text in a rehearsal is fictional."""
        return [
            {
                "id": item.id,
                "to": f"!{item.to:08x}",
                "port": portnums_pb2.PortNum.Name(item.decoded.portnum),
                "channel": item.channel,
                "hop_limit": item.hop_limit,
                "encrypted_direct": item.pki_encrypted,
                "size": len(item.decoded.payload),
                "text": item.decoded.payload.decode()
                if item.decoded.portnum == portnums_pb2.TEXT_MESSAGE_APP
                else None,
                "setting": admin_pb2.AdminMessage.FromString(item.decoded.payload).WhichOneof(
                    "payload_variant"
                )
                if item.decoded.portnum == portnums_pb2.ADMIN_APP
                else None,
            }
            for item in self.packets
        ]


def project(database: Database, stop: Event) -> None:
    """Record the nodes that the radio reports, as the projector role does."""
    with Projector(database) as projector:
        while not stop.wait(0.2):
            projector.run_once()


async def rehearse(database: Database, directory: Path, port: int, lan: str | None) -> None:
    url = database.engine.url
    with database.session() as session:
        schema = session.scalar(text("SELECT current_schema()"))
    assert isinstance(schema, str) and url.host is not None and url.port is not None
    stopped, stop = asyncio.Event(), Event()
    with DatabasePath(url.host, url.port) as path:
        async with RehearsalRadio() as radio:
            seed(database, radio.port)
            nodes = PostgresVirtualNodeRepository(database)
            for index, (name, target) in enumerate(
                (("Fictional gateway", None), ("Fictional ridge", f"!{PEER:08x}"))
            ):
                settings = VirtualNodeSettings(
                    name, SOURCE, port + index, target, enabled=True, lan=lan is not None
                )
                nodes.create(settings, "fixture", f"create-{index}")
            commands = PostgresCommandRepository(database)
            control_state = commands.control()
            commands.set_paused(
                False, control_state.revision, "fixture", "resume", control_state.epoch
            )
            reached = Database(url.set(host="127.0.0.1", port=path.port), schema=schema)
            config = Config(
                reached.engine.url,
                "unused",
                fixture_mode=False,
                runtime_dir=directory,
                observation_fingerprint_key_file=observation_key_file(directory),
                virtual_node_lan_address=lan,
            )
            supervisor = SourceSupervisor(config, reached)
            keeper = VirtualNodeKeeper(config, reached, lambda: supervisor.acquired_before)

            async def command(line: str) -> object:
                name, _, value = line.strip().partition(" ")
                if name == "say":
                    radio.next_id += 1
                    await radio.say(value, radio.next_id)
                elif name == "lose":
                    await radio.disappear()
                elif name == "return":
                    await radio.listen()
                elif name == "cut":
                    path.cut()
                elif name == "open":
                    path.open = True
                elif name in {"quiet", "answer"}:
                    radio.answering = name == "answer"
                elif name == "allow":
                    node = nodes.nodes()[0]
                    nodes.set_administration(
                        node.id, node.revision, True, "fixture", f"allow-{node.revision}"
                    )
                elif name == "stop":
                    stopped.set()
                elif name != "status":
                    return {"error": "unknown command"}
                return {
                    "radio_received": radio.received(),
                    "radio_connections": radio.connections,
                    "radio_kept_its_wifi_password": radio.wifi == WIFI,
                    "endpoints": [
                        {
                            "name": item.settings.name,
                            "state": item.status.state,
                            "radio_ready": item.status.radio_ready,
                            "apps": len(item.status.sessions),
                            "ready_apps": sum(app.ready for app in item.status.sessions),
                            "refused": {r.kind: r.count for r in item.status.refusals},
                        }
                        for item in await asyncio.to_thread(nodes.nodes)
                    ],
                }

            async def control(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                answer = await command((await reader.readline()).decode())
                writer.write(json.dumps(answer, indent=1).encode() + b"\n")
                await writer.drain()
                writer.close()

            keeper.start(stop)
            projecting = asyncio.create_task(asyncio.to_thread(project, database, stop))
            running = asyncio.create_task(asyncio.to_thread(supervisor.run, stop))
            server = await asyncio.start_unix_server(control, directory / "control.sock")
            print(f"Rehearsal on ports {port} and {port + 1}. No real radio is used.", flush=True)
            try:
                await stopped.wait()
            finally:
                server.close()
                stop.set()
                await running
                await projecting
                await asyncio.to_thread(keeper.join)
                reached.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--port", type=int, default=14403)
    parser.add_argument("--lan", help="one more address of this computer to listen on")
    options = parser.parse_args()
    options.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with isolated_database(os.environ["BUNNY_UI_TEST_DATABASE_CONFIG"]) as database:
        asyncio.run(rehearse(database, options.directory, options.port, options.lan))


if __name__ == "__main__":
    main()
