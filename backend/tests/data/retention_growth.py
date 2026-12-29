"""Give a bulk history the receipts, work, and summaries that a mature database retains.

The bulk history never passed admission, so this module stores what admission and ordinary
pruning would have left for it. Older receipts are compact from the start, while recent
receipts keep their payload. A database that compacted them later would also hold reusable
space, which this state omits.
Summaries come only from the application's own maintenance steps.
"""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import monotonic

import pytest
from bunnyui.domain.packet_windows import PROPAGATION_WINDOW, REPLAY_WINDOW
from bunnyui.domain.retention import ROLLUP_FINAL_DELAY
from bunnyui.domain.rollups import BUCKETS_PER_DAY, Bucket
from bunnyui.storage import retention
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import ObservationHistoryRow, ingestion_identity
from bunnyui.storage.retention import FINISHED_GRACE
from bunnyui.storage.rollups import MAX_SEED_DAYS, ROLLUP_TABLES, seed_buckets
from bunnyui.storage.source_tables import SourceCoverageRow
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

HISTORY = "observation_history"
PROJECTION_DELAY = timedelta(seconds=1)
PACKET_KEY_LIFE = PROPAGATION_WINDOW + REPLAY_WINDOW

type SummaryStep = Callable[[Session, datetime], Bucket | None]

# The digest that pruning stores when it removes a payload. A receipt with another form
# would no longer recognize an exact retry.
_PAYLOAD_DIGEST = retention._DIGEST.format("h.payload")  # pyright: ignore[reportPrivateUsage]

_RECEIPTS = f"""
INSERT INTO ingestion_receipt
    (id, source_id, receipt_id, generation, origin_generation, network_id, received_at,
     ingest_class, payload, projected_at, payload_digest)
SELECT h.receipt_id, h.source_id, 'growth-' || h.native_sender || '-' || h.packet_id,
    s.generation, s.generation, h.network_id, h.received_at, h.payload ->> 'ingest_class',
    CASE WHEN h.received_at >= :payload_from THEN h.payload ELSE NULL END,
    h.received_at + CAST(:delay AS interval),
    CASE WHEN h.received_at < :payload_from THEN {_PAYLOAD_DIGEST} ELSE NULL END
FROM observation_history AS h JOIN source_configuration AS s ON s.id = h.source_id
"""

_FINISHED_WORK = """
INSERT INTO committed_work (id, idempotency_key, kind, payload, created_at, processed_at)
SELECT CAST(id AS uuid), 'mqtt.observation:' || id, 'mqtt.observation',
    jsonb_build_object('receipt_id', id), received_at, projected_at
FROM ingestion_receipt WHERE projected_at >= :retained_from
"""

_PACKET_KEYS = """
INSERT INTO packet_key
    (id, network_id, native_sender, packet_id, first_received_at, expires_at, fingerprints)
SELECT logical_id, network_id, native_sender, packet_id, received_at,
    received_at + CAST(:life AS interval),
    jsonb_build_array(jsonb_build_object(
        'kind', payload ->> 'fingerprint_kind', 'digest', payload ->> 'fingerprint'))
FROM observation_history WHERE received_at + CAST(:life AS interval) >= :retained_from
"""

_TABLE_BYTES = """
SELECT c.relname, pg_total_relation_size(c.oid)
FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = current_schema() AND c.relkind = 'r'
"""


def delivery_id(native: int, packet: int) -> str:
    """Name one delivery as its source did. The receipt statement above repeats this form."""
    return f"growth-{native}-{packet}"


def store_finished_admission(database: Database, now: datetime) -> None:
    """Store a receipt for every history row, and the metadata that is still retained.

    Finished work and packet keys expire long before detail does, so only recent ones exist.
    """
    with database.session() as session:
        session.execute(text("SET LOCAL statement_timeout = 0"))
        session.execute(
            text(_RECEIPTS),
            {"delay": PROJECTION_DELAY, "payload_from": now - FINISHED_GRACE},
        )
        session.execute(text(_FINISHED_WORK), {"retained_from": now - FINISHED_GRACE})
        session.execute(
            text(_PACKET_KEYS),
            {"life": PACKET_KEY_LIFE, "retained_from": now - ROLLUP_FINAL_DELAY},
        )
        session.execute(text("ANALYZE ingestion_receipt"))


def store_connected_coverage(database: Database, source: str, until: datetime) -> None:
    """Record one uninterrupted connection, which began with the oldest stored record."""
    with database.session() as session:
        since = session.scalar(select(func.min(ObservationHistoryRow.received_at)))
        if since is None:
            pytest.fail("coverage needs stored history")
        session.add(
            SourceCoverageRow(
                id=ingestion_identity("growth-coverage", source),
                source_id=source,
                since=since,
                until=until,
                state="connected",
                note="Fictional continuous collection",
                dropped_count=0,
            )
        )


def seed_every_day(database: Database, now: datetime, *, days: int) -> int:
    """Create the buckets of every stored day, and return how many were created."""
    created = 0
    # One extra call completes a partial page, and the last one finds nothing to create.
    for _ in range(days // MAX_SEED_DAYS + 2):
        with database.session() as session:
            added = seed_buckets(session, now)
        if not added:
            return created
        created += added
    pytest.fail(f"summary days were still missing after {created} buckets")


def run_steps(
    database: Database, step: SummaryStep, now: datetime, *, limit: int, seconds: float
) -> int:
    """Repeat one maintenance step until it finds no work, within a step and a time limit.

    Several steps share a transaction here. Each one still computes a single bucket.
    """
    deadline, done = monotonic() + seconds, 0
    while True:
        with database.session() as session:
            for _ in range(BUCKETS_PER_DAY):
                if step(session, now) is None:
                    return done
                done += 1
                if done > limit or monotonic() > deadline:
                    pytest.fail(f"{done} steps exceeded {limit} buckets or {seconds} seconds")


def summary_rows(database: Database) -> dict[str, dict[str, int]]:
    """Count the stored rows of each summary family by grain."""
    counts: dict[str, dict[str, int]] = {}
    with database.session() as session:
        for family, table in ROLLUP_TABLES.items():
            rows = session.execute(select(table.grain, func.count()).group_by(table.grain))
            counts[family.value] = {grain: number for grain, number in rows}
    return counts


@dataclass(frozen=True)
class StoredSize:
    """The bytes of every ordinary table, with its indexes and its oversized values.

    Daily partitions are added together under the name of their parent, which has no
    storage of its own.
    """

    tables: dict[str, int]

    @property
    def total(self) -> int:
        return sum(self.tables.values())

    @property
    def summaries(self) -> int:
        return sum(size for name, size in self.tables.items() if name.startswith("rollup_"))


def stored_size(database: Database) -> StoredSize:
    tables: dict[str, int] = defaultdict(int)
    with database.session() as session:
        for name, size in session.execute(text(_TABLE_BYTES)):
            tables[HISTORY if name.startswith(f"{HISTORY}_") else name] += int(size)
    return StoredSize(dict(sorted(tables.items())))


def recent_payload_bytes(database: Database, since: datetime) -> int:
    """Measure the payloads that ordinary receipts of this period would still hold."""
    stored = func.sum(func.pg_column_size(ObservationHistoryRow.payload))
    with database.session() as session:
        size = session.scalar(select(stored).where(ObservationHistoryRow.received_at >= since))
    return int(size or 0)
