"""One local owner-name exchange. The connector owns the link and authorizes every write."""

import hmac
import secrets
from dataclasses import dataclass
from typing import Literal

from bunnyui.domain.radio_names import valid_owner_name
from google.protobuf.message import DecodeError

from bunnyui_meshtastic.command_wire import MAX_COMMAND_FRAME, encode_packet, radio_generated
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, mesh_pb2, portnums_pb2

type OwnerAction = Literal["read", "rename"]
type OwnerState = Literal["read", "verified", "mismatch", "rejected", "unknown"]


@dataclass(frozen=True)
class OwnerResult:
    state: OwnerState
    long_name: str | None = None
    revision: str | None = None
    code: str | None = None


class LocalOwnerExchange:
    def __init__(
        self,
        node_number: int,
        action: OwnerAction,
        *,
        revision_key: bytes,
        local_public_key: bytes | None = None,
        expected_revision: str | None = None,
        long_name: str | None = None,
    ) -> None:
        if not 0 < node_number < 0xFFFFFFFF or len(revision_key) < 32:
            raise ValueError("invalid_owner_binding")
        if action == "rename":
            if long_name is None or not valid_owner_name(long_name):
                raise ValueError("invalid_owner_name")
            if (
                expected_revision is None
                or len(expected_revision) != 64
                or any(char not in "0123456789abcdef" for char in expected_revision)
            ):
                raise ValueError("invalid_owner_revision")
        elif action != "read" or long_name is not None or expected_revision is not None:
            raise ValueError("invalid_owner_action")
        self._local_public_key = local_public_key
        self._node = node_number
        self._key = revision_key
        self._expected = expected_revision
        self._name = long_name
        self._ids: set[int] = set()
        self._pending = 0
        self._checking = False
        self._expected_owner: mesh_pb2.User | None = None
        self.write_started = False
        self.result: OwnerResult | None = None

    @property
    def pending_id(self) -> int:
        return self._pending

    def _send(self, message: admin_pb2.AdminMessage, *, reply: bool) -> bytes:
        packet_id = secrets.randbelow(0xFFFFFFFF) + 1
        while packet_id in self._ids:
            packet_id = secrets.randbelow(0xFFFFFFFF) + 1
        self._ids.add(packet_id)
        self._pending = packet_id
        packet = mesh_pb2.MeshPacket(id=packet_id, to=self._node, want_ack=True)
        packet.decoded.portnum = portnums_pb2.ADMIN_APP
        packet.decoded.want_response = reply
        packet.decoded.payload = message.SerializeToString()
        return encode_packet(packet)

    def _read(self) -> bytes:
        return self._send(admin_pb2.AdminMessage(get_owner_request=True), reply=True)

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
            or getattr(packet, "from") != self._node
            or not radio_generated(packet)
            or packet.WhichOneof("payload_variant") != "decoded"
            or packet.decoded.request_id != self._pending
        ):
            return ()
        try:
            if packet.decoded.portnum == portnums_pb2.ROUTING_APP:
                routing = mesh_pb2.Routing.FromString(packet.decoded.payload)
                if routing.WhichOneof("variant") != "error_reason":
                    return ()
                if routing.error_reason != mesh_pb2.Routing.NONE:
                    self.result = OwnerResult(
                        "unknown" if self.write_started else "rejected", code="radio_refused"
                    )
                elif self.write_started and not self._checking:
                    self._checking = True
                    return (self._read(),)
            elif packet.decoded.portnum == portnums_pb2.ADMIN_APP:
                admin = admin_pb2.AdminMessage.FromString(packet.decoded.payload)
                if admin.WhichOneof("payload_variant") == "get_owner_response" and (
                    not self.write_started or self._checking
                ):
                    return self._owner(admin.get_owner_response)
        except DecodeError:
            pass
        return ()

    def _owner(self, owner: mesh_pb2.User) -> tuple[bytes, ...]:
        # Firmware can retain its MAC-derived User.id after adopting a different node number.
        # The bound session's own NodeInfo can identify that same owner by its public key.
        if self._local_public_key is not None:
            matches = (
                len(self._local_public_key) == 32
                and any(self._local_public_key)
                and owner.public_key == self._local_public_key
            )
        else:
            matches = owner.id.lower() == f"!{self._node:08x}"
        if not matches:
            self.result = OwnerResult(
                "unknown" if self.write_started else "rejected", code="owner_identity_mismatch"
            )
            return ()
        revision = hmac.digest(
            self._key, owner.SerializeToString(deterministic=True), "sha256"
        ).hex()
        canonical_id = owner.id == f"!{self._node:08x}"
        if self._checking:
            state = "verified" if owner == self._expected_owner else "mismatch"
            self.result = OwnerResult(state, owner.long_name, revision)
        elif self._name is None:
            self.result = OwnerResult(
                "read", owner.long_name, revision, None if canonical_id else "owner_name_read_only"
            )
        elif not canonical_id:
            self.result = OwnerResult("rejected", owner.long_name, revision, "owner_name_read_only")
        elif self._expected != revision:
            self.result = OwnerResult("rejected", owner.long_name, revision, "owner_changed")
        elif owner.long_name == self._name:
            self.result = OwnerResult("verified", owner.long_name, revision)
        else:
            update = admin_pb2.AdminMessage()
            update.set_owner.CopyFrom(owner)
            update.set_owner.long_name = self._name
            outgoing = self._send(update, reply=False)
            self._expected_owner = update.set_owner
            self.write_started = True
            return (outgoing,)
        return ()
