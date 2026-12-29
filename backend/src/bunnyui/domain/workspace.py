"""Replay evidence and bounded workspace query contracts, independent of storage."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import ClassVar, Literal

from bunnyui.domain.identity_views import LinkedIdentityScope


class WorkspaceQueryTooLarge(RuntimeError):
    """The query cannot return complete counts within its explicit read budget."""


FilterField = Literal["query", "protocol", "connection", "evidence", "source", "network", "node"]


class InvalidWorkspaceFilter(ValueError):
    """A selector is unsupported or does not identify a current catalog member."""

    def __init__(self, field: FilterField) -> None:
        self.field = field
        super().__init__("invalid workspace filter")


# These five values are the closed vocabulary for links and evidence filters.
# Reception.evidence is an open string. An observation that shows no RF reception
# carries a provenance class there instead: its ingest class, such as device_cache,
# retained, map_report, or local_report, or possible_replay or gateway_uplink (a
# gateway's own packet). Those labels are not filter values and match no filter.
EvidenceType = Literal[
    "local_reception",
    "gateway_reported_reception",
    "relayed_reception",
    "reported_neighbor",
    "traceroute",
]
# A hop of a traced route that went over MQTT. Neither radio heard the other one, so it is
# no evidence of a radio link. The map can show it, and every count and signal leaves it
# out. It is not a filter value.
MQTT_HOP = "traceroute_mqtt"
ConnectionType = Literal["serial", "bluetooth", "tcp", "mqtt"]
CONNECTION_TYPES = ("serial", "bluetooth", "tcp", "mqtt")
Freshness = Literal["fresh", "stale", "unknown"]
# How a node was last heard: directly by a connected radio, by a connected radio without
# proof that it was direct, or only through the internet.
HeardVia = Literal["direct", "indirect", "internet"]
ProtocolName = Literal["meshtastic", "meshcore"]
EVIDENCE_TYPES = (
    "local_reception",
    "gateway_reported_reception",
    "relayed_reception",
    "reported_neighbor",
    "traceroute",
)
REFERENCE_TIME = datetime(2026, 12, 23, 12, tzinfo=UTC)
NODE_LIMIT = 5000
LINK_LIMIT = 10000
TRAFFIC_LIMIT = 200
SENDER_LIMIT = 3
RECEPTION_LIMIT = 20
POSITION_LIMIT = 32
FRESHNESS_THRESHOLDS = {
    "node_seconds": 7200,
    "position_seconds": 7200,
    "reported_neighbor_seconds": 46800,
    "traceroute_seconds": 86400,
    "local_reception_seconds": 7200,
}
# A reporter keeps a heard neighbor for twice its interval, or 12 hours by default.
NEIGHBOR_CACHE_SECONDS = 43200


@dataclass(frozen=True)
class TimeRange:
    since: datetime
    until: datetime


DEFAULT_RANGE = TimeRange(REFERENCE_TIME - timedelta(days=1), REFERENCE_TIME)


@dataclass(frozen=True)
class WorkspaceFilters:
    protocol: ProtocolName | None = None
    network: str | None = None
    source: str | None = None
    connection: ConnectionType | None = None
    evidence: EvidenceType | None = None
    search: str = ""
    watched: bool | None = None
    node: str | None = None

    def __post_init__(self) -> None:
        if self.protocol is not None and self.protocol not in {"meshtastic", "meshcore"}:
            raise InvalidWorkspaceFilter("protocol")
        if self.connection is not None and self.connection not in CONNECTION_TYPES:
            raise InvalidWorkspaceFilter("connection")
        if self.evidence is not None and self.evidence not in EVIDENCE_TYPES:
            raise InvalidWorkspaceFilter("evidence")

    def validate_catalog(
        self, *, networks: frozenset[str], sources: frozenset[str], nodes: frozenset[str]
    ) -> None:
        if self.network is not None and self.network not in networks:
            raise InvalidWorkspaceFilter("network")
        if self.source is not None and self.source not in sources:
            raise InvalidWorkspaceFilter("source")
        if self.node is not None and self.node not in nodes:
            raise InvalidWorkspaceFilter("node")


@dataclass(frozen=True)
class WorkspaceQuery:
    filters: WorkspaceFilters = WorkspaceFilters()
    range: TimeRange = DEFAULT_RANGE
    use_default_range: bool = False

    def __post_init__(self) -> None:
        for value in (self.range.since, self.range.until):
            if value.tzinfo is None or value.utcoffset() != timedelta(0):
                raise ValueError("workspace timestamps must be aware UTC")
        if not timedelta(0) < self.range.until - self.range.since <= timedelta(days=31):
            raise ValueError("workspace range must be positive and at most 31 days")
        for value in (
            self.filters.protocol,
            self.filters.network,
            self.filters.source,
            self.filters.connection,
            self.filters.evidence,
            self.filters.search,
            self.filters.node,
        ):
            if value is not None and len(value) > 120:
                raise ValueError("workspace selector is too long")


@dataclass(frozen=True)
class PacketRecord:
    id: str
    protocol: ProtocolName
    network_id: str
    sender: str
    destination: str | None
    packet_id: int | None
    packet_type: str
    provenance: str


@dataclass(frozen=True)
class ReceptionRecord:
    id: str
    packet: str
    source_id: str
    receiver: str | None
    received_at: datetime
    connection: str
    ingest_class: str
    decode_state: str
    authenticity: str
    via_mqtt: bool
    rssi_dbm: float | None
    snr_db: float | None
    evidence: str
    counts_as_traffic: bool
    # A class attribute, not a field. Saved fixture payloads and the Reception DTO are
    # built from the fields, and a saved payload must stay equal across releases.
    updates_sender_last_heard: ClassVar[bool] = True


@dataclass(frozen=True)
class SharedCopyReceptionRecord(ReceptionRecord):
    """A counted reception of content that another node cached and sent again.

    It is real traffic from its original sender, but it does not show that the sender
    was active at the time. The query derives last-heard times from this distinction,
    which replay serialization does not keep.
    """

    updates_sender_last_heard: ClassVar[bool] = False


@dataclass(frozen=True)
class PositionRecord:
    id: str
    node: str
    longitude: float
    latitude: float
    precision_m: float | None
    observed_at: datetime
    origin: str
    precision_bits: int | None = None
    received_at: datetime | None = None
    fix_time: datetime | None = None
    ingest_class: str = "live"
    age_unknown: bool = False


@dataclass(frozen=True)
class LinkRecord:
    id: str
    transmitter: str
    receiver: str
    reporter: str
    source_id: str
    evidence: str
    snr_db: float | None
    observed_at: datetime
    provenance: str
    connection: str
    delivery_source_ids: tuple[str, ...] = ()
    delivery_pairs: tuple[tuple[str, str], ...] = ()
    # Declared by a neighbor reporter. Unset when unknown or for other evidence.
    report_interval_seconds: int | None = None

    @property
    def deliveries(self) -> tuple[tuple[str, str], ...]:
        """Keep legacy single-transport fixture records readable."""
        return self.delivery_pairs or tuple(
            (source, self.connection) for source in (self.delivery_source_ids or (self.source_id,))
        )


@dataclass(frozen=True)
class Coverage:
    source_id: str
    since: datetime
    until: datetime
    state: Literal["connected", "gap", "limited", "unknown"]
    note: str
    dropped_count: int = 0


@dataclass(frozen=True)
class ReplayBatch:
    packets: tuple[PacketRecord, ...] = ()
    receptions: tuple[ReceptionRecord, ...] = ()
    positions: tuple[PositionRecord, ...] = ()
    links: tuple[LinkRecord, ...] = ()
    coverage: tuple[Coverage, ...] = ()
    connections: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class PositionBounds:
    west: float
    south: float
    east: float
    north: float


@dataclass(frozen=True)
class Position:
    longitude: float
    latitude: float
    precision_m: float | None
    observed_at: datetime
    origin: str
    freshness: Freshness
    precision_bits: int | None = None
    received_at: datetime | None = None
    fix_time: datetime | None = None
    precision_bounds: PositionBounds | None = None


@dataclass(frozen=True)
class Battery:
    """The last power state that a node reported about itself."""

    # From 0 to 1. Unset while the node runs on external power.
    level: float | None
    external_power: bool
    observed_at: datetime


@dataclass(frozen=True)
class WorkspaceNode:
    id: str
    name: str
    protocol: ProtocolName
    network_id: str
    source_id: str
    watched: bool
    position: Position | None
    position_history: tuple[Position, ...]
    last_heard: datetime | None
    freshness: Freshness
    context_only: bool
    # Set only when it is another report than the position in use.
    latest_position_report: Position | None = None
    position_selection_reason: str = "latest"
    # The source that this node is the connected radio of.
    own_source_id: str | None = None
    # The identity that the node's own protocol uses, as its applications show it.
    native_id: str | None = None
    heard_via: HeardVia | None = None
    # The mean of the direct receptions. Any other signal can belong to a relay.
    heard_snr_db: float | None = None
    battery: Battery | None = None


@dataclass(frozen=True)
class WorkspaceSource:
    id: str
    name: str
    protocol: ProtocolName
    state: str
    capabilities: tuple[str, ...]
    connection: str


@dataclass(frozen=True)
class WorkspaceLink:
    id: str
    transmitter: str
    receiver: str
    reporter: str
    source_id: str
    evidence: str
    snr_db: float | None
    observed_at: datetime
    sample_count: int
    known_signal_samples: int
    freshness: Freshness
    provenance: str
    # Reports kept in history and in observed_at, but not in the sample counts or mean.
    possibly_cached_repeats: int = 0
    # The age limit applied to this link, which can differ from the default threshold.
    freshness_seconds: int | None = None


@dataclass(frozen=True)
class Reception:
    id: str
    source_id: str
    receiver: str | None
    received_at: datetime
    connection: str
    ingest_class: str
    decode_state: str
    authenticity: str
    via_mqtt: bool
    rssi_dbm: float | None
    snr_db: float | None
    evidence: str
    counts_as_traffic: bool


@dataclass(frozen=True)
class Traffic:
    id: str
    protocol: ProtocolName
    network_id: str
    sender: str
    destination: str | None
    packet_id: int | None
    packet_type: str
    received_at: datetime
    counts_as_traffic: bool
    reception_count: int
    observation_count: int
    excluded_observation_count: int
    receptions: tuple[Reception, ...]
    receptions_truncated: bool
    provenance: str


@dataclass(frozen=True)
class Statistics:
    nodes: int
    positioned_nodes: int
    logical_packets: int
    receptions: int
    excluded_observations: int
    link_samples: int
    sources: int


@dataclass(frozen=True)
class TimelineBucket:
    since: datetime
    until: datetime
    logical_packets: int
    receptions: int
    excluded_observations: int


@dataclass(frozen=True)
class TopSender:
    """A radio with many packets, counted over every selected packet."""

    sender: str
    logical_packets: int


@dataclass(frozen=True)
class SourceOption:
    id: str
    name: str


@dataclass(frozen=True)
class WorkspaceOptions:
    protocols: tuple[str, ...]
    networks: tuple[str, ...]
    sources: tuple[SourceOption, ...]
    connections: tuple[str, ...]
    evidence_types: tuple[str, ...]
    sources_truncated: bool = False
    networks_truncated: bool = False


@dataclass(frozen=True)
class WorkspaceBounds:
    node_limit: int
    link_limit: int
    traffic_limit: int
    total_nodes: int
    total_links: int
    total_traffic: int
    nodes_truncated: bool
    links_truncated: bool
    traffic_truncated: bool


@dataclass(frozen=True)
class Workspace:
    cursor: str
    occurred_at: datetime
    fixture: bool
    reference_time: datetime
    range: TimeRange
    default_range: TimeRange
    filters: WorkspaceFilters
    options: WorkspaceOptions
    nodes: tuple[WorkspaceNode, ...]
    sources: tuple[WorkspaceSource, ...]
    links: tuple[WorkspaceLink, ...]
    traffic: tuple[Traffic, ...]
    statistics: Statistics
    timeline: tuple[TimelineBucket, ...]
    top_senders: tuple[TopSender, ...]
    coverage: tuple[Coverage, ...]
    bounds: WorkspaceBounds
    limitations: tuple[str, ...]
    freshness_thresholds: dict[str, int]
    linked_identity: LinkedIdentityScope | None = None


class DetailHistoryExpired(ValueError):
    """Part of the selected interval has retired; query retained summaries instead."""


type DetailKind = Literal["nodes", "traffic", "links", "receptions"]
type DetailRow = WorkspaceNode | Traffic | WorkspaceLink | Reception
