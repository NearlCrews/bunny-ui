"""Actual PostgreSQL receipt renewal does not duplicate queued watch work."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID

import pytest
from bunnyui.domain.observations import IdempotencyConflict, WorkReceipt, utc_now
from bunnyui.storage.database import Database
from bunnyui.storage.models import CommittedWork
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui_fixture import fixture_batch
from sqlalchemy import select

pytestmark = pytest.mark.integration


@pytest.fixture
def repository(database: Database) -> PostgresObservationRepository:
    repository = PostgresObservationRepository(database)
    repository.submit_fixture(fixture_batch(), "fixture:initial")
    with Projector(database) as projector:
        assert projector.run_once() == 1
    return repository


def age_work(database: Database, receipt: WorkReceipt, *, hours: int) -> None:
    with database.session() as session:
        work = session.get(CommittedWork, UUID(receipt.work_id))
        assert work is not None
        work.created_at = utc_now() - timedelta(hours=hours)


def test_recent_processed_receipts_deduplicate_and_changed_body_conflicts(
    database: Database,
    repository: PostgresObservationRepository,
) -> None:
    receipt = repository.append_watch("fixture-ridge", True, "watch:recent")
    age_work(database, receipt, hours=23)
    with Projector(database) as projector:
        assert projector.run_once() == 1
    repeated = repository.append_watch("fixture-ridge", True, "watch:recent")
    assert repeated.work_id == receipt.work_id and repeated.duplicate
    with pytest.raises(IdempotencyConflict):
        repository.append_watch("fixture-ridge", False, "watch:recent")


def test_expired_processed_receipt_renews_without_rewriting_original_work(
    database: Database,
    repository: PostgresObservationRepository,
) -> None:
    receipt = repository.append_watch("fixture-ridge", True, "watch:expired")
    age_work(database, receipt, hours=25)
    with Projector(database) as projector:
        assert projector.run_once() == 1
    with database.session() as session:
        old = session.get(CommittedWork, UUID(receipt.work_id))
        assert old is not None
        facts = (old.id, dict(old.payload), old.created_at, old.processed_at)
    renewed = repository.append_watch("fixture-ridge", False, "watch:expired")
    assert renewed.work_id != receipt.work_id and not renewed.duplicate
    with database.session() as session:
        preserved = session.get(CommittedWork, UUID(receipt.work_id))
        assert preserved is not None
        assert preserved.idempotency_key == f"expired:{preserved.id}"
        assert (
            preserved.id,
            preserved.payload,
            preserved.created_at,
            preserved.processed_at,
        ) == facts


def test_old_pending_receipt_keeps_its_deduplication_slot(
    database: Database,
    repository: PostgresObservationRepository,
) -> None:
    receipt = repository.append_watch("fixture-ridge", True, "watch:pending")
    age_work(database, receipt, hours=25)
    repeated = repository.append_watch("fixture-ridge", True, "watch:pending")
    assert repeated.work_id == receipt.work_id and repeated.duplicate
    with pytest.raises(IdempotencyConflict):
        repository.append_watch("fixture-ridge", False, "watch:pending")
    with database.session() as session:
        old = session.get(CommittedWork, UUID(receipt.work_id))
        assert old is not None and old.idempotency_key == "watch:pending"
        assert old.processed_at is None


def test_concurrent_expiry_renews_only_once(
    database: Database,
    repository: PostgresObservationRepository,
) -> None:
    original = repository.append_watch("fixture-ridge", True, "watch:concurrent")
    age_work(database, original, hours=25)
    with Projector(database) as projector:
        projector.run_once()

    def renew(_index: int) -> WorkReceipt:
        return repository.append_watch("fixture-ridge", True, "watch:concurrent")

    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(renew, range(8)))
    assert len({receipt.work_id for receipt in receipts}) == 1
    assert receipts[0].work_id != original.work_id
    assert sum(not receipt.duplicate for receipt in receipts) == 1
    with database.session() as session:
        pending = tuple(
            session.scalars(
                select(CommittedWork).where(
                    CommittedWork.kind == "node.watch",
                    CommittedWork.processed_at.is_(None),
                )
            )
        )
        assert len(pending) == 1


def test_fixture_deduplication_remains_permanent_even_after_processed_expiry(
    database: Database,
    repository: PostgresObservationRepository,
) -> None:
    initial = repository.submit_fixture(fixture_batch(), "fixture:initial")
    age_work(database, initial, hours=48)
    repeated = repository.submit_fixture(fixture_batch(), "fixture:initial")
    assert repeated.work_id == initial.work_id and repeated.duplicate
    with pytest.raises(IdempotencyConflict):
        repository.append_watch("fixture-ridge", True, "fixture:initial")
    with database.session() as session:
        original = session.get(CommittedWork, UUID(initial.work_id))
        assert original is not None and original.idempotency_key == "fixture:initial"
