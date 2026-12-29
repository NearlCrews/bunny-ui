"""Published transitions can expire without being announced a second time."""

from datetime import timedelta
from uuid import uuid4

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.storage.database import Database
from bunnyui.storage.models import CommittedWork
from bunnyui.storage.projector import Projector, queue_storage_transitions
from bunnyui.storage.retention import PruneCategory
from bunnyui.storage.retention_tables import StorageTransitionRow
from bunnyui.storage.source_tables import RequestRow
from sqlalchemy import func, select

from backend.tests.maintenance_worker.test_storage_events import transition
from backend.tests.retention.test_pruning import run

pytestmark = pytest.mark.integration


def test_publication_marker_survives_work_cleanup(database: Database) -> None:
    transition(database, 1)
    with database.session() as session:
        assert queue_storage_transitions(session) == 1
    with Projector(database) as projector:
        assert projector.run_once() == 1
    later = utc_now() + timedelta(days=91)
    assert run(database, PruneCategory.STORAGE_TRANSITIONS, later) == 0
    assert run(database, PruneCategory.FINISHED_WORK, later) == 1
    with database.session() as session:
        assert queue_storage_transitions(session) == 0
    assert run(database, PruneCategory.STORAGE_TRANSITIONS, later) == 1
    with database.session() as session:
        assert queue_storage_transitions(session) == 0
        assert session.scalar(select(func.count()).select_from(StorageTransitionRow)) == 0


def test_unpublished_transition_and_permanent_fixture_keys_survive(database: Database) -> None:
    transition(database, 1)
    now = utc_now()
    with database.session() as session:
        session.add(
            CommittedWork(
                id=uuid4(),
                kind="fixture.load",
                payload={},
                idempotency_key="permanent-fixture",
                created_at=now,
                processed_at=now,
            )
        )
    later = now + timedelta(days=91)
    assert run(database, PruneCategory.STORAGE_TRANSITIONS, later) == 0
    assert run(database, PruneCategory.FINISHED_WORK, later) == 0
    with database.session() as session:
        assert queue_storage_transitions(session) == 1


def test_active_request_still_protects_its_work_key(database: Database) -> None:
    now, key = utc_now(), "fictional-retained-request"
    with database.session() as session:
        session.add(RequestRow(id=key, fingerprint="a" * 64, result={}, created_at=now))
        session.add(
            CommittedWork(
                id=uuid4(),
                kind="storage.policy.changed",
                payload={"revision": 1},
                idempotency_key=key + ":projection",
                created_at=now,
                processed_at=now,
            )
        )
    assert run(database, PruneCategory.FINISHED_WORK, now + timedelta(days=91)) == 0
    with database.session() as session:
        row = session.get(RequestRow, key)
        assert row is not None
        session.delete(row)
    assert run(database, PruneCategory.FINISHED_WORK, now + timedelta(days=91)) == 1
