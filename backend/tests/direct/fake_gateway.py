"""Owned loopback gateway with independently controllable radio backend replies."""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta
from typing import Self

from bunnyui.domain.observations import utc_now
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2, portnums_pb2
from bunnyui_meshtastic_direct.framing import FrameDecoder, frame

LOCAL = 0xAABBCCDD
PEER = 0x12345678
NEIGHBOR = 0x87654321


@dataclass(frozen=True)
class Outbound:
    connection: int
    variant: str | None
    nonce: int | None


class FakeGateway:
    def __init__(self, *, live_once: bool = True) -> None:
        self.live_once = live_once
        self.backend_answers = True
        self.identity = LOCAL
        self.server: asyncio.Server | None = None
        self.port = 0
        self.connections = 0
        self.completed = 0
        self.noise_sent = 0
        self.outbound: list[Outbound] = []
        self.writers: set[asyncio.StreamWriter] = set()
        self.tasks: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> Self:
        await self.listen()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.disappear()
        for task in tuple(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def listen(self) -> None:
        self.server = await asyncio.start_server(self._connection, "127.0.0.1", self.port)
        self.port = self.server.sockets[0].getsockname()[1]

    async def disappear(self) -> None:
        server, self.server = self.server, None
        if server is not None:
            server.close()
            server.close_clients()
        for writer in tuple(self.writers):
            writer.close()
            with suppress(ConnectionError, OSError):
                await writer.wait_closed()
        if server is not None:
            await asyncio.wait_for(server.wait_closed(), 2)

    async def send(self, message: mesh_pb2.FromRadio) -> None:
        encoded = frame(message.SerializeToString())
        for writer in tuple(self.writers):
            if not writer.is_closing():
                writer.write(encoded)
                await writer.drain()

    @staticmethod
    def live_packet(
        port: portnums_pb2.PortNum, payload: bytes, packet_id: int
    ) -> mesh_pb2.FromRadio:
        packet = mesh_pb2.MeshPacket(
            id=packet_id,
            to=0xFFFFFFFF,
            # One-second plausible radio clock lead avoids an authored frame
            # straddling a host second while its catalog is being consumed.
            rx_time=int(utc_now().timestamp()) + 1,
            rx_rssi=-70,
            rx_snr=9,
            hop_start=3,
            hop_limit=3,
            transport_mechanism=mesh_pb2.MeshPacket.TRANSPORT_LORA,
        )
        setattr(packet, "from", PEER)
        packet.decoded.portnum = port
        packet.decoded.payload = payload
        return mesh_pb2.FromRadio(packet=packet)

    async def noise(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.send(
                    mesh_pb2.FromRadio(queueStatus=mesh_pb2.QueueStatus(free=2, maxlen=2))
                )
                await self.send(
                    self.live_packet(
                        portnums_pb2.NODEINFO_APP,
                        mesh_pb2.User(
                            id=f"!{PEER:08x}", long_name="Unrelated fixture traffic"
                        ).SerializeToString(),
                        500 + self.noise_sent,
                    )
                )
                self.noise_sent += 1
            except ConnectionError, OSError:
                return
            await asyncio.sleep(0.05)

    async def reply(self, writer: asyncio.StreamWriter, messages: list[mesh_pb2.FromRadio]) -> None:
        writer.write(b"".join(frame(value.SerializeToString()) for value in messages))
        await writer.drain()

    async def on_command(self, writer: asyncio.StreamWriter, packet: mesh_pb2.MeshPacket) -> None:
        """Subclasses can model a radio's command response without changing observation fixtures."""

    async def on_proxy(
        self, writer: asyncio.StreamWriter, message: mesh_pb2.MqttClientProxyMessage
    ) -> None:
        """A proxy fixture can model firmware processing on the same physical connection."""

    def _handshake(self, nonce: int) -> list[mesh_pb2.FromRadio]:
        own = mesh_pb2.NodeInfo(num=self.identity)
        own.user.id = f"!{self.identity:08x}"
        own.user.long_name = "Fictional Radio"
        peer = mesh_pb2.NodeInfo(
            num=PEER, last_heard=int((utc_now() - timedelta(days=1)).timestamp())
        )
        peer.user.id = f"!{PEER:08x}"
        peer.user.long_name = "Fictional Cached Peer"
        peer.position.latitude_i = 420000000
        peer.position.longitude_i = -830000000
        # Source-derived replay shape, deliberately no RSSI. Independent replay-ID
        # correctness lives in the protocol golden tests rather than this gateway.
        cached = mesh_pb2.MeshPacket(
            id=900,
            to=0xFFFFFFFF,
            rx_time=peer.last_heard,
            priority=mesh_pb2.MeshPacket.BACKGROUND,
            transport_mechanism=mesh_pb2.MeshPacket.TRANSPORT_LORA,
        )
        setattr(cached, "from", PEER)
        cached.decoded.portnum = portnums_pb2.POSITION_APP
        cached.decoded.payload = peer.position.SerializeToString()
        return [
            mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=self.identity)),
            mesh_pb2.FromRadio(node_info=own),
            mesh_pb2.FromRadio(metadata=mesh_pb2.DeviceMetadata(firmware_version="2.8.3.65961e2")),
            mesh_pb2.FromRadio(node_info=peer),
            mesh_pb2.FromRadio(config_complete_id=nonce),
            mesh_pb2.FromRadio(packet=cached),
        ]

    async def _connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self.tasks.add(task)
        self.writers.add(writer)
        self.connections += 1
        number = self.connections
        decoder = FrameDecoder()
        try:
            while raw := await reader.read(1024):
                for payload in decoder.feed(raw):
                    request = mesh_pb2.ToRadio.FromString(payload)
                    variant = request.WhichOneof("payload_variant")
                    nonce = (
                        request.want_config_id
                        if variant == "want_config_id"
                        else request.heartbeat.nonce
                        if variant == "heartbeat"
                        else None
                    )
                    self.outbound.append(Outbound(number, variant, nonce))
                    if variant == "packet":
                        await self.on_command(writer, request.packet)
                    elif variant == "mqttClientProxyMessage":
                        await self.on_proxy(writer, request.mqttClientProxyMessage)
                    if variant == "want_config_id" and self.backend_answers:
                        messages = self._handshake(request.want_config_id)
                        if self.live_once:
                            self.live_once = False
                            report = mesh_pb2.NeighborInfo(
                                node_id=PEER,
                                node_broadcast_interval_secs=21600,
                                neighbors=[mesh_pb2.Neighbor(node_id=NEIGHBOR, snr=-5)],
                            )
                            messages.extend(
                                [
                                    self.live_packet(
                                        portnums_pb2.NEIGHBORINFO_APP,
                                        report.SerializeToString(),
                                        100,
                                    ),
                                    self.live_packet(
                                        portnums_pb2.NODEINFO_APP,
                                        mesh_pb2.User(
                                            id=f"!{PEER:08x}", long_name="Fictional Live Peer"
                                        ).SerializeToString(),
                                        101,
                                    ),
                                ]
                            )
                        await self.reply(writer, messages)
                        self.completed += 1
                    elif variant == "heartbeat" and self.backend_answers:
                        writer.write(
                            frame(
                                mesh_pb2.FromRadio(
                                    queueStatus=mesh_pb2.QueueStatus()
                                ).SerializeToString()
                            )
                        )
                        await writer.drain()
        except ConnectionError, OSError:
            pass
        finally:
            self.writers.discard(writer)
            writer.close()
            with suppress(ConnectionError, OSError):
                await writer.wait_closed()
            self.tasks.discard(task)

    def assert_safe_outbound(self) -> None:
        assert self.outbound
        assert all(item.variant in {"want_config_id", "heartbeat"} for item in self.outbound)
        assert all(item.nonce == 0 for item in self.outbound if item.variant == "heartbeat")
        assert all(
            item.nonce not in {0, 1, 69420, 69421}
            for item in self.outbound
            if item.variant == "want_config_id"
        )
