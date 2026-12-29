"""Actual PostgreSQL quiet-period pruning never revalidates expired cursors."""

from datetime import timedelta

import pytest
from bunnyui.domain.observations import Cursor, utc_now
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState, UIEvent
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui_fixture import fixture_batch
from sqlalchemy import select, update

pytestmark = pytest.mark.integration


def test_retention_floor_survives_repeated_quiet_pruning_and_next_commit(
    database: Database,
) -> None:
    repository = PostgresObservationRepository(database)
    old_cursor = repository.read_snapshot().cursor
    repository.submit_fixture(fixture_batch(), "fixture:retention")
    with Projector(database) as projector:
        assert projector.run_once() == 1
        current_cursor = repository.read_snapshot().cursor
        current_sequence = Cursor.parse(current_cursor).sequence
        with database.session() as session:
            session.execute(update(UIEvent).values(occurred_at=utc_now() - timedelta(hours=2)))
        for _ in range(2):
            assert projector.run_once() == 0
            expired = repository.read_events(old_cursor, frozenset({"observe:read"}))
            assert expired.resync and expired.reason == "cursor_expired"
            current = repository.read_events(current_cursor, frozenset({"observe:read"}))
            assert not current.resync and current.events == ()
            assert current.cursor == current_cursor
            with database.session() as session:
                state = session.get(RuntimeState, 1)
                assert state is not None and state.retained_from == current_sequence + 1
                assert tuple(session.scalars(select(UIEvent))) == ()
        repository.append_watch("fixture-ridge", True, "watch:after-retention")
        assert projector.run_once() == 1
    following = repository.read_events(current_cursor, frozenset({"observe:read"}))
    assert not following.resync
    assert len(following.events) == 1 and following.events[0].kind == "node.watched"
    assert Cursor.parse(following.events[0].cursor).sequence == current_sequence + 1
    assert following.cursor == repository.read_snapshot().cursor
    assert (
        repository.read_events(old_cursor, frozenset({"observe:read"})).reason == "cursor_expired"
    )
