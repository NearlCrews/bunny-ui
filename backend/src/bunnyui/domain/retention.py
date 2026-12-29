"""Storage policy and pressure decisions, independent of probes and persistence."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from bunnyui.domain.observations import require_utc

DETAIL_RETENTION = timedelta(days=90)
ROLLUP_FINAL_DELAY = timedelta(hours=48)
INTERPRETATION_VERSION = 1
DEFAULT_STORAGE_LIMIT = 20 * 1024**3
DEFAULT_FREE_RESERVE = 1024**3


class StorageStage(StrEnum):
    NORMAL = "normal"
    WARNING = "warning"
    RAW_LIMITED = "raw_limited"
    DETAIL_LIMITED = "detail_limited"
    STOPPED = "stopped"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class StoragePolicy:
    limit_bytes: int = DEFAULT_STORAGE_LIMIT
    minimum_free_bytes: int = DEFAULT_FREE_RESERVE

    def __post_init__(self) -> None:
        if type(self.limit_bytes) is not int or not 1 <= self.limit_bytes < 2**63:
            raise ValueError("storage byte limit must be a positive signed 64-bit integer")
        if type(self.minimum_free_bytes) is not int or not 0 <= self.minimum_free_bytes < 2**63:
            raise ValueError("free-space reserve must be a nonnegative signed 64-bit integer")


@dataclass(frozen=True)
class StorageUsage:
    measured_at: datetime
    database_bytes: int
    wal_bytes: int
    free_bytes: int | None

    def __post_init__(self) -> None:
        require_utc(self.measured_at)
        for value in (self.database_bytes, self.wal_bytes):
            if type(value) is not int or value < 0:
                raise ValueError("storage measurements must be nonnegative byte counts")
        if self.free_bytes is not None and (
            type(self.free_bytes) is not int or self.free_bytes < 0
        ):
            raise ValueError("free space must be a nonnegative byte count or unknown")

    @property
    def stored_bytes(self) -> int:
        return self.database_bytes + self.wal_bytes


@dataclass(frozen=True)
class StoragePressure:
    stage: StorageStage
    retain_raw: bool
    retain_duplicate_detail: bool
    retain_optional_telemetry: bool
    retain_detail: bool
    free_space_known: bool


@dataclass(frozen=True)
class StorageConfiguration:
    revision: int
    limit_bytes: int
    minimum_free_bytes: int
    detail_days: int = 90


@dataclass(frozen=True)
class StorageStatus:
    policy: StorageConfiguration
    pressure: StoragePressure
    usage: StorageUsage | None
    detail_floor: datetime | None
    summary_final_until: datetime | None
    pending_rollups: int
    last_maintenance_at: datetime | None
    maintenance_state: str
    note: str
    growth_bytes_per_day: float | None = None
    projected_days_remaining: float | None = None
    # Set together with summary_final_until. The range starts with the first recorded summary
    # day, which does not show when collection began or that it was continuous.
    summary_final_since: datetime | None = None


def storage_pressure(policy: StoragePolicy, usage: StorageUsage | None) -> StoragePressure:
    """Use integer comparisons so exact thresholds do not depend on float rounding.

    Unknown measurements do not establish normal capacity. The worker retains its
    last durable decision when a probe fails rather than clearing a known restriction.
    Current state, counters, commands, and audit are outside these detail decisions.
    """
    if usage is None:
        return StoragePressure(StorageStage.UNKNOWN, True, True, True, True, False)
    used = usage.stored_bytes * 100
    limit = policy.limit_bytes
    reserve_breached = usage.free_bytes is not None and usage.free_bytes < policy.minimum_free_bytes
    if reserve_breached or used >= 97 * limit:
        stage = StorageStage.STOPPED
    elif used >= 92 * limit:
        stage = StorageStage.DETAIL_LIMITED
    elif used >= 85 * limit:
        stage = StorageStage.RAW_LIMITED
    elif used >= 75 * limit:
        stage = StorageStage.WARNING
    else:
        stage = StorageStage.NORMAL
    return pressure_for_stage(stage, free_space_known=usage.free_bytes is not None)


def pressure_for_stage(stage: StorageStage, *, free_space_known: bool) -> StoragePressure:
    """Describe the detail permissions of one durable pressure decision."""
    return StoragePressure(
        stage,
        stage in {StorageStage.NORMAL, StorageStage.WARNING, StorageStage.UNKNOWN},
        stage not in {StorageStage.DETAIL_LIMITED, StorageStage.STOPPED},
        stage not in {StorageStage.DETAIL_LIMITED, StorageStage.STOPPED},
        stage != StorageStage.STOPPED,
        free_space_known,
    )
