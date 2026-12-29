"""Every maintenance change to queryable detail has a durable revision, and no event."""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import timedelta

import pytest
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import ReceptionFact
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.retention import (
    REDUCED_DUPLICATES_NOTE,
    TEMPORARY_DUPLICATES_NOTE,
    prune,
    read_floors,
    retire_next,
)
from bunnyui.storage.retention_tables import MaintenanceStateRow, PartitionRetirementRow
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.tests.maintenance_ingestion.support import press
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, seed
from backend.tests.pressure_correctness.test_reduction import (
    DUPLICATES,
    SETTLED,
    TELEMETRY,
    copy,
    finish,
    notes,
)
from backend.tests.retention.support import EXPIRED, NEXT_DAY, count, release_request
from backend.tests.retention.test_pruning import run
from backend.tests.retention.test_retirement import prepare, refusal, retire, store_day

pytestmark = pytest.mark.integration


class Interrupted(Exception):
    """A failure after maintenance has written, and before its transaction commits."""


def revision(database: Database) -> int:
    with database.session() as session:
        return session.scalars(select(MaintenanceStateRow.detail_revision)).one()


def sequence(database: Database) -> int:
    with database.session() as session:
        return session.scalars(select(RuntimeState.sequence)).one()


def store_limited(database: Database, copies: int) -> None:
    """Store alike copies of one packet under pressure, and finalize their summaries."""
    repository = seed(database)
    press(database, 920)
    for index in range(copies):
        data = copy(NOW + timedelta(seconds=index), 0x11111111)
        apply(database, repository, delivery(f"copy-{index}", data))
    finish(database, SETTLED)


def test_a_partial_batch_is_a_change_although_its_note_stays_the_same(database: Database) -> None:
    store_limited(database, 5)
    events = sequence(database)
    assert revision(database) == 0
    # A full batch can have more rows behind it, so the hour is not reported as reduced yet.
    assert run(database, DUPLICATES, SETTLED, limit=2) == 2
    assert TEMPORARY_DUPLICATES_NOTE in notes(database)
    assert revision(database) == 1
    assert run(database, DUPLICATES, SETTLED, limit=2) == 1
    assert REDUCED_DUPLICATES_NOTE in notes(database)
    assert revision(database) == 2
    assert run(database, DUPLICATES, SETTLED, limit=2) == 0
    assert revision(database) == 2
    assert run(database, TELEMETRY, SETTLED) == 5
    assert revision(database) == 3
    assert sequence(database) == events


def test_a_changed_coverage_note_is_a_change_although_no_row_is_removed(
    database: Database,
) -> None:
    # The first and the last copy always stay, so this hour has nothing to remove.
    store_limited(database, 2)
    assert run(database, DUPLICATES, SETTLED) == 0
    assert REDUCED_DUPLICATES_NOTE in notes(database)
    assert (revision(database), count(database, ReceptionFact)) == (1, 2)
    assert run(database, DUPLICATES, SETTLED) == 0
    assert revision(database) == 1


def test_an_interrupted_batch_leaves_neither_a_removal_nor_a_revision(database: Database) -> None:
    store_limited(database, 5)
    with pytest.raises(Interrupted), database.session() as session:
        assert prune(session, DUPLICATES, SETTLED, release_request, limit=2).removed == 2
        # Another reader sees the rows and the revision change together, or not at all.
        assert (revision(database), count(database, ReceptionFact)) == (0, 5)
        raise Interrupted
    assert (revision(database), count(database, ReceptionFact)) == (0, 5)
    assert run(database, DUPLICATES, SETTLED, limit=2) == 2
    assert (revision(database), count(database, ReceptionFact)) == (1, 3)


def test_a_refused_retirement_has_no_revision(database: Database) -> None:
    store_day(database)
    refusal(database)
    assert revision(database) == 0


def test_a_withdrawn_day_has_one_revision_and_its_cleanup_has_none(database: Database) -> None:
    prepare(database)
    events = sequence(database)
    assert revision(database) == 0
    assert retire(database) is not None
    with database.session() as session:
        assert read_floors(session).detail == NEXT_DAY
    assert revision(database) == 1
    # Every later phase removes rows that queries already refuse.
    while retire(database) is not None:
        pass
    assert (revision(database), sequence(database)) == (1, events)


def test_an_interrupted_withdrawal_moves_neither_the_floor_nor_the_revision(
    database: Database,
) -> None:
    prepare(database)

    @contextmanager
    def interrupted() -> Generator[Session]:
        with database.session() as session:
            yield session
            if session.scalar(select(PartitionRetirementRow.day)) is not None:
                raise Interrupted

    with pytest.raises(Interrupted):
        retire_next(interrupted, database.engine, EXPIRED)
    with database.session() as session:
        assert read_floors(session).detail is None
    assert (revision(database), count(database, PartitionRetirementRow)) == (0, 0)
    assert retire(database) is not None
    assert revision(database) == 1
