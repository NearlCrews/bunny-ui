"""Keep an ordered reference to every admitted cached record.

The backfill identifies records with the projector's own pure functions, so that a record
admitted after the upgrade compares equal to one admitted before it. Both passes stream.
Receipts and history stay exactly as they are.
"""

from collections.abc import Generator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op
from bunnyui.storage.cached_snapshots import identify_snapshot, reference_values

revision = "20261224_10"
down_revision = "20261224_09"
branch_labels = None
depends_on = None

BATCH = 500
STREAM = {"stream_results": True, "yield_per": BATCH}


@contextmanager
def _unlimited_statements(bind: sa.Connection) -> Generator[None]:
    """Let one pass over retained records outlast the limit for interactive statements."""
    limit = bind.execute(sa.text("SELECT current_setting('statement_timeout')")).scalar_one()
    bind.execute(sa.text("SET LOCAL statement_timeout = 0"))
    yield
    bind.execute(sa.text("SELECT set_config('statement_timeout', :limit, true)"), {"limit": limit})


def upgrade() -> None:
    reference = op.create_table(
        "cached_receipt",
        sa.Column("cache_key", sa.String(36), primary_key=True),
        sa.Column("received_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("order_id", sa.Uuid(), primary_key=True),
        sa.Column("receipt_id", sa.String(36), nullable=False),
        sa.Column("value_digest", sa.String(64), nullable=False),
        sa.Column("in_history", sa.Boolean(), nullable=False),
    )
    bind = op.get_bind()
    with _unlimited_statements(bind):
        # The projector takes this row first in every batch, so none runs during the copy.
        bind.execute(sa.text("SELECT id FROM runtime_state WHERE id = 1 FOR UPDATE"))
        _copy_references(bind, reference)
        op.execute("ANALYZE cached_receipt")
        _forget_unstored_changes(bind, reference)


def _copy_references(bind: sa.Connection, reference: sa.Table) -> None:
    """Refer to each finished cached record, and note whether history holds it."""
    receipts = bind.execute(
        sa.text("""SELECT r.id, r.source_id, r.network_id, r.received_at, r.ingest_class,
                r.payload, h.receipt_id IS NOT NULL AS in_history
            FROM ingestion_receipt AS r
            LEFT JOIN observation_history AS h
                ON h.received_at = r.received_at AND h.receipt_id = r.id
            WHERE r.ingest_class = 'device_cache' AND r.projected_at IS NOT NULL
                AND r.drop_reason IS NULL"""),
        execution_options=STREAM,
    )
    # A textual streaming result may have no default partition size.
    for page in receipts.partitions(BATCH):
        values = []
        for row in page:
            snapshot = identify_snapshot(
                row.source_id, row.network_id, row.ingest_class, row.payload
            )
            if snapshot is not None:
                place = reference_values(snapshot, row.id, row.received_at)
                values.append({**place, "in_history": row.in_history})
        if values:
            bind.execute(reference.insert(), values)


def _forget_unstored_changes(bind: sa.Connection, reference: sa.Table) -> None:
    """Drop repeats that an earlier build left out of history after a late change.

    History shows the change in effect at those times. A reference to such a repeat would
    make the next one look unchanged, and it would then never correct the current value.
    """
    forget = reference.delete().where(
        reference.c.cache_key == sa.bindparam("key"),
        reference.c.received_at == sa.bindparam("at"),
        reference.c.order_id == sa.bindparam("place"),
    )
    ordered = bind.execute(
        sa.select(
            reference.c.cache_key,
            reference.c.received_at,
            reference.c.order_id,
            reference.c.value_digest,
            reference.c.in_history,
        ).order_by(reference.c.cache_key, reference.c.received_at, reference.c.order_id),
        execution_options=STREAM,
    )
    key, digest = None, None
    for page in ordered.partitions(BATCH):
        unstored = []
        for row in page:
            if row.cache_key != key:
                key, digest = row.cache_key, None
            if row.in_history:
                digest = row.value_digest
            elif row.value_digest != digest:
                unstored.append({"key": key, "at": row.received_at, "place": row.order_id})
        if unstored:
            bind.execute(forget, unstored)


def downgrade() -> None:
    bind = op.get_bind()
    with _unlimited_statements(bind):
        # Revision 09 compares each record with the last one of its kind in history.
        op.execute("DELETE FROM cached_snapshot")
        op.execute("""INSERT INTO cached_snapshot
                (id, source_id, value_digest, receipt_id, received_at)
            SELECT DISTINCT ON (c.cache_key)
                c.cache_key, h.source_id, c.value_digest, c.receipt_id, c.received_at
            FROM cached_receipt AS c
            JOIN observation_history AS h
                ON h.received_at = c.received_at AND h.receipt_id = c.receipt_id
            WHERE c.in_history
            ORDER BY c.cache_key, c.received_at DESC, c.order_id DESC""")
    op.drop_table("cached_receipt")
