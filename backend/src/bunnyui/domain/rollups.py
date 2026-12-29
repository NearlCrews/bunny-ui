"""Rollup contract, version 1: families, dimensions, measures, buckets, and signal bins.

After detail expires, only these dimensions remain queryable. Each family therefore states
which filters it can answer and how each measure combines, so that no reader has to guess.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Literal

from bunnyui.domain.observations import require_utc
from bunnyui.domain.packet_windows import PROPAGATION_WINDOW
from bunnyui.domain.retention import INTERPRETATION_VERSION, ROLLUP_FINAL_DELAY

ROLLUP_VERSION = INTERPRETATION_VERSION
# No radio settings revision is recorded with an observation yet.
UNKNOWN_SETTINGS = "unknown"
# Every packet without an established sender has its own label in detail. Keeping those
# labels would store one permanent row per packet, so summaries share this one.
UNRESOLVED_SENDER = "unresolved"
UNRESOLVED_PREFIX = "unresolved:"
# The longest occurrence of any protocol. Meshtastic's window is the longest one.
MAX_OCCURRENCE = PROPAGATION_WINDOW
# A late record can still change the packet type of an occurrence that began just before it.
# Settlement keeps this distance from the oldest time at which a record is still admitted.
SETTLE_GUARD = timedelta(hours=12)
LATE_ADMISSION = ROLLUP_FINAL_DELAY - SETTLE_GUARD
BUCKETS_PER_DAY = 25
# The last calendar day has no representable end, and history cannot store it either.
_LAST_START = datetime(9999, 12, 31, tzinfo=UTC)


class Grain(StrEnum):
    HOURLY = "hourly"
    DAILY = "daily"

    @property
    def length(self) -> timedelta:
        return timedelta(hours=1) if self is Grain.HOURLY else timedelta(days=1)


class BucketState(StrEnum):
    OPEN = "open"
    FINAL = "final"


class Completeness(StrEnum):
    """What a bucket's totals cover. Connection gaps are reported by the coverage family."""

    COMPLETE = "complete"
    # Storage pressure omitted detail, but its counters are included in the totals.
    DETAIL_LIMITED = "detail_limited"
    # Observations were lost, so the totals describe only what was recorded.
    LOSS_RECORDED = "loss_recorded"


class BlockedReason(StrEnum):
    """Why maintenance must wait instead of deleting or finalizing something."""

    EVIDENCE_NOT_READY = "evidence_not_ready"
    EVIDENCE_INCOMPLETE = "evidence_incomplete"
    LATE_FENCE_INACTIVE = "late_fence_inactive"
    DIGEST_RETRY_INACTIVE = "digest_retry_inactive"
    NOT_SETTLED = "not_settled"
    PENDING_RECEIPTS = "pending_receipts"
    # A record that can still arrive could join, or move, a packet of the day.
    LATER_PACKETS_ADMISSIBLE = "later_packets_admissible"
    ROLLUPS_NOT_FINAL = "rollups_not_final"
    # The next day's summaries look back into the day for a metric's first report.
    NEXT_DAY_NOT_FINAL = "next_day_not_final"
    METADATA_NOT_FOLDED = "metadata_not_folded"
    CACHE_REFERENCES_UNSETTLED = "cache_references_unsettled"
    CLOCK_DISAGREEMENT = "clock_disagreement"


class MaintenanceBlocked(RuntimeError):
    """A maintenance step cannot prove that it is safe, so it changed nothing."""

    def __init__(self, reason: BlockedReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True, order=True)
class Bucket:
    """One UTC hour or day, identified by its start."""

    start: datetime
    grain: Grain

    def __post_init__(self) -> None:
        require_utc(self.start)
        if bucket_start(self.grain, self.start) != self.start:
            raise ValueError("a bucket must start on its UTC boundary")

    @property
    def end(self) -> datetime:
        return self.start + self.grain.length


def bucket_start(grain: Grain, at: datetime) -> datetime:
    utc = at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    return utc if grain is Grain.HOURLY else utc.replace(hour=0)


def buckets_at(at: datetime) -> tuple[Bucket, ...]:
    """Name both buckets that a record belongs to, or none for a time without a day end."""
    require_utc(at)
    if at >= _LAST_START:
        return ()
    return tuple(Bucket(bucket_start(grain, at), grain) for grain in Grain)


def day_buckets(day: date) -> tuple[Bucket, ...]:
    """Name the 24 hourly buckets and the daily bucket that depend on one day of detail."""
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    hours = tuple(Bucket(start + timedelta(hours=hour), Grain.HOURLY) for hour in range(24))
    return (*hours, Bucket(start, Grain.DAILY))


@dataclass(frozen=True)
class SignalBins:
    """Fixed-width bins, plus one bin below the range and one bin above it."""

    lower: int
    width: int
    interior: int

    @property
    def upper(self) -> int:
        return self.lower + self.width * self.interior

    @property
    def size(self) -> int:
        return self.interior + 2

    def index(self, value: float) -> int:
        """Return the zero-based bin. Each bin includes its lower bound only."""
        if value < self.lower:
            return 0
        if value >= self.upper:
            return self.interior + 1
        return int((value - self.lower) // self.width) + 1


SNR_BINS = SignalBins(-32, 2, 32)
RSSI_BINS = SignalBins(-160, 5, 32)


class RollupFamily(StrEnum):
    RECEPTIONS = "receptions"
    SIGNAL = "signal"
    PACKETS = "packets"
    ACTIVE_NODES = "active_nodes"
    TELEMETRY = "telemetry"
    COVERAGE = "coverage"


class PacketScope(StrEnum):
    ALL = "all"
    NETWORK = "network"
    NETWORK_TYPE = "network_type"
    SENDER = "sender"


class NodeScope(StrEnum):
    ALL = "all"
    NETWORK = "network"


# "distinct" means that values from different buckets can never be combined.
Combination = Literal["sum", "minimum", "maximum", "bins", "distinct", "attribute"]


@dataclass(frozen=True)
class Measure:
    name: str
    combination: Combination

    @property
    def additive(self) -> bool:
        return self.combination in {"sum", "bins"}


@dataclass(frozen=True)
class FamilyDefinition:
    """The dimensions of each scope, and every stored measure.

    A family without fixed scopes has the single scope None.
    """

    scopes: Mapping[str | None, tuple[str, ...]]
    measures: tuple[Measure, ...]

    @property
    def scoped(self) -> bool:
        return None not in self.scopes


def _signal_measures(name: str) -> tuple[Measure, ...]:
    return (
        Measure(f"{name}_count", "sum"),
        Measure(f"{name}_sum", "sum"),
        Measure(f"{name}_min", "minimum"),
        Measure(f"{name}_max", "maximum"),
        Measure(f"{name}_bins", "bins"),
    )


FAMILIES: Mapping[RollupFamily, FamilyDefinition] = {
    RollupFamily.RECEPTIONS: FamilyDefinition(
        {None: ("network_id", "protocol", "source_id", "connection", "sender")},
        (Measure("receptions", "sum"),),
    ),
    # samples counts every report. snr_count and rssi_count count only known values, so the
    # difference is the number of unknown values, which no bin contains.
    RollupFamily.SIGNAL: FamilyDefinition(
        {
            None: (
                "network_id",
                "source_id",
                "receiver",
                "heard",
                "evidence",
                "settings_revision",
            )
        },
        (Measure("samples", "sum"), *_signal_measures("snr"), *_signal_measures("rssi")),
    ),
    RollupFamily.PACKETS: FamilyDefinition(
        {
            PacketScope.ALL.value: (),
            PacketScope.NETWORK.value: ("network_id",),
            PacketScope.NETWORK_TYPE.value: ("network_id", "packet_type"),
            PacketScope.SENDER.value: ("sender",),
        },
        (Measure("packets", "distinct"),),
    ),
    RollupFamily.ACTIVE_NODES: FamilyDefinition(
        {NodeScope.ALL.value: (), NodeScope.NETWORK.value: ("network_id",)},
        (Measure("nodes", "distinct"),),
    ),
    RollupFamily.TELEMETRY: FamilyDefinition(
        {None: ("network_id", "node_id", "metric")},
        (
            Measure("samples", "sum"),
            Measure("value_sum", "sum"),
            Measure("value_min", "minimum"),
            Measure("value_max", "maximum"),
            Measure("unit", "attribute"),
        ),
    ),
    # The first five durations never overlap and add up to the measured part of the bucket.
    # loss_us repeats the part of them that carries a recorded loss of observations.
    RollupFamily.COVERAGE: FamilyDefinition(
        {None: ("source_id",)},
        (
            Measure("connected_us", "sum"),
            Measure("limited_us", "sum"),
            Measure("gap_us", "sum"),
            Measure("unknown_us", "sum"),
            Measure("unrecorded_us", "sum"),
            Measure("loss_us", "sum"),
            Measure("dropped_count", "sum"),
        ),
    ),
}


class UnsupportedRollupFilter(ValueError):
    """No version 1 rollup can answer this selection, so no estimate is offered."""

    code = "statistics_dimension_unavailable"

    def __init__(self, family: RollupFamily, dimension: str) -> None:
        super().__init__(f"{family.value} summaries cannot be selected by {dimension}")
        self.family = family
        self.dimension = dimension


@dataclass(frozen=True)
class RollupSelection:
    """A bounded, validated read of one family at one grain."""

    family: RollupFamily
    grain: Grain
    since: datetime
    until: datetime
    scope: str | None = None
    filters: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        for value in (self.since, self.until):
            require_utc(value)
            if bucket_start(self.grain, value) != value:
                raise ValueError("a rollup range must start and end on bucket boundaries")
        if self.since >= self.until:
            raise ValueError("a rollup range must be positive")
        if self.scope not in FAMILIES[self.family].scopes:
            raise UnsupportedRollupFilter(self.family, "scope")
        names = [name for name, _ in self.filters]
        for name in names:
            if name not in self.dimensions:
                raise UnsupportedRollupFilter(self.family, name)
        if len(set(names)) != len(names):
            raise ValueError("a rollup dimension can be filtered only once")

    @property
    def dimensions(self) -> tuple[str, ...]:
        return FAMILIES[self.family].scopes[self.scope]


@dataclass(frozen=True)
class SuppressedReception:
    """One counted reception whose detail storage pressure omitted.

    Its packet must keep another counted reception in the same UTC hour. Distinct packet
    and node counts come from detail alone, and stay exact only under that condition.
    """

    received_at: datetime
    network_id: str
    protocol: str
    source_id: str
    connection: str
    sender: str


@dataclass(frozen=True)
class SuppressedSignal:
    """One signal sample that has no stored link evidence. None means an unknown value."""

    observed_at: datetime
    network_id: str
    source_id: str
    receiver: str
    heard: str
    evidence: str
    snr_db: float | None
    rssi_dbm: float | None


@dataclass(frozen=True)
class SuppressedTelemetry:
    """The first counted report of one packet's metric, when its detail was omitted."""

    received_at: datetime
    network_id: str
    node_id: str
    metric: str
    unit: str
    value: float


type Suppressed = SuppressedReception | SuppressedSignal | SuppressedTelemetry


def summary_sender(sender: str) -> str:
    return UNRESOLVED_SENDER if sender.startswith(UNRESOLVED_PREFIX) else sender
