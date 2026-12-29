"""Checkpoint node positions, remember cached records, and record quarantined work.

The backfill calls the projector's own pure position functions. A second copy of those
rules could disagree with them, and every later selection would continue that error.
Both passes stream, so memory use does not depend on how much history is retained.
"""

from datetime import UTC, datetime
from uuid import UUID

import sqlalchemy as sa
from alembic import op
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.partition_maintenance import ensure_ingestion_partitions, scheduled_days
from bunnyui.storage.position_projection import (
    advance,
    candidate_record,
    candidate_values,
    is_selectable,
    position_record,
)
from sqlalchemy.orm import Session

revision = "20261224_09"
down_revision = "20261223_08"
branch_labels = None
depends_on = None

BATCH = 1000
STREAM = {"stream_results": True, "yield_per": BATCH}


def upgrade() -> None:
    candidate = op.create_table(
        "position_candidate",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("effective_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.String(120), nullable=False),
        sa.Column("fallback", sa.Boolean(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fix_time", sa.DateTime(timezone=True)),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("precision_bits", sa.SmallInteger()),
        sa.Column("origin", sa.String(20), nullable=False),
        sa.Column("ingest_class", sa.String(30), nullable=False),
        sa.Column("age_unknown", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "cached_snapshot",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("source_id", sa.String(120), nullable=False),
        sa.Column("value_digest", sa.String(64), nullable=False),
        sa.Column("receipt_id", sa.String(36), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "work_quarantine",
        sa.Column("work_id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(60), nullable=False),
        sa.Column("source_id", sa.String(120)),
        sa.Column("reason", sa.String(60), nullable=False),
        sa.Column("quarantined_at", sa.DateTime(timezone=True), nullable=False),
    )
    bind = op.get_bind()
    limit = bind.execute(sa.text("SELECT current_setting('statement_timeout')")).scalar_one()
    # Reading retained history can outlast the limit meant for interactive statements.
    op.execute("SET LOCAL statement_timeout = 0")
    # Readers continue. A writer that is still running cannot add a row the backfill misses.
    op.execute("LOCK TABLE observation_history IN SHARE ROW EXCLUSIVE MODE")
    _copy_candidates(bind, candidate)
    op.create_index(
        "ix_position_candidate_as_of",
        "position_candidate",
        ["node_id", "fallback", "received_at", "id"],
    )
    op.execute("ANALYZE position_candidate")
    _select_effective(bind, candidate)
    with Session(bind=bind) as session:
        ensure_ingestion_partitions(session, scheduled_days(datetime.now(UTC).date()))
    bind.execute(sa.text("SELECT set_config('statement_timeout', :limit, true)"), {"limit": limit})


def _copy_candidates(bind: sa.Connection, candidate: sa.Table) -> None:
    """Store each selectable position as if it were the only one in its series."""
    reports = bind.execute(
        sa.text("""SELECT received_at, receipt_id, network_id, source_id, protocol,
                native_sender, native_key, notes,
                payload->'position' AS position,
                payload->'key_claim' AS key_claim,
                payload->>'packet_type' AS packet_type,
                payload->>'ingest_class' AS ingest_class
            FROM observation_history
            WHERE NOT possible_replay AND jsonb_typeof(payload->'position') = 'object'"""),
        execution_options=STREAM,
    )
    # A textual streaming result may have no default partition size.
    for page in reports.partitions(BATCH):
        records = [
            position_record(
                ObservationHistoryRow(
                    received_at=row.received_at,
                    receipt_id=row.receipt_id,
                    network_id=row.network_id,
                    source_id=row.source_id,
                    protocol=row.protocol,
                    native_sender=row.native_sender,
                    native_key=row.native_key,
                    possible_replay=False,
                    notes=row.notes,
                    payload={
                        "position": row.position,
                        "key_claim": row.key_claim,
                        "packet_type": row.packet_type,
                        "ingest_class": row.ingest_class,
                    },
                )
            )
            for row in page
        ]
        values = [
            candidate_values(record, record)
            for record in records
            if record is not None and is_selectable(record)
        ]
        if values:
            bind.execute(candidate.insert(), values)


def _select_effective(bind: sa.Connection, candidate: sa.Table) -> None:
    """Fold every series in receive order, and correct each checkpoint that differs."""
    correct = (
        candidate.update()
        .where(candidate.c.id == sa.bindparam("candidate_id"))
        .values(effective_id=sa.bindparam("selected_id"))
    )
    ordered = bind.execute(
        sa.select(candidate).order_by(
            candidate.c.node_id, candidate.c.fallback, candidate.c.received_at, candidate.c.id
        ),
        execution_options=STREAM,
    )
    series, effective = None, None
    for page in ordered.partitions(BATCH):
        changed = []
        for row in page:
            if (row.node_id, row.fallback) != series:
                series, effective = (row.node_id, row.fallback), None
            record = candidate_record(row)
            effective = advance(effective, record)
            if effective.id != record.id:
                changed.append({"candidate_id": row.id, "selected_id": UUID(effective.id)})
        if changed:
            bind.execute(correct, changed)


def downgrade() -> None:
    # Every row here is derived from history or describes finished work.
    for name in ("work_quarantine", "cached_snapshot", "position_candidate"):
        op.drop_table(name)
