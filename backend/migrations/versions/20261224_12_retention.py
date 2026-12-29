"""Add long-term summaries, retention progress, and storage policy.

Nothing is deleted or compacted here. Every guarantee that pruning depends on starts as
inactive, and the running services record each one when they provide it.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision = "20261224_12"
down_revision = "20261224_11"
branch_labels = None
depends_on = None

TABLES = (
    "rollup_bucket",
    "rollup_reception",
    "rollup_signal",
    "rollup_packet",
    "rollup_active_node",
    "rollup_telemetry",
    "rollup_coverage",
    "rollup_suppressed_reception",
    "rollup_suppressed_signal",
    "rollup_suppressed_telemetry",
    "maintenance_state",
    "maintenance_task",
    "partition_retirement",
    "node_metadata_baseline",
    "storage_policy",
    "storage_pressure",
    "storage_transition",
    "storage_sample",
)


def _time(name: str, *, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _hour() -> sa.Column[object]:
    return sa.Column("bucket_start", sa.DateTime(timezone=True), primary_key=True)


def _bucket() -> tuple[sa.Column[object], ...]:
    return (
        sa.Column("version", sa.SmallInteger(), primary_key=True),
        sa.Column("grain", sa.String(10), primary_key=True),
        _hour(),
    )


def _dimension(name: str, length: int = 120) -> sa.Column[object]:
    return sa.Column(name, sa.String(length), primary_key=True)


def _count(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.BigInteger(), nullable=False)


def _reception() -> tuple[sa.Column[object], ...]:
    return (
        _dimension("network_id"),
        _dimension("protocol", 20),
        _dimension("source_id"),
        _dimension("connection", 20),
        _dimension("sender"),
        _count("receptions"),
    )


def _values(name: str) -> tuple[sa.Column[object], ...]:
    return (
        _count(f"{name}_count"),
        sa.Column(f"{name}_sum", sa.Float()),
        sa.Column(f"{name}_min", sa.Float()),
        sa.Column(f"{name}_max", sa.Float()),
        sa.Column(f"{name}_bins", ARRAY(sa.BigInteger()), nullable=False),
    )


def _signal() -> tuple[sa.Column[object], ...]:
    return (
        _dimension("network_id"),
        _dimension("source_id"),
        _dimension("receiver"),
        _dimension("heard"),
        _dimension("evidence", 60),
        _dimension("settings_revision", 64),
        _count("samples"),
        *_values("snr"),
        *_values("rssi"),
    )


def _telemetry() -> tuple[sa.Column[object], ...]:
    return (
        _dimension("network_id"),
        _dimension("node_id"),
        _dimension("metric"),
        _count("samples"),
        sa.Column("value_sum", sa.Float(), nullable=False),
        sa.Column("value_min", sa.Float(), nullable=False),
        sa.Column("value_max", sa.Float(), nullable=False),
        sa.Column("unit", sa.String(60)),
    )


def upgrade() -> None:
    _create_rollups()
    _create_maintenance()
    _create_storage()
    _extend_receipts()
    _create_pruning_indexes()


def _create_rollups() -> None:
    op.create_table(
        "rollup_bucket",
        *_bucket(),
        _count("revision"),
        _count("computed_revision"),
        sa.Column("state", sa.String(10), nullable=False),
        sa.Column("completeness", sa.String(20)),
        _time("computed_at", nullable=True),
        _time("finalized_at", nullable=True),
        _count("late_changes"),
        sa.CheckConstraint("computed_revision <= revision", name="ck_rollup_bucket_revision"),
        sa.CheckConstraint(
            "state = 'open' OR (state = 'final' AND computed_revision = revision "
            "AND finalized_at IS NOT NULL AND completeness IS NOT NULL)",
            name="ck_rollup_bucket_final",
        ),
    )
    op.create_index(
        "ix_rollup_bucket_open",
        "rollup_bucket",
        ["bucket_start", "grain"],
        postgresql_where=sa.text("state = 'open'"),
    )
    op.create_table("rollup_reception", *_bucket(), *_reception())
    op.create_table("rollup_signal", *_bucket(), *_signal())
    op.create_table(
        "rollup_packet",
        *_bucket(),
        _dimension("scope", 20),
        _dimension("network_id"),
        _dimension("packet_type", 60),
        _dimension("sender"),
        _count("packets"),
    )
    op.create_table(
        "rollup_active_node",
        *_bucket(),
        _dimension("scope", 20),
        _dimension("network_id"),
        _count("nodes"),
    )
    op.create_table("rollup_telemetry", *_bucket(), *_telemetry())
    op.create_table(
        "rollup_coverage",
        *_bucket(),
        _dimension("source_id"),
        *(
            _count(name)
            for name in (
                "connected_us",
                "limited_us",
                "gap_us",
                "unknown_us",
                "unrecorded_us",
                "loss_us",
                "dropped_count",
            )
        ),
    )
    op.create_table("rollup_suppressed_reception", _hour(), *_reception())
    op.create_table("rollup_suppressed_signal", _hour(), *_signal())
    op.create_table("rollup_suppressed_telemetry", _hour(), *_telemetry())


def _create_maintenance() -> None:
    state = op.create_table(
        "maintenance_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        _time("late_floor", nullable=True),
        _time("settled_floor", nullable=True),
        _time("detail_floor", nullable=True),
        sa.Column("detail_revision", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("late_fence_active", sa.Boolean(), nullable=False),
        sa.Column("digest_retry_active", sa.Boolean(), nullable=False),
        sa.Column("seeded_through", sa.Date()),
        _time("baseline_at", nullable=True),
        sa.Column("baseline_receipt_id", sa.String(36), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_maintenance_state_singleton"),
    )
    op.bulk_insert(
        state,
        [
            {
                "id": 1,
                "late_fence_active": False,
                "digest_retry_active": False,
                "baseline_receipt_id": "",
            }
        ],
    )
    op.create_table(
        "maintenance_task",
        sa.Column("name", sa.String(40), primary_key=True),
        _time("progressed_at", nullable=True),
        sa.Column("blocked_reason", sa.String(60)),
        _time("blocked_since", nullable=True),
    )
    op.create_table(
        "partition_retirement",
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("phase", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.String(60)),
        _time("started_at"),
        _time("updated_at"),
        sa.CheckConstraint(
            "phase IN ('detaching', 'detached', 'dropped')", name="ck_partition_retirement_phase"
        ),
    )
    op.create_table(
        "node_metadata_baseline",
        sa.Column("node_id", sa.String(120), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        _time("name_at", nullable=True),
        _time("metadata_at", nullable=True),
        sa.Column("metrics", JSONB(), nullable=False),
        sa.Column("notes", JSONB(), nullable=False),
    )


def _create_storage() -> None:
    policy = op.create_table(
        "storage_policy",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        _count("limit_bytes"),
        _count("minimum_free_bytes"),
        sa.CheckConstraint("id = 1", name="ck_storage_policy_singleton"),
        sa.CheckConstraint(
            "limit_bytes >= 1 AND minimum_free_bytes >= 0", name="ck_storage_policy_bytes"
        ),
    )
    op.bulk_insert(
        policy,
        [{"id": 1, "revision": 1, "limit_bytes": 20 * 1024**3, "minimum_free_bytes": 1024**3}],
    )
    op.create_table(
        "storage_pressure",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("stage", sa.String(20), nullable=False),
        sa.Column("policy_revision", sa.Integer(), nullable=False),
        _time("checked_at"),
        _time("changed_at"),
        sa.Column("database_bytes", sa.BigInteger()),
        sa.Column("wal_bytes", sa.BigInteger()),
        sa.Column("free_bytes", sa.BigInteger()),
        sa.Column("unknown_probes", JSONB(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_storage_pressure_singleton"),
    )
    op.create_table(
        "storage_transition",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, index=True),
        _time("queued_at", nullable=True),
        sa.Column("from_stage", sa.String(20), nullable=False),
        sa.Column("to_stage", sa.String(20), nullable=False),
        sa.Column("policy_revision", sa.Integer(), nullable=False),
        sa.Column("stored_bytes", sa.BigInteger()),
        sa.Column("free_bytes", sa.BigInteger()),
    )
    op.create_table(
        "storage_sample",
        sa.Column("day", sa.Date(), primary_key=True),
        _time("measured_at"),
        _count("stored_bytes"),
    )


def _extend_receipts() -> None:
    """Let a receipt outlive its payload, and keep enough to recognize a retry."""
    op.alter_column("ingestion_receipt", "payload", existing_type=JSONB(), nullable=True)
    op.add_column("ingestion_receipt", sa.Column("payload_digest", sa.String(64)))
    op.add_column("ingestion_receipt", sa.Column("retention_state", sa.String(20)))
    op.create_check_constraint(
        "ck_ingestion_receipt_content",
        "ingestion_receipt",
        "payload IS NOT NULL OR payload_digest IS NOT NULL",
    )


def _create_pruning_indexes() -> None:
    op.create_index(
        "ix_ingestion_receipt_pending",
        "ingestion_receipt",
        ["received_at"],
        postgresql_where=sa.text("projected_at IS NULL"),
    )
    op.create_index(
        "ix_ingestion_receipt_payload",
        "ingestion_receipt",
        ["received_at", "id"],
        postgresql_where=sa.text("payload IS NOT NULL"),
    )
    op.create_index("ix_ingestion_receipt_received", "ingestion_receipt", ["received_at", "id"])
    op.create_index(
        "ix_cached_receipt_repeat",
        "cached_receipt",
        ["receipt_id"],
        postgresql_where=sa.text("NOT in_history"),
    )
    op.create_index("ix_position_candidate_effective", "position_candidate", ["effective_id"])
    op.create_index("ix_position_candidate_received", "position_candidate", ["received_at", "id"])
    op.create_index("ix_source_coverage_until", "source_coverage", ["until", "id"])
    op.create_index(
        "ix_committed_work_finished",
        "committed_work",
        ["processed_at", "id"],
        postgresql_where=sa.text("processed_at IS NOT NULL"),
    )


def _refuse_data_loss() -> None:
    """Stop before any change when revision 11 cannot represent what is stored."""
    bind = op.get_bind()
    if bind.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM ingestion_receipt WHERE payload IS NULL)")
    ):
        # Nothing can restore these payloads.
        raise RuntimeError("compacted receipts prevent this downgrade; restore a backup instead")
    # The compacted receipts of a retired day expire too. After that, only these records show
    # that the summaries are the last copy of its history.
    if bind.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM maintenance_state WHERE detail_floor IS NOT NULL) "
            "OR EXISTS (SELECT 1 FROM partition_retirement)"
        )
    ):
        raise RuntimeError("retired history prevents this downgrade; restore a backup instead")


def downgrade() -> None:
    _refuse_data_loss()
    for name, table in (
        ("ix_committed_work_finished", "committed_work"),
        ("ix_source_coverage_until", "source_coverage"),
        ("ix_position_candidate_received", "position_candidate"),
        ("ix_position_candidate_effective", "position_candidate"),
        ("ix_cached_receipt_repeat", "cached_receipt"),
        ("ix_ingestion_receipt_received", "ingestion_receipt"),
        ("ix_ingestion_receipt_payload", "ingestion_receipt"),
        ("ix_ingestion_receipt_pending", "ingestion_receipt"),
    ):
        op.drop_index(name, table_name=table)
    op.drop_constraint("ck_ingestion_receipt_content", "ingestion_receipt", type_="check")
    op.drop_column("ingestion_receipt", "retention_state")
    op.drop_column("ingestion_receipt", "payload_digest")
    op.alter_column("ingestion_receipt", "payload", existing_type=JSONB(), nullable=False)
    for name in reversed(TABLES):
        op.drop_table(name)
