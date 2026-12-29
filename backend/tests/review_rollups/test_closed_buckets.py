"""A bucket that was computed while it was in progress is completed after it closes."""

from datetime import datetime, timedelta

import pytest
from bunnyui.domain.rollups import Bucket, BucketState, Grain, RollupFamily
from bunnyui.storage.database import Database
from bunnyui.storage.rollup_tables import RollupBucketRow
from bunnyui.storage.rollups import BucketStatus, read_backlog, read_bucket_status
from sqlalchemy import update

from backend.tests.retention.support import DAY, SOURCE, compute, coverage, store, totals

pytestmark = pytest.mark.integration
MINUTE = 60_000_000
INSTANT = timedelta(microseconds=1)
STOPPED = DAY + timedelta(minutes=30)
COMPUTED = DAY + timedelta(minutes=31)
DURATIONS = ("connected_us", "limited_us", "gap_us", "unknown_us", "unrecorded_us")


def status(database: Database, bucket: Bucket, now: datetime) -> BucketStatus:
    with database.session() as session:
        (found,) = read_bucket_status(session, bucket.grain, bucket.start, bucket.end, now=now)
    return found


def outdated(database: Database, now: datetime) -> int:
    with database.session() as session:
        return read_backlog(session, now).outdated


@pytest.mark.parametrize(("grain", "waiting"), [(Grain.HOURLY, 1), (Grain.DAILY, 25)])
def test_a_closed_bucket_is_computed_once_more_without_a_mark(
    database: Database, grain: Grain, waiting: int
) -> None:
    bucket = Bucket(DAY, grain)
    store(database, coverage("connected", DAY, STOPPED, "connected"))
    assert bucket in compute(database, COMPUTED)
    before = totals(database, RollupFamily.COVERAGE, bucket)[(SOURCE,)]
    assert (before["connected_us"], before["unrecorded_us"]) == (30 * MINUTE, MINUTE)
    # Until the bucket closes, these totals describe all of its time that has passed.
    assert status(database, bucket, bucket.end - INSTANT).current

    # The connector stopped, so nothing marks the bucket again.
    assert not status(database, bucket, bucket.end).current
    # The other 23 hours of the day were never computed, and they close with it.
    assert outdated(database, bucket.end) == waiting

    assert compute(database, bucket.end).count(bucket) == 1
    row = totals(database, RollupFamily.COVERAGE, bucket)[(SOURCE,)]
    length = grain.length // INSTANT
    assert (row["connected_us"], row["unrecorded_us"]) == (30 * MINUTE, length - 30 * MINUTE)
    assert sum(row[name] for name in DURATIONS) == length
    assert outdated(database, bucket.end) == 0

    # One computation after the end is enough, however long the bucket then stays open.
    later = bucket.end + timedelta(hours=40)
    found = status(database, bucket, later)
    assert found.state is BucketState.OPEN and found.current
    assert found.computed_at == bucket.end
    assert bucket not in compute(database, later)


@pytest.mark.parametrize("grain", list(Grain))
def test_time_alone_never_changes_a_final_bucket(database: Database, grain: Grain) -> None:
    bucket = Bucket(DAY, grain)
    store(database, coverage("connected", DAY, STOPPED, "connected"))
    compute(database, COMPUTED)
    before = totals(database, RollupFamily.COVERAGE, bucket)
    with database.session() as session:
        # Finalization computes a closed bucket, so only a direct change can store this one.
        session.execute(
            update(RollupBucketRow)
            .where(RollupBucketRow.grain == grain.value, RollupBucketRow.bucket_start == DAY)
            .values(state=BucketState.FINAL.value, finalized_at=COMPUTED)
        )
    later = bucket.end + timedelta(hours=40)
    assert status(database, bucket, later).current
    assert bucket not in compute(database, later)
    assert totals(database, RollupFamily.COVERAGE, bucket) == before
