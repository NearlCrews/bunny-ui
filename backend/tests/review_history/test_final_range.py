"""The finalized range covers only an unbroken run of days from the first recorded one."""

from datetime import datetime, timedelta

import pytest
from bunnyui.domain.rollups import ROLLUP_VERSION, Bucket, BucketState, Grain, day_buckets
from bunnyui.domain.workspace import TimeRange
from bunnyui.storage.database import Database
from bunnyui.storage.history_boundary import read_final_summary_range
from bunnyui.storage.rollup_tables import RollupBucketRow
from sqlalchemy import text, update

from backend.tests.history_api.support import Harness
from backend.tests.retention.support import (
    DAY,
    NEXT_DAY,
    at,
    loss,
    packet,
    reception,
    set_floors,
    settle,
    store,
)

pytestmark = pytest.mark.integration
FINAL, OPEN = BucketState.FINAL, BucketState.OPEN


def midnight(day: int) -> datetime:
    return DAY + timedelta(days=day)


def bucket_row(
    start: datetime, grain: Grain, state: BucketState = FINAL, version: int = ROLLUP_VERSION
) -> RollupBucketRow:
    final = state is FINAL
    return RollupBucketRow(
        version=version,
        grain=grain.value,
        bucket_start=start,
        revision=1,
        computed_revision=1 if final else 0,
        state=state.value,
        completeness="complete" if final else None,
        computed_at=start if final else None,
        finalized_at=start if final else None,
        late_changes=0,
    )


def whole_day(
    day: int, state: BucketState = FINAL, *, without: Bucket | None = None
) -> list[RollupBucketRow]:
    buckets = day_buckets(midnight(day).date())
    return [bucket_row(b.start, b.grain, state) for b in buckets if b != without]


def final_range(database: Database) -> TimeRange | None:
    with database.session() as session:
        # The answer describes UTC days in every session time zone.
        session.execute(text("SET LOCAL TIME ZONE 'America/New_York'"))
        return read_final_summary_range(session)


def test_the_range_stops_at_the_first_open_day(database: Database) -> None:
    assert final_range(database) is None
    # The fourth day is final, but it does not continue the first two.
    store(
        database,
        *whole_day(0),
        *whole_day(1),
        *whole_day(2, OPEN),
        *whole_day(3),
    )
    assert final_range(database) == TimeRange(DAY, midnight(2))


@pytest.mark.parametrize("state", [OPEN, None])
@pytest.mark.parametrize(
    "bucket",
    [
        Bucket(NEXT_DAY, Grain.HOURLY),
        Bucket(NEXT_DAY + timedelta(hours=23), Grain.HOURLY),
        Bucket(NEXT_DAY, Grain.DAILY),
    ],
)
def test_one_open_or_missing_bucket_excludes_its_day(
    database: Database, bucket: Bucket, state: BucketState | None
) -> None:
    rows = [*whole_day(0), *whole_day(1, without=bucket), *whole_day(2)]
    if state is not None:
        rows.append(bucket_row(bucket.start, bucket.grain, state))
    store(database, *rows)
    assert final_range(database) == TimeRange(DAY, NEXT_DAY)


def test_a_day_without_any_bucket_ends_the_range(database: Database) -> None:
    store(database, *whole_day(0), *whole_day(2), *whole_day(3))
    assert final_range(database) == TimeRange(DAY, NEXT_DAY)


def test_an_unfinished_first_day_leaves_the_range_unknown(database: Database) -> None:
    # One recorded bucket is enough to show that the summaries began before the final days.
    store(database, bucket_row(at(23), Grain.HOURLY), *whole_day(1), *whole_day(2))
    assert final_range(database) is None


def test_only_the_expected_buckets_of_the_current_version_count(database: Database) -> None:
    missing = Bucket(NEXT_DAY + timedelta(hours=5), Grain.HOURLY)
    other = ROLLUP_VERSION + 1
    store(
        database,
        # Another version neither starts the range earlier nor completes a day.
        bucket_row(midnight(-1), Grain.DAILY, OPEN, other),
        *whole_day(0),
        *whole_day(1, without=missing),
        bucket_row(missing.start, missing.grain, version=other),
        # A 25th row that is no bucket of the contract does not replace the missing hour.
        bucket_row(missing.start + timedelta(minutes=30), Grain.HOURLY),
    )
    assert final_range(database) == TimeRange(DAY, NEXT_DAY)


def test_the_range_does_not_depend_on_retired_detail(database: Database) -> None:
    store(database, *whole_day(0), *whole_day(1))
    for floor in (NEXT_DAY, midnight(30)):
        set_floors(database, detail_floor=floor)
        assert final_range(database) == TimeRange(DAY, midnight(2))


def test_status_reports_a_final_range_without_claiming_complete_collection(
    harness: Harness,
) -> None:
    database = harness.database
    status = harness.read("/storage/status")
    assert status["summary_final_since"] is status["summary_final_until"] is None

    # Collection is first known at 10:00, and it lost records afterward.
    store(
        database,
        packet("p"),
        reception("first", "p", at(10)),
        loss("loss", at(11), at(12), 3),
    )
    settle(database, NEXT_DAY + timedelta(hours=48))
    with database.session() as session:
        session.execute(
            update(RollupBucketRow)
            .where(RollupBucketRow.bucket_start == at(10))
            .values(late_changes=2)
        )
    status = harness.read("/storage/status")
    # The range names computed buckets, so it starts with the day and not with the record.
    assert status["summary_final_since"] == "2026-08-03T00:00:00Z"
    assert status["summary_final_until"] == "2026-08-04T00:00:00Z"
    assert status["detail_floor"] is None
    # Each bucket still says what its final totals leave out.
    page = harness.read(
        "/statistics/receptions",
        since=status["summary_final_since"],
        until=status["summary_final_until"],
        grain="hourly",
    )
    buckets = page["buckets"]
    assert {bucket["state"] for bucket in buckets} == {"final"}
    assert buckets[10]["late_changes"] == 2
    assert buckets[11]["completeness"] == "loss_recorded"
