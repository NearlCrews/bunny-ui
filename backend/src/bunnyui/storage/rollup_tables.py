"""Long-term summary tables. Rows exist only for combinations that were observed.

Node IDs are the immutable IDs from the time of observation. Nothing here refers to a
detail row, because every detail row expires.
"""

from datetime import datetime

from bunnyui.storage.models import Base
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    Index,
    SmallInteger,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column


class BucketKey:
    """The leading primary key columns of every summary table."""

    version: Mapped[int] = mapped_column(SmallInteger, primary_key=True, sort_order=-3)
    grain: Mapped[str] = mapped_column(String(10), primary_key=True, sort_order=-2)
    bucket_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True, sort_order=-1
    )


class RollupBucketRow(BucketKey, Base):
    """Durable progress of one bucket. A bucket without any observation still has a row.

    Each change to its detail raises `revision`. The bucket is up to date only while
    `computed_revision` equals it and a closed bucket has been computed after its end.
    """

    __tablename__ = "rollup_bucket"
    __table_args__ = (
        CheckConstraint("computed_revision <= revision", name="ck_rollup_bucket_revision"),
        CheckConstraint(
            "state = 'open' OR (state = 'final' AND computed_revision = revision "
            "AND finalized_at IS NOT NULL AND completeness IS NOT NULL)",
            name="ck_rollup_bucket_final",
        ),
        Index(
            "ix_rollup_bucket_open",
            "bucket_start",
            "grain",
            postgresql_where=text("state = 'open'"),
        ),
    )
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    computed_revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    state: Mapped[str] = mapped_column(String(10), nullable=False)
    completeness: Mapped[str | None] = mapped_column(String(20))
    computed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Changes that arrived after finalization. The totals exclude them.
    late_changes: Mapped[int] = mapped_column(BigInteger, nullable=False)


class ReceptionMeasures:
    network_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    protocol: Mapped[str] = mapped_column(String(20), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    connection: Mapped[str] = mapped_column(String(20), primary_key=True)
    sender: Mapped[str] = mapped_column(String(120), primary_key=True)
    receptions: Mapped[int] = mapped_column(BigInteger, nullable=False)


class SignalMeasures:
    network_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    receiver: Mapped[str] = mapped_column(String(120), primary_key=True)
    heard: Mapped[str] = mapped_column(String(120), primary_key=True)
    evidence: Mapped[str] = mapped_column(String(60), primary_key=True)
    settings_revision: Mapped[str] = mapped_column(String(64), primary_key=True)
    samples: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Known values only. A sum without any known value is unknown, not zero.
    snr_count: Mapped[int] = mapped_column(BigInteger, nullable=False)
    snr_sum: Mapped[float | None] = mapped_column(Float)
    snr_min: Mapped[float | None] = mapped_column(Float)
    snr_max: Mapped[float | None] = mapped_column(Float)
    snr_bins: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), nullable=False)
    rssi_count: Mapped[int] = mapped_column(BigInteger, nullable=False)
    rssi_sum: Mapped[float | None] = mapped_column(Float)
    rssi_min: Mapped[float | None] = mapped_column(Float)
    rssi_max: Mapped[float | None] = mapped_column(Float)
    rssi_bins: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), nullable=False)


class TelemetryMeasures:
    network_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    node_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    metric: Mapped[str] = mapped_column(String(120), primary_key=True)
    samples: Mapped[int] = mapped_column(BigInteger, nullable=False)
    value_sum: Mapped[float] = mapped_column(Float, nullable=False)
    value_min: Mapped[float] = mapped_column(Float, nullable=False)
    value_max: Mapped[float] = mapped_column(Float, nullable=False)
    # Unset when the reports disagreed, because their values are then not comparable.
    unit: Mapped[str | None] = mapped_column(String(60))


class RollupReceptionRow(BucketKey, ReceptionMeasures, Base):
    __tablename__ = "rollup_reception"


class RollupSignalRow(BucketKey, SignalMeasures, Base):
    __tablename__ = "rollup_signal"


class RollupPacketRow(BucketKey, Base):
    """Distinct logical packets in four fixed scopes. Unused dimensions are empty."""

    __tablename__ = "rollup_packet"
    scope: Mapped[str] = mapped_column(String(20), primary_key=True)
    network_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    packet_type: Mapped[str] = mapped_column(String(60), primary_key=True)
    sender: Mapped[str] = mapped_column(String(120), primary_key=True)
    packets: Mapped[int] = mapped_column(BigInteger, nullable=False)


class RollupActiveNodeRow(BucketKey, Base):
    __tablename__ = "rollup_active_node"
    scope: Mapped[str] = mapped_column(String(20), primary_key=True)
    network_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    nodes: Mapped[int] = mapped_column(BigInteger, nullable=False)


class RollupTelemetryRow(BucketKey, TelemetryMeasures, Base):
    __tablename__ = "rollup_telemetry"


class RollupCoverageRow(BucketKey, Base):
    """Microseconds of collection coverage, without counting any instant twice."""

    __tablename__ = "rollup_coverage"
    source_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    connected_us: Mapped[int] = mapped_column(BigInteger, nullable=False)
    limited_us: Mapped[int] = mapped_column(BigInteger, nullable=False)
    gap_us: Mapped[int] = mapped_column(BigInteger, nullable=False)
    unknown_us: Mapped[int] = mapped_column(BigInteger, nullable=False)
    unrecorded_us: Mapped[int] = mapped_column(BigInteger, nullable=False)
    loss_us: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Counted in the bucket where the loss began, so that buckets can be added.
    dropped_count: Mapped[int] = mapped_column(BigInteger, nullable=False)


class SuppressedReceptionRow(ReceptionMeasures, Base):
    """Hourly counters of receptions whose detail was omitted under storage pressure.

    Every recomputation reads these counters again, so replacing a bucket keeps them and
    never adds them twice.
    """

    __tablename__ = "rollup_suppressed_reception"
    bucket_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True, sort_order=-1
    )


class SuppressedSignalRow(SignalMeasures, Base):
    __tablename__ = "rollup_suppressed_signal"
    bucket_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True, sort_order=-1
    )


class SuppressedTelemetryRow(TelemetryMeasures, Base):
    __tablename__ = "rollup_suppressed_telemetry"
    bucket_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True, sort_order=-1
    )
