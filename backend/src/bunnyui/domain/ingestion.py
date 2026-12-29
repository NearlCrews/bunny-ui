"""Public normalized receive contracts without protocol or persistence dependencies."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal


@dataclass(frozen=True)
class ChannelKey:
    name: str
    key: bytes = field(repr=False)
    id: str = "configured"
    mode: Literal["aes_ctr", "aes_ccm"] = "aes_ctr"


@dataclass(frozen=True)
class BrokerMessage:
    topic: str
    payload: bytes = field(repr=False)
    received_at: datetime
    retained: bool = False


@dataclass(frozen=True)
class NodeClaim:
    native_id: int
    name: str | None = None
    short_name: str | None = None
    public_key: bytes | None = field(default=None, repr=False)
    firmware: str | None = None


@dataclass(frozen=True)
class PositionSample:
    latitude: float
    longitude: float
    precision_bits: int | None = None
    fix_time: datetime | None = None
    origin: str = "position_packet"


@dataclass(frozen=True)
class NeighborEntry:
    native_id: int
    snr_db: float | None
    # When the reporter heard it. Only the saved list of a connected radio says so.
    heard_at: datetime | None = None


@dataclass(frozen=True)
class NeighborReport:
    reporter: int
    neighbors: tuple[NeighborEntry, ...]
    interval_seconds: int | None = None


@dataclass(frozen=True)
class TelemetryValue:
    name: str
    value: float
    unit: str


POWER_STATE_METRICS = frozenset({"battery_level", "external_power"})


def metric_state_key(name: str) -> str:
    """Name the state that a metric describes, which alternative metrics can share.

    A radio reports either a charge or external power, never both. A report of one
    therefore replaces the other. Every other metric describes only itself.
    """
    return "power_state" if name in POWER_STATE_METRICS else name


@dataclass(frozen=True)
class RouteReport:
    forward: tuple[int, ...] = ()
    forward_snr_db: tuple[float | None, ...] = ()
    reverse: tuple[int, ...] = ()
    reverse_snr_db: tuple[float | None, ...] = ()
    request_id: int | None = None
    # Which hops went over MQTT, so that no radio received them. Empty if none is known to.
    forward_mqtt: tuple[bool, ...] = ()
    reverse_mqtt: tuple[bool, ...] = ()


@dataclass(frozen=True)
class PublicKeyClaim:
    """Attributes a MeshCore source reported for one full public key, not proof of them."""

    public_key: str
    name: str | None = None
    firmware: str | None = None
    role: str | None = None


@dataclass(frozen=True)
class ReceivedMessage:
    """The content of a readable text packet.

    It exists only in memory between the source and admission. No receipt, history record,
    or spool ever holds it, so nothing that is read back can have one. Admission decides
    whether a conversation stores the text.
    """

    # Known only to the radio that decoded the packet. Rules answer on this channel.
    channel_index: int | None
    text: str = field(repr=False)
    direct: bool = False
    # The packet that this one answers, or reacts to.
    reply_to: int | None = None
    tapback: bool = False
    # Public-key encryption proved the sender to the radio that decoded the packet.
    verified: bool = False


@dataclass(frozen=True)
class MeshObservation:
    """One normalized reception or report.

    MeshCore has no integer node or packet identity. Its observations leave the
    native fields unset, use packet ID 0, and identify nodes only by full public
    key. Path references are short hashes that can match several nodes.
    """

    received_at: datetime
    native_sender: int | None
    native_destination: int | None
    packet_id: int
    gateway_id: int | None
    channel: str | None
    packet_type: str
    port: int | None
    decode_state: str
    authenticity: str
    ingest_class: str
    via_mqtt: bool
    hop_start: int
    hop_limit: int
    rssi_dbm: float | None
    snr_db: float | None
    fingerprint: str
    fingerprint_kind: str
    ciphertext: bytes | None = field(default=None, repr=False)
    node_claim: NodeClaim | None = None
    position: PositionSample | None = None
    neighbors: NeighborReport | None = None
    telemetry: tuple[TelemetryValue, ...] = ()
    traceroute: RouteReport | None = None
    is_map_report: bool = False
    notes: tuple[str, ...] = ()
    key_id: str | None = None
    reported_at: datetime | None = None
    payload_bytes: int = 0
    reported_time_state: str = "absent"
    connection: str = "mqtt"
    protocol: str = "meshtastic"
    sender_key: str | None = None
    destination_key: str | None = None
    gateway_key: str | None = None
    key_claim: PublicKeyClaim | None = None
    path_refs: tuple[str, ...] = ()
    route_type: int | None = None
    # The routing hint of a packet that stayed encrypted. A later decoding needs it to choose
    # a key. It is stored only when it is known.
    channel_hash: int | None = None
    message: ReceivedMessage | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class DecodeResult:
    observation: MeshObservation | None
    reason: str | None = None


@dataclass(frozen=True)
class IngestionDelivery:
    source_id: str
    generation: int
    origin_generation: int
    network_id: str
    receipt_id: str
    observation: MeshObservation
    delayed: bool = False
    restore_epoch: str | None = None
