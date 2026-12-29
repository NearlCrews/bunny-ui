"""Shared steps for ingestion under retention floors and storage pressure."""

from datetime import datetime, timedelta
from itertools import count
from uuid import UUID

from bunnyui.domain.ingestion import IngestionDelivery
from bunnyui.domain.observations import utc_now
from bunnyui.domain.retention import StoragePolicy, StorageStage
from bunnyui.domain.rollups import Bucket, Grain
from bunnyui.storage.database import Database
from bunnyui.storage.disk_usage import (
    StorageProbe,
    read_policy,
    read_storage_status,
    record_probe,
    save_policy,
)
from bunnyui.storage.evidence_tables import EvidenceState
from bunnyui.storage.ingest_tables import IngestionReceiptRow
from bunnyui.storage.ingestion import (
    PostgresIngestionRepository,
    ProjectionResult,
    project_observation,
)
from bunnyui.storage.models import CommittedWork
from bunnyui.storage.rollup_tables import RollupBucketRow
from bunnyui.storage.rollups import recompute_next
from bunnyui.storage.source_projection import project_ingestion_drop
from bunnyui.storage.source_tables import SourceCoverageRow
from process_accounts import open_days
from sqlalchemy import select, update

from backend.tests.mqtt.test_ingestion import NOW

HOUR = timedelta(hours=1)
_STEPS = count()


def open_day(database: Database, at: datetime) -> None:
    """Create the daily partition that the projector would prepare for this time."""
    with database.session() as session:
        open_days(session, (at.date(),))


def press(database: Database, used: int | None) -> StorageStage:
    """Measure this many of 1000 bytes. None stands for a measurement that failed."""
    with database.session() as session:
        policy, revision = read_policy(session)
        if policy != StoragePolicy(1000, 100):
            save_policy(session, StoragePolicy(1000, 100), revision)
        record_probe(session, StorageProbe(NOW, used, None if used is None else 0, 500))
        return read_storage_status(session).pressure.stage


def finish(database: Database, work_id: str) -> ProjectionResult:
    """Project one admitted item as the projector does, without creating any partition."""
    with database.session() as session:
        work = session.get(CommittedWork, UUID(work_id))
        assert work is not None
        result = project_observation(session, work.payload)
        if result["status"] == "dropped":
            project_ingestion_drop(session, str(result["receipt_id"]), work.created_at)
        work.processed_at = utc_now()
        return result


def admit_and_finish(
    database: Database, repository: PostgresIngestionRepository, item: IngestionDelivery
) -> ProjectionResult:
    return finish(database, repository.append(item).work_id)


def receipt(database: Database, receipt_id: str) -> IngestionReceiptRow:
    with database.session() as session:
        row = session.scalar(
            select(IngestionReceiptRow).where(IngestionReceiptRow.receipt_id == receipt_id)
        )
        assert row is not None
        session.expunge(row)
        return row


def coverage(database: Database, kind: str) -> list[tuple[datetime, datetime, str, str, int]]:
    with database.session() as session:
        rows = session.scalars(
            select(SourceCoverageRow)
            .where(SourceCoverageRow.kind == kind)
            .order_by(SourceCoverageRow.since)
        )
        return [(row.since, row.until, row.state, row.note, row.dropped_count) for row in rows]


def summarize(database: Database) -> None:
    """Compute every outdated bucket, so that only later changes are outdated again."""
    with database.session() as session:
        session.execute(update(EvidenceState).values(ready=True))
    while True:
        # Each step needs a later time, because a recent bucket is not computed again.
        now = NOW + timedelta(days=30) + next(_STEPS) * HOUR
        with database.session() as session:
            if recompute_next(session, now) is None:
                return


def outdated(database: Database, grain: Grain = Grain.HOURLY) -> set[datetime]:
    with database.session() as session:
        return set(
            session.scalars(
                select(RollupBucketRow.bucket_start).where(
                    RollupBucketRow.grain == grain.value,
                    RollupBucketRow.revision > RollupBucketRow.computed_revision,
                )
            )
        )


def hour_at(at: datetime) -> Bucket:
    return Bucket(at.replace(minute=0, second=0, microsecond=0), Grain.HOURLY)
