"""Every hour of a UTC day describes the same sources, so its hours add up to the day."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from bunnyui.domain.rollups import Bucket, Grain, RollupFamily, day_buckets
from bunnyui.storage.database import Database
from bunnyui.storage.disk_usage import record_storage_loss
from bunnyui.storage.ingest_tables import IngestionReceiptRow
from bunnyui.storage.ingestion_maintenance import (
    LATE_BEYOND_WINDOW,
    record_drop_coverage,
    record_omission,
)
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.quarantine import quarantine_work
from bunnyui.storage.rollup_tables import RollupBucketRow
from bunnyui.storage.rollups import (
    DirtyMarks,
    ensure_day_buckets,
    finalize_next,
    read_bucket_status,
    recompute_next,
)
from bunnyui.storage.source_projection import project_source_work
from bunnyui.storage.source_tables import SourceConfigurationRow, SourceCoverageRow
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.tests.maintenance_ingestion.support import HOUR, hour_at
from backend.tests.maintenance_ingestion.test_summary_marks import work
from backend.tests.mqtt.test_ingestion import NOW, seed
from backend.tests.retention.support import (
    OTHER_SOURCE,
    SOURCE,
    coverage,
    loss,
    set_floors,
    store,
    totals,
)

pytestmark = pytest.mark.integration
MINUTE = 60_000_000
INSTANT = timedelta(microseconds=1)
TODAY = NOW.replace(hour=0)
YESTERDAY, TOMORROW = TODAY - 24 * HOUR, TODAY + 24 * HOUR
CLOSED = TOMORROW + HOUR
# Longer than the shortest time between two computations of either grain.
PAUSE = timedelta(minutes=6)
DURATIONS = ("connected_us", "limited_us", "gap_us", "unknown_us", "unrecorded_us")
type Writer = Callable[[Session, datetime], object]


def daily(day: datetime) -> Bucket:
    return Bucket(day, Grain.DAILY)


def prepare(database: Database, *days: datetime) -> None:
    seed(database)
    store(database)
    with database.session() as session:
        ensure_day_buckets(session, (day.date() for day in days))


def refresh(database: Database, now: datetime) -> None:
    while True:
        with database.session() as session:
            if recompute_next(session, now) is None:
                return


def revisions(database: Database) -> dict[Bucket, int]:
    with database.session() as session:
        return {
            Bucket(row.bucket_start.astimezone(UTC), Grain(row.grain)): row.revision
            for row in session.scalars(select(RollupBucketRow))
        }


def marked(database: Database, write: Writer, at: datetime) -> set[Bucket]:
    before = revisions(database)
    with database.session() as session:
        write(session, at)
    after = revisions(database)
    return {bucket for bucket, revision in after.items() if revision != before.get(bucket)}


def assert_hours_add_up(database: Database, day: datetime) -> None:
    total = totals(database, RollupFamily.COVERAGE, daily(day))
    hours = [
        totals(database, RollupFamily.COVERAGE, bucket)
        for bucket in day_buckets(day.date())
        if bucket.grain is Grain.HOURLY
    ]
    assert total and all(set(hour) == set(total) for hour in hours)
    for source, expected in total.items():
        assert {name: sum(hour[source][name] for hour in hours) for name in expected} == expected
        assert sum(expected[name] for name in DURATIONS) == 24 * 60 * MINUTE
        for hour in hours:
            assert sum(hour[source][name] for name in DURATIONS) == 60 * MINUTE


# One day


def heard(row: SourceCoverageRow, source: str) -> SourceCoverageRow:
    row.source_id = source
    return row


def test_hours_add_up_to_the_day_for_every_known_source(database: Database) -> None:
    prepare(database, YESTERDAY, TODAY, TOMORROW)

    def at(hours: float) -> datetime:
        return TODAY + hours * HOUR

    store(
        database,
        coverage("connected", at(0), at(1), "connected"),
        loss("loss", at(0.25), at(0.5), 3),
        coverage("doubt", at(0.75), at(1.25), "unknown", "uncertainty"),
        coverage("limited", at(5.5), at(6.5), "limited"),
        # This loss began yesterday, which counts what it dropped.
        heard(loss("crossing", at(-1), at(2.5), 4), OTHER_SOURCE),
        # The first health report of a source is one point in time.
        heard(coverage("point", at(7.5), at(7.5), "connected"), "point-source"),
        # Its end is exclusive, so today never knew this source.
        heard(coverage("ended", at(-2), at(0), "connected"), "ended-source"),
    )
    refresh(database, TOMORROW + 25 * HOUR)
    for day in (YESTERDAY, TODAY):
        assert_hours_add_up(database, day)

    today = totals(database, RollupFamily.COVERAGE, daily(TODAY))
    yesterday = totals(database, RollupFamily.COVERAGE, daily(YESTERDAY))
    assert set(today) == {(SOURCE,), (OTHER_SOURCE,), ("point-source",)}
    assert set(yesterday) == {(OTHER_SOURCE,), ("ended-source",)}
    assert today[(SOURCE,)] == {
        "connected_us": 30 * MINUTE,
        "limited_us": 60 * MINUTE,
        "gap_us": 15 * MINUTE,
        "unknown_us": 30 * MINUTE,
        "unrecorded_us": (24 * 60 - 135) * MINUTE,
        "loss_us": 15 * MINUTE,
        "dropped_count": 3,
    }
    assert today[("point-source",)]["unrecorded_us"] == 24 * 60 * MINUTE
    other = (today[(OTHER_SOURCE,)], yesterday[(OTHER_SOURCE,)])
    assert [row["dropped_count"] for row in other] == [0, 4]
    assert [row["loss_us"] for row in other] == [150 * MINUTE, 60 * MINUTE]
    # Nothing was recorded on this day, so no source is invented for it.
    for bucket in day_buckets(TOMORROW.date()):
        assert totals(database, RollupFamily.COVERAGE, bucket) == {}


# The first coverage of a day


def changed_source(session: Session, at: datetime) -> None:
    project_source_work(session, work("mqtt.source.changed", {"source_id": SOURCE}, at))


def reported_gap(session: Session, at: datetime) -> None:
    epoch = session.scalars(select(RuntimeState.epoch)).one()
    payload = {
        "restore_epoch": str(epoch),
        "source_id": SOURCE,
        "gap_id": str(uuid4()),
        "since": at.isoformat(),
        "until": (at + INSTANT).isoformat(),
        "reason": "spool_limit",
        "count": 4,
    }
    project_source_work(session, work("mqtt.source.gap", payload, at))


def storage_loss(session: Session, at: datetime) -> DirtyMarks:
    return record_storage_loss(session, SOURCE, at, at + INSTANT, 1)


def limited_detail(session: Session, at: datetime) -> None:
    receipt = IngestionReceiptRow(source_id=SOURCE, received_at=at)
    record_omission(session, receipt, "fictional", "Fictional limit")


def late_record(session: Session, at: datetime) -> None:
    receipt = IngestionReceiptRow(source_id=SOURCE, received_at=at, drop_reason=LATE_BEYOND_WINDOW)
    record_drop_coverage(session, receipt)


def quarantined_report(session: Session, at: datetime) -> None:
    """Quarantine stores its loss before it marks it, and does not name the source."""
    item = work("mqtt.source.health", {"source_id": SOURCE}, at)
    session.add(item)
    session.flush()
    quarantine_work(session, item, "invalid_work_payload")


@pytest.mark.parametrize(
    "write",
    [
        changed_source,
        reported_gap,
        storage_loss,
        limited_detail,
        late_record,
        quarantined_report,
    ],
)
def test_only_the_first_coverage_of_a_day_updates_all_of_its_hours(
    database: Database, write: Writer
) -> None:
    prepare(database, TODAY)
    refresh(database, CLOSED)
    assert totals(database, RollupFamily.COVERAGE, hour_at(TODAY)) == {}

    assert marked(database, write, NOW) == set(day_buckets(TODAY.date()))
    with database.session() as session:
        hours = read_bucket_status(session, Grain.HOURLY, TODAY, TOMORROW, now=CLOSED)
    assert not any(hour.current for hour in hours)
    refresh(database, CLOSED + PAUSE)
    assert_hours_add_up(database, TODAY)

    # A later change concerns its own hour only, so frequent reports stay cheap.
    later = NOW + timedelta(seconds=5)
    assert marked(database, write, later) == {hour_at(NOW), daily(TODAY)}
    refresh(database, CLOSED + 2 * PAUSE)
    assert_hours_add_up(database, TODAY)


def test_a_timeline_that_passes_midnight_joins_the_new_day_once(database: Database) -> None:
    prepare(database, TODAY, TOMORROW)
    before, after = TOMORROW - timedelta(seconds=2), TOMORROW + timedelta(seconds=3)
    assert marked(database, changed_source, before) == set(day_buckets(TODAY.date()))
    assert marked(database, changed_source, after) == {
        hour_at(before),
        daily(TODAY),
        *day_buckets(TOMORROW.date()),
    }
    following = after + timedelta(seconds=5)
    assert marked(database, changed_source, following) == {hour_at(TOMORROW), daily(TOMORROW)}
    refresh(database, TOMORROW + 25 * HOUR)
    for day in (TODAY, TOMORROW):
        assert_hours_add_up(database, day)


# Withdrawn coverage


def test_a_shortened_uncertainty_leaves_the_days_that_it_no_longer_reaches(
    database: Database,
) -> None:
    prepare(database, YESTERDAY, TODAY, TOMORROW)
    with database.session() as session:
        source = session.get(SourceConfigurationRow, SOURCE)
        assert source is not None
        source.kind = "direct"
    verified = YESTERDAY + 12 * HOUR

    def failed(detected: datetime) -> Writer:
        def write(session: Session, at: datetime) -> None:
            health = {
                "state": "upstream_unavailable",
                "radio_verified_at": verified.isoformat(),
                "failure_detected_at": detected.isoformat(),
            }
            payload = {
                "source_id": SOURCE,
                "generation": 7,
                "revision": 1,
                "occurred_at": at.isoformat(),
                "health": health,
            }
            project_source_work(session, work("mqtt.source.health", payload, at))

        return write

    at, now = TOMORROW + 3 * HOUR, TOMORROW + 4 * HOUR
    expected = {*day_buckets(YESTERDAY.date()), *day_buckets(TODAY.date())}
    assert expected <= marked(database, failed(TODAY + 2 * HOUR), at)
    refresh(database, now)
    assert_hours_add_up(database, TODAY)
    row = totals(database, RollupFamily.COVERAGE, daily(TODAY))[(SOURCE,)]
    assert row["unknown_us"] == 120 * MINUTE

    shorter = marked(database, failed(YESTERDAY + 20 * HOUR), at + timedelta(seconds=5))
    assert set(day_buckets(TODAY.date())) <= shorter
    # Yesterday still knows the source, so its earlier hours are unchanged.
    assert hour_at(YESTERDAY) not in shorter
    refresh(database, now + PAUSE)
    for bucket in day_buckets(TODAY.date()):
        assert totals(database, RollupFamily.COVERAGE, bucket) == {}
    assert_hours_add_up(database, YESTERDAY)
    row = totals(database, RollupFamily.COVERAGE, daily(YESTERDAY))[(SOURCE,)]
    assert row["unknown_us"] == 8 * 60 * MINUTE


# Final hours


def test_a_new_source_is_one_late_change_of_each_final_hour(database: Database) -> None:
    prepare(database, TODAY)
    refresh(database, CLOSED)
    set_floors(database, settled_floor=TODAY + 6 * HOUR)
    now = CLOSED + timedelta(days=5)
    final: list[Bucket] = []
    while True:
        with database.session() as session:
            bucket = finalize_next(session, now)
        if bucket is None:
            break
        final.append(bucket)
    assert final == [hour_at(TODAY + index * HOUR) for index in range(6)]

    with database.session() as session:
        # The other 18 hours and the day are open. The six final totals lack this source.
        assert storage_loss(session, NOW) == DirtyMarks(marked=19, late=6)
    with database.session() as session:
        assert storage_loss(session, NOW + timedelta(seconds=5)) == DirtyMarks(marked=2, late=0)
    refresh(database, now)
    with database.session() as session:
        hours = read_bucket_status(session, Grain.HOURLY, TODAY, TOMORROW, now=now)
    assert [hour.late_changes for hour in hours] == [1] * 6 + [0] * 18
    assert all(hour.current for hour in hours)
    assert totals(database, RollupFamily.COVERAGE, final[-1]) == {}
    row = totals(database, RollupFamily.COVERAGE, hour_at(TODAY + 6 * HOUR))[(SOURCE,)]
    assert row["unrecorded_us"] == 60 * MINUTE
