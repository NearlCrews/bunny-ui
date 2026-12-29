"""Records from before the admission floor are dropped, and never bring an expired day back."""

from datetime import timedelta

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import ObservationHistoryRow, WorkQuarantineRow
from bunnyui.storage.ingestion_maintenance import detail_admission_floor, late_receipt_reason
from bunnyui.storage.projector import Projector
from bunnyui.storage.retention import read_floors
from sqlalchemy import select, text

from backend.tests.data.test_partition_maintenance import existing
from backend.tests.maintenance_worker.support import (
    admit,
    drain,
    drop_reasons,
    events_after,
    scheduled,
    start_cursor,
    waiting,
)
from backend.tests.mqtt.test_ingestion import seed
from backend.tests.retention.support import (
    DAY,
    EXPIRED,
    NEXT_DAY,
    at,
    count,
    set_floors,
    store,
    store_history,
    store_node,
)
from backend.tests.retention.test_maintenance import Host

pytestmark = pytest.mark.integration


def test_claiming_and_projection_use_the_same_floor(database: Database) -> None:
    with database.session() as session:
        assert late_receipt_reason(session, utc_now() - timedelta(days=80)) is None
    newer, older = utc_now() - timedelta(hours=36), utc_now() - timedelta(days=90)
    # Whichever floor is newer decides. A mismatch would wait for a day that nobody creates.
    for late, detail in ((newer, older), (older, newer)):
        set_floors(database, late_floor=late, settled_floor=older, detail_floor=detail)
        with database.session() as session:
            assert detail_admission_floor(session) == newer
            assert late_receipt_reason(session, newer) is None
            assert late_receipt_reason(session, newer - timedelta(microseconds=1)) is not None


@pytest.mark.parametrize("limit", [1, 100])
def test_expired_work_needs_no_day_and_holds_back_neither_old_nor_current_work(
    database: Database, limit: int
) -> None:
    seed(database)
    now = utc_now()
    # More expired days than one call can create, all in front of the work that matters.
    expired = [admit(database, now - timedelta(days=50 + day), day + 1) for day in range(10)]
    old_at = now - timedelta(days=30)
    old = admit(database, old_at, 100)
    current = admit(database, now, 101)
    set_floors(
        database,
        late_floor=now - timedelta(days=40),
        settled_floor=now - timedelta(days=41),
        detail_floor=now - timedelta(days=41),
    )
    before, cursor = existing(database), start_cursor(database)
    assert old_at.date() not in before
    with Projector(database) as projector:
        with database.session() as blocker:
            blocker.execute(text("LOCK TABLE observation_history IN SHARE UPDATE EXCLUSIVE MODE"))
            finished = 0
            while processed := projector.run_once(limit=limit):
                finished += processed
            # Only the record that still belongs in detail waits for its day.
            assert finished == len(expired) + 1 and waiting(database) == {old}
            assert existing(database) == before
        assert projector.run_once(limit=limit) == 1
    assert existing(database) == before | {old_at.date()}
    assert all(reason is not None for reason in drop_reasons(database, *expired))
    assert drop_reasons(database, old, current) == [None, None]
    with database.session() as session:
        assert set(session.scalars(select(ObservationHistoryRow.receipt_id))) == {old, current}
    assert count(database, WorkQuarantineRow) == 0
    batches = [
        event.payload
        for event in events_after(database, cursor)
        if event.kind == "source.observation"
    ]
    assert sum(int(batch["observations"]) for batch in batches) == len(expired) + 2
    assert sum(int(batch["dropped"]) for batch in batches) == len(expired)


def test_a_retired_day_stays_retired_when_a_late_record_arrives(database: Database) -> None:
    seed(database)
    store(database)
    with database.session() as session:
        store_node(session)
        store_history(session, "expired", [at(10)])
        store_history(session, "kept", [at(30)])
    host = Host(EXPIRED)
    maintenance = scheduled(database, host)
    with Projector(database) as projector:
        for _ in range(12):
            drain(maintenance, projector)
            assert projector.run_once() == 0
            host.wait(301)
        assert DAY.date() not in existing(database)
        with database.session() as session:
            assert read_floors(session).detail == NEXT_DAY
        late = admit(database, at(11), 7)
        assert projector.run_once() == 1
    assert DAY.date() not in existing(database) and waiting(database) == set()
    assert drop_reasons(database, late) != [None]
    assert count(database, ObservationHistoryRow) == 1
