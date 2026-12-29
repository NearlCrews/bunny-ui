"""Fixture session semantics and bounded correlation, without a radio transport."""

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

from google.protobuf.message import DecodeError

from .generated.meshtastic import mesh_pb2, portnums_pb2
from .snapshot import Snapshot


@dataclass(frozen=True)
class Decision:
    """Replies and admitted fake-radio work, never a claim of transmission."""

    accepted: bool
    reason: str
    replies: tuple[mesh_pb2.FromRadio, ...] = ()
    outbound: mesh_pb2.MeshPacket | None = None


@dataclass
class SessionCoordinator:
    """Share one snapshot among clients and correlate only known request IDs.

    The experiment admits text and diagnostic requests into an in-memory fake
    queue. Production admission, pacing, durable command storage, and permissions
    must precede real dispatch and are deliberately absent here.
    """

    snapshot: Snapshot
    clock: Callable[[], float]
    capacity: int = 128
    correlation_ttl: float = 300.0
    online: bool = True
    recording_available: bool = True
    _next_id: int = field(default=1, init=False)
    _origins: OrderedDict[int, tuple[str, float]] = field(
        default_factory=lambda: OrderedDict[int, tuple[str, float]](), init=False
    )
    _seen: OrderedDict[bytes, None] = field(
        default_factory=lambda: OrderedDict[bytes, None](), init=False
    )

    def __post_init__(self) -> None:
        if self.capacity < 1 or self.correlation_ttl <= 0:
            raise ValueError("correlation bounds must be positive")

    def _expire(self) -> None:
        cutoff = self.clock() - self.correlation_ttl
        expired = [key for key, (_, at) in self._origins.items() if at <= cutoff]
        for key in expired:
            del self._origins[key]

    def _reject(self, reason: str, packet_id: int = 0) -> Decision:
        replies: tuple[mesh_pb2.FromRadio, ...] = ()
        if packet_id:
            routing = mesh_pb2.Routing(error_reason=mesh_pb2.Routing.NOT_AUTHORIZED)
            reply = mesh_pb2.FromRadio()
            reply.packet.decoded.portnum = portnums_pb2.ROUTING_APP
            reply.packet.decoded.request_id = packet_id
            reply.packet.decoded.payload = routing.SerializeToString()
            replies = (reply,)
        return Decision(False, reason, replies)

    def handle(self, session: str, payload: bytes) -> Decision:
        """Apply a fail-closed subset of the virtual-node policy."""
        if not 1 <= len(payload) <= 512:
            return self._reject("invalid payload size")
        try:
            request = mesh_pb2.ToRadio.FromString(payload)
        except DecodeError:
            return self._reject("malformed protobuf")
        known = mesh_pb2.ToRadio()
        known.CopyFrom(request)
        known.DiscardUnknownFields()
        if known.SerializeToString(deterministic=True) != request.SerializeToString(
            deterministic=True
        ):
            return self._reject("unknown request fields require policy review")
        kind = request.WhichOneof("payload_variant")
        if kind == "want_config_id":
            if not self.online:
                return self._reject("source disconnected; snapshot is not live")
            return Decision(
                True, "snapshot replay", tuple(self.snapshot.replay(request.want_config_id))
            )
        if kind == "heartbeat":
            return Decision(
                True,
                "heartbeat",
                (
                    mesh_pb2.FromRadio(
                        queueStatus=mesh_pb2.QueueStatus(free=self.capacity, maxlen=self.capacity)
                    ),
                ),
            )
        if kind == "disconnect":
            return Decision(True, "client disconnected")
        if kind != "packet":
            return self._reject("unsupported client request, including proxy and file transfer")
        packet = request.packet
        if not packet.HasField("decoded"):
            return self._reject("opaque client packets cannot be inspected", packet.id)
        port = packet.decoded.portnum
        if port == portnums_pb2.ADMIN_APP:
            return self._reject("administration is disabled in this experiment", packet.id)
        if port not in {
            portnums_pb2.TEXT_MESSAGE_APP,
            portnums_pb2.POSITION_APP,
            portnums_pb2.TELEMETRY_APP,
            portnums_pb2.TRACEROUTE_APP,
        }:
            return self._reject("port is not admitted", packet.id)
        if port != portnums_pb2.TEXT_MESSAGE_APP and (
            not packet.decoded.want_response or packet.decoded.payload
        ):
            return self._reject("only empty diagnostic requests are admitted", packet.id)
        if not self.online or not self.recording_available:
            return self._reject("source or command recording is unavailable", packet.id)
        self._expire()
        if len(self._origins) >= self.capacity:
            return self._reject("correlation capacity exhausted", packet.id)
        outgoing = mesh_pb2.MeshPacket()
        outgoing.CopyFrom(packet)
        # A connected physical radio supplies its own identity. Do not honor a
        # virtual client's claimed sender or forged signature.
        outgoing.ClearField("from")
        outgoing.ClearField("public_key")
        outgoing.decoded.ClearField("xeddsa_signature")
        outgoing.ClearField("xeddsa_signed")
        outgoing.ClearField("pki_encrypted")
        if outgoing.id == 0:
            while self._next_id in self._origins:
                self._next_id = self._next_id % 0xFFFFFFFF + 1
            outgoing.id = self._next_id
            self._next_id = self._next_id % 0xFFFFFFFF + 1
        elif outgoing.id in self._origins:
            return self._reject("packet ID already pending", outgoing.id)
        self._origins[outgoing.id] = (session, self.clock())
        return Decision(True, "admitted to fake radio only", outbound=outgoing)

    def recipients(self, message: mesh_pb2.FromRadio, sessions: tuple[str, ...]) -> tuple[str, ...]:
        """Route responses privately and suppress duplicate radio echoes."""
        self._expire()
        kind = message.WhichOneof("payload_variant")
        request_id = 0
        if kind == "queueStatus":
            request_id = message.queueStatus.mesh_packet_id
        elif kind == "clientNotification":
            notification = message.clientNotification
            if notification.HasField("reply_id"):
                origin = self._origins.get(notification.reply_id)
                return (origin[0],) if origin and origin[0] in sessions else ()
        elif kind == "packet":
            if message.packet.HasField("decoded"):
                request_id = message.packet.decoded.request_id
                if (
                    message.packet.decoded.portnum
                    in {
                        portnums_pb2.ADMIN_APP,
                        portnums_pb2.ROUTING_APP,
                    }
                    and not request_id
                ):
                    return ()
            key = message.packet.SerializeToString(deterministic=True)
            if key in self._seen:
                return ()
            self._seen[key] = None
            if len(self._seen) > self.capacity:
                self._seen.popitem(last=False)
        elif kind not in {"queueStatus", "clientNotification"}:
            # Configuration updates and opaque unknown sections need a separate
            # redaction path; never broadcast them accidentally.
            return ()
        if request_id:
            origin = self._origins.get(request_id)
            return (origin[0],) if origin and origin[0] in sessions else ()
        return sessions

    def close(self, session: str) -> None:
        """Remove correlations so a reused session name cannot inherit replies."""
        for key in [key for key, (owner, _) in self._origins.items() if owner == session]:
            del self._origins[key]
