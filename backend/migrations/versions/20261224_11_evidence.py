"""Store narrow evidence facts, and each node name in its searchable form.

Both backfills use the application's own rules, because a second copy in SQL could
disagree with them. The upgrade is one transaction: a failure leaves revision 10 intact,
and history, receipts, packets, and fixture records stay exactly as they are.
"""

import sqlalchemy as sa
from alembic import op
from bunnyui.storage.evidence_rebuild import FIRST_STAGE, START, rebuild_evidence
from bunnyui.storage.evidence_tables import EVIDENCE_VERSION
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

revision = "20261224_11"
down_revision = "20261224_10"
branch_labels = None
depends_on = None

BATCH = 1000
STREAM = {"stream_results": True, "yield_per": BATCH}
FACTS = ("packet_fact", "reception_fact", "link_fact", "telemetry_fact")


def upgrade() -> None:
    bind = op.get_bind()
    limit = bind.execute(sa.text("SELECT current_setting('statement_timeout')")).scalar_one()
    # Reading retained history can outlast the limit meant for interactive statements.
    op.execute("SET LOCAL statement_timeout = 0")
    # The projector takes this row first in every batch, so none runs during the backfill.
    bind.execute(sa.text("SELECT id FROM runtime_state WHERE id = 1 FOR UPDATE"))
    _create_facts()
    state = op.create_table(
        "evidence_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("ready", sa.Boolean(), nullable=False),
        sa.Column("stage", sa.String(30), nullable=False),
        sa.Column("cursor", sa.String(120), nullable=False),
        sa.CheckConstraint("id = 1"),
    )
    bind.execute(
        state.insert().values(
            id=1, version=EVIDENCE_VERSION, ready=False, stage=FIRST_STAGE, cursor=START
        )
    )
    with Session(bind=bind) as session:
        rebuild_evidence(session)
    for name in FACTS:
        op.execute(f"ANALYZE {name}")
    # Changing the node table blocks its readers until the commit, so this step is last.
    _add_folded_names(bind)
    bind.execute(sa.text("SELECT set_config('statement_timeout', :limit, true)"), {"limit": limit})


def _add_folded_names(bind: sa.Connection) -> None:
    op.add_column("node_projection", sa.Column("name_fold", sa.String(360)))
    node = sa.table("node_projection", sa.column("id"), sa.column("name"), sa.column("name_fold"))
    fold = (
        node.update()
        .where(node.c.id == sa.bindparam("node_id"))
        .values(name_fold=sa.bindparam("folded"))
    )
    # PostgreSQL refuses to alter a table that an open cursor still reads.
    with bind.execute(sa.select(node.c.id, node.c.name), execution_options=STREAM) as names:
        for page in names.partitions(BATCH):
            bind.execute(fold, [{"node_id": row.id, "folded": row.name.casefold()} for row in page])
    op.alter_column("node_projection", "name_fold", nullable=False)


def _create_facts() -> None:
    op.create_table(
        "packet_fact",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("protocol", sa.String(20), nullable=False),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("sender", sa.String(120), nullable=False),
        sa.Column("destination", sa.String(120)),
        sa.Column("packet_id", sa.BigInteger()),
        sa.Column("packet_type", sa.Text(), nullable=False),
        sa.Column("provenance", sa.Text(), nullable=False),
        sa.Column("fixture", sa.Boolean(), nullable=False),
        sa.Column("first_report_at", sa.DateTime(timezone=True)),
        sa.Column("last_report_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_packet_fact_report_span",
        "packet_fact",
        [sa.text("tstzrange(first_report_at, last_report_at, '(]')")],
        postgresql_using="gist",
        postgresql_where=sa.text("first_report_at IS NOT NULL"),
    )
    op.create_table(
        "reception_fact",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("packet", sa.String(120), nullable=False),
        sa.Column("source_id", sa.String(120), nullable=False),
        sa.Column("receiver", sa.String(120)),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("connection", sa.Text(), nullable=False),
        sa.Column("ingest_class", sa.Text(), nullable=False),
        sa.Column("decode_state", sa.Text(), nullable=False),
        sa.Column("authenticity", sa.Text(), nullable=False),
        sa.Column("via_mqtt", sa.Boolean(), nullable=False),
        sa.Column("rssi_dbm", sa.Float()),
        sa.Column("snr_db", sa.Float()),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("counts_as_traffic", sa.Boolean(), nullable=False),
        sa.Column("updates_sender_last_heard", sa.Boolean(), nullable=False),
        sa.Column("fixture", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "link_fact",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("packet", sa.String(120)),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("transmitter", sa.String(120), nullable=False),
        sa.Column("receiver", sa.String(120), nullable=False),
        sa.Column("reporter", sa.String(120), nullable=False),
        sa.Column("source_id", sa.String(120), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("snr_db", sa.Float()),
        sa.Column("rssi_dbm", sa.Float()),
        sa.Column("provenance", sa.Text(), nullable=False),
        sa.Column("connection", sa.Text(), nullable=False),
        sa.Column("report_interval_seconds", sa.BigInteger()),
        sa.Column("delivery_pairs", JSONB(), nullable=False),
        sa.Column("protocol", sa.String(20), nullable=False),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("fixture", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "telemetry_fact",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("packet", sa.String(120)),
        sa.Column("receipt_id", sa.String(120), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("node_id", sa.String(120), nullable=False),
        sa.Column("metric", sa.Text(), nullable=False),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=False),
        sa.Column("fixture", sa.Boolean(), nullable=False),
        sa.Column("counts_as_traffic", sa.Boolean(), nullable=False),
    )
    # The backfill itself looks up stored facts by packet, so indexes cannot wait for it.
    for table, column in (
        ("reception_fact", "packet"),
        ("reception_fact", "received_at"),
        ("link_fact", "packet"),
        ("link_fact", "observed_at"),
        ("telemetry_fact", "packet"),
        ("telemetry_fact", "received_at"),
    ):
        op.create_index(f"ix_{table}_{column}", table, [column])


def downgrade() -> None:
    # Every fact is derived from records that this revision never changes.
    for name in ("evidence_state", *reversed(FACTS)):
        op.drop_table(name)
    op.drop_column("node_projection", "name_fold")
