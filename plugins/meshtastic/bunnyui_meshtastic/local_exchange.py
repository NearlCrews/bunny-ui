"""One local settings exchange. The connector owns the link and authorizes every write."""

import hmac
import secrets
from abc import ABC, abstractmethod

from bunnyui.domain.setting_exchange import ExchangeResult
from google.protobuf.message import DecodeError, Message

from bunnyui_meshtastic.command_wire import MAX_COMMAND_FRAME, encode_packet, radio_generated
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, mesh_pb2, portnums_pb2


class LocalExchange(ABC):
    """Read a complete record, change one field of it, and wait for the radio's own answers."""

    def __init__(self, node_number: int, revision_key: bytes) -> None:
        if not 0 < node_number < 0xFFFFFFFF or len(revision_key) < 32:
            raise ValueError("invalid_owner_binding")
        self._node = node_number
        self._key = revision_key
        self._ids: set[int] = set()
        self._pending = 0
        self.write_started = False
        self.result: ExchangeResult | None = None

    @property
    def pending_id(self) -> int:
        return self._pending

    @abstractmethod
    def _request(self) -> admin_pb2.AdminMessage:
        """The read of the complete record."""

    @abstractmethod
    def _report(self, admin: admin_pb2.AdminMessage) -> tuple[bytes, ...]:
        """Use an answer to that read."""

    @abstractmethod
    def _accepted(self) -> tuple[bytes, ...]:
        """The radio accepted the write."""

    def _address(self, packet: mesh_pb2.MeshPacket) -> None:
        """Name the radio that the request is for."""
        packet.to = self._node

    def _answers(self, packet: mesh_pb2.MeshPacket) -> bool:
        """Accept only what the addressed radio itself can have sent."""
        return getattr(packet, "from") == self._node and radio_generated(packet)

    def _refused(self, packet: mesh_pb2.MeshPacket, reason: int) -> tuple[bytes, ...]:
        self._stop("radio_refused")
        return ()

    def _stop(self, code: str) -> None:
        """End without a value. After a write, nobody knows what the radio saved."""
        self.result = ExchangeResult("unknown" if self.write_started else "rejected", code=code)

    def _revision(self, record: Message) -> str:
        return hmac.digest(self._key, record.SerializeToString(deterministic=True), "sha256").hex()

    def _send(self, message: admin_pb2.AdminMessage, *, reply: bool) -> bytes:
        packet_id = secrets.randbelow(0xFFFFFFFF) + 1
        while packet_id in self._ids:
            packet_id = secrets.randbelow(0xFFFFFFFF) + 1
        self._ids.add(packet_id)
        self._pending = packet_id
        packet = mesh_pb2.MeshPacket(id=packet_id, want_ack=True)
        self._address(packet)
        packet.decoded.portnum = portnums_pb2.ADMIN_APP
        packet.decoded.want_response = reply
        packet.decoded.payload = message.SerializeToString()
        return encode_packet(packet)

    def _read(self) -> bytes:
        return self._send(self._request(), reply=True)

    def start(self) -> bytes:
        if self._pending:
            raise ValueError("owner_exchange_already_started")
        return self._read()

    def receive(self, frame: mesh_pb2.FromRadio) -> tuple[bytes, ...]:
        if (
            not self._pending
            or self.result is not None
            or frame.WhichOneof("payload_variant") != "packet"
            or frame.ByteSize() > MAX_COMMAND_FRAME
        ):
            return ()
        packet = frame.packet
        if (
            packet.to != self._node
            or packet.WhichOneof("payload_variant") != "decoded"
            or packet.decoded.request_id != self._pending
            or not self._answers(packet)
        ):
            return ()
        try:
            if packet.decoded.portnum == portnums_pb2.ROUTING_APP:
                routing = mesh_pb2.Routing.FromString(packet.decoded.payload)
                if routing.WhichOneof("variant") != "error_reason":
                    return ()
                if routing.error_reason != mesh_pb2.Routing.NONE:
                    return self._refused(packet, routing.error_reason)
                if self.write_started:
                    return self._accepted()
            elif packet.decoded.portnum == portnums_pb2.ADMIN_APP:
                return self._report(admin_pb2.AdminMessage.FromString(packet.decoded.payload))
        except DecodeError:
            pass
        return ()
