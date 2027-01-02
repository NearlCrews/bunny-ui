"""An owned stand-in for a Meshtastic app. It speaks the client protocol over TCP."""

import asyncio
from collections.abc import Callable
from typing import Self

from bunnyui_meshtastic.client_requests import BROADCAST
from bunnyui_meshtastic.client_snapshot import CONFIG_ONLY_NONCE, NODES_ONLY_NONCE
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, mesh_pb2, portnums_pb2
from bunnyui_meshtastic_direct.framing import FrameDecoder, frame


async def eventually(predicate: Callable[[], bool], timeout: float = 30) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


class App:
    def __init__(self, port: int) -> None:
        self.port = port
        self.received: list[mesh_pb2.FromRadio] = []
        self.closed = False
        self._reading: asyncio.Task[None] | None = None

    async def __aenter__(self) -> Self:
        reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)
        self._reading = asyncio.create_task(self._read(reader))
        return self

    async def __aexit__(self, *_: object) -> None:
        assert self._reading is not None
        self._reading.cancel()
        await asyncio.gather(self._reading, return_exceptions=True)
        self.writer.close()

    async def _read(self, reader: asyncio.StreamReader) -> None:
        decoder = FrameDecoder()
        try:
            while chunk := await reader.read(65536):
                for body in decoder.feed(chunk):
                    self.received.append(mesh_pb2.FromRadio.FromString(body))
        except OSError:
            pass
        self.closed = True

    async def write(self, message: mesh_pb2.ToRadio) -> None:
        self.writer.write(frame(message.SerializeToString()))
        await self.writer.drain()

    async def handshake(self) -> None:
        """The two stages of both pinned apps."""
        for nonce in (CONFIG_ONLY_NONCE, NODES_ONLY_NONCE):
            await self.write(mesh_pb2.ToRadio(heartbeat=mesh_pb2.Heartbeat()))
            await self.write(mesh_pb2.ToRadio(want_config_id=nonce))
            await eventually(lambda nonce=nonce: self.completed(nonce))

    def completed(self, nonce: int) -> bool:
        return any(item.config_complete_id == nonce for item in self.received)

    async def text(
        self, body: str, packet_id: int, *, to: int = BROADCAST, want_ack: bool = True
    ) -> None:
        packet = mesh_pb2.MeshPacket(id=packet_id, to=to, want_ack=want_ack)
        packet.decoded.portnum = portnums_pb2.TEXT_MESSAGE_APP
        packet.decoded.payload = body.encode()
        await self.write(mesh_pb2.ToRadio(packet=packet))

    async def request(self, port: portnums_pb2.PortNum, packet_id: int, to: int) -> None:
        packet = mesh_pb2.MeshPacket(id=packet_id, to=to, want_ack=True)
        packet.decoded.portnum = port
        packet.decoded.want_response = True
        await self.write(mesh_pb2.ToRadio(packet=packet))

    async def admin(self, message: admin_pb2.AdminMessage, packet_id: int, own: int) -> None:
        packet = mesh_pb2.MeshPacket(id=packet_id, to=own, want_ack=True)
        packet.decoded.portnum = portnums_pb2.ADMIN_APP
        packet.decoded.payload = message.SerializeToString()
        packet.decoded.want_response = True
        await self.write(mesh_pb2.ToRadio(packet=packet))

    def texts(self) -> list[str]:
        return [
            item.packet.decoded.payload.decode()
            for item in self.received
            if item.packet.decoded.portnum == portnums_pb2.TEXT_MESSAGE_APP
        ]

    def notices(self) -> list[str]:
        return [
            item.clientNotification.message
            for item in self.received
            if item.HasField("clientNotification")
        ]

    def results(self, packet_id: int) -> list[int]:
        """The routing results of one request, in order."""
        return [
            mesh_pb2.Routing.FromString(item.packet.decoded.payload).error_reason
            for item in self.received
            if item.packet.decoded.portnum == portnums_pb2.ROUTING_APP
            and item.packet.decoded.request_id == packet_id
        ]

    def queued(self, packet_id: int) -> bool:
        return any(
            item.HasField("queueStatus") and item.queueStatus.mesh_packet_id == packet_id
            for item in self.received
        )

    def nodes(self) -> set[int]:
        return {item.node_info.num for item in self.received if item.HasField("node_info")}
