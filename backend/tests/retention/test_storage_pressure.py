"""Storage decisions survive failed measurements, and refused detail stays counted."""

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from bunnyui.domain.retention import (
    DEFAULT_FREE_RESERVE,
    DEFAULT_STORAGE_LIMIT,
    StoragePolicy,
    StorageStage,
)
from bunnyui.domain.rollups import Completeness, Grain, RollupFamily
from bunnyui.storage.database import Database
from bunnyui.storage.disk_usage import (
    StoragePolicyConflict,
    StorageProbe,
    free_space,
    probe_storage,
    projected_days_remaining,
    read_policy,
    read_storage_status,
    record_probe,
    record_storage_loss,
    save_policy,
)
from bunnyui.storage.retention_tables import StorageTransitionRow
from bunnyui.storage.rollups import read_bucket_status
from bunnyui.storage.source_tables import SourceCoverageRow
from sqlalchemy import select

from backend.tests.retention.support import (
    DAY,
    SOURCE,
    TODAY,
    at,
    compute,
    count,
    hour,
    store,
    totals,
)

pytestmark = pytest.mark.integration


def limit(database: Database) -> None:
    with database.session() as session:
        assert save_policy(session, StoragePolicy(1000, 100), 1) == 2


def decide(
    database: Database,
    used: int | None,
    wal: int | None,
    free: int | None,
    minutes: int = 0,
) -> StorageStage:
    probe = StorageProbe(DAY + timedelta(minutes=minutes), used, wal, free)
    with database.session() as session:
        record_probe(session, probe)
        status = read_storage_status(session)
    assert status.unknown_probes == probe.unknown
    return status.pressure.stage


def test_real_measurements_report_each_missing_value(database: Database, tmp_path: Path) -> None:
    with database.session() as session:
        probe = probe_storage(session, tmp_path, DAY)
        missing = probe_storage(session, tmp_path / "absent", DAY)
        unset = probe_storage(session, None, DAY)
    assert probe.database_bytes is not None and probe.database_bytes > 0
    # Reading the WAL directory needs a privilege that a restricted role can lack.
    assert (probe.wal_bytes is None) == ("wal" in probe.unknown)
    assert probe.free_bytes is not None and probe.free_bytes >= 0
    current_free = free_space(tmp_path)
    assert current_free is not None and current_free >= 0
    # Other processes can allocate or free blocks between these independent probes.
    assert missing.free_bytes is None and "free_space" in missing.unknown
    assert unset.free_bytes is None and "free_space" in unset.unknown


def test_storage_is_unknown_until_it_is_measured(database: Database) -> None:
    with database.session() as session:
        assert read_policy(session) == (
            StoragePolicy(DEFAULT_STORAGE_LIMIT, DEFAULT_FREE_RESERVE),
            1,
        )
        status = read_storage_status(session)
    assert status.pressure.stage is StorageStage.UNKNOWN and status.checked_at is None
    assert decide(database, None, None, None) is StorageStage.UNKNOWN
    # A low size without a free-space value is not reported as normal.
    assert decide(database, 10, 0, None) is StorageStage.UNKNOWN
    assert decide(database, 10, 0, 10 * DEFAULT_FREE_RESERVE) is StorageStage.NORMAL
    # An older free-space value cannot establish that storage is still normal.
    assert decide(database, 10, 0, None) is StorageStage.UNKNOWN


def test_a_failed_probe_keeps_the_restriction_that_it_could_have_cleared(
    database: Database,
) -> None:
    limit(database)
    assert decide(database, 900, 70, 500) is StorageStage.STOPPED
    assert decide(database, None, None, None) is StorageStage.STOPPED
    assert decide(database, 850, None, 500) is StorageStage.STOPPED
    assert decide(database, 10, None, 500) is StorageStage.STOPPED
    assert decide(database, 850, 0, 500) is StorageStage.RAW_LIMITED
    # The reserve caused this stage, so only a new free-space value can clear it.
    assert decide(database, 100, 0, 99) is StorageStage.STOPPED
    assert decide(database, 100, 0, None) is StorageStage.STOPPED
    assert decide(database, 100, 0, 100) is StorageStage.NORMAL


def test_one_known_size_is_enough_to_restrict_detail(database: Database) -> None:
    limit(database)
    assert decide(database, 970, None, None) is StorageStage.STOPPED


def test_sizes_recover_while_free_space_was_never_measured(database: Database) -> None:
    limit(database)
    assert decide(database, 970, 0, None) is StorageStage.STOPPED
    # The failed size probes could hide growth, so they clear nothing.
    assert decide(database, None, None, None) is StorageStage.STOPPED
    assert decide(database, 860, 0, None) is StorageStage.RAW_LIMITED
    # Space returned, but nothing shows that the free space is sufficient.
    assert decide(database, 100, 0, None) is StorageStage.UNKNOWN
    with database.session() as session:
        rows = session.scalars(select(StorageTransitionRow)).all()
    assert {(row.from_stage, row.to_stage) for row in rows} == {
        ("unknown", "stopped"),
        ("stopped", "raw_limited"),
        ("raw_limited", "unknown"),
    }


def test_a_size_that_was_never_measured_holds_no_restriction(database: Database) -> None:
    limit(database)
    # A restricted role can never read the WAL directory.
    assert decide(database, 970, None, 500) is StorageStage.STOPPED
    assert decide(database, 100, None, 500) is StorageStage.UNKNOWN
    # After one known value, a failed WAL probe can hide growth again.
    assert decide(database, 900, 70, 500) is StorageStage.STOPPED
    assert decide(database, 100, None, 500) is StorageStage.STOPPED


def test_only_a_breached_reserve_outlives_its_free_space_probe(database: Database) -> None:
    limit(database)
    assert decide(database, 970, 0, 500) is StorageStage.STOPPED
    # The reserve was intact, so the sizes alone caused that stage.
    assert decide(database, 100, 0, None) is StorageStage.UNKNOWN
    assert decide(database, 970, 0, 99) is StorageStage.STOPPED
    for _ in range(2):
        assert decide(database, 100, 0, None) is StorageStage.STOPPED
    assert decide(database, 100, 0, 100) is StorageStage.NORMAL


@pytest.mark.parametrize(
    ("free", "stage"), [(None, StorageStage.UNKNOWN), (99, StorageStage.STOPPED)]
)
def test_a_higher_limit_lifts_only_the_restriction_that_the_sizes_caused(
    database: Database, free: int | None, stage: StorageStage
) -> None:
    limit(database)
    decide(database, 970, 0, free)
    assert decide(database, 970, 0, None) is StorageStage.STOPPED
    with database.session() as session:
        assert save_policy(session, StoragePolicy(10_000, 100), 2) == 3
        assert read_storage_status(session).pressure.stage is stage
    assert decide(database, 970, 0, None) is stage


def test_every_change_of_stage_is_recorded_once(database: Database) -> None:
    limit(database)
    for minutes, used in enumerate((100, 760, 770, 860, 100)):
        decide(database, used, 0, 500, minutes)
    with database.session() as session:
        rows = session.scalars(
            select(StorageTransitionRow).order_by(StorageTransitionRow.occurred_at)
        ).all()
    assert [(row.from_stage, row.to_stage, row.stored_bytes) for row in rows] == [
        ("unknown", "normal", 100),
        ("normal", "warning", 760),
        ("warning", "raw_limited", 860),
        ("raw_limited", "normal", 100),
    ]
    assert {row.policy_revision for row in rows} == {2}


def test_a_policy_change_needs_the_current_revision_and_applies_at_once(
    database: Database,
) -> None:
    decide(database, 760, 0, 2 * DEFAULT_FREE_RESERVE)
    limit(database)
    with database.session() as session:
        assert read_storage_status(session).pressure.stage is StorageStage.WARNING
    with pytest.raises(StoragePolicyConflict), database.session() as session:
        save_policy(session, StoragePolicy(1, 0), 1)
    with database.session() as session:
        assert read_policy(session) == (StoragePolicy(1000, 100), 2)


def test_growth_projection_requires_growth_between_days(database: Database) -> None:
    limit(database)

    def remaining() -> int | None:
        with database.session() as session:
            return projected_days_remaining(session, DAY.date() + timedelta(days=5))

    decide(database, 100, 0, 500)
    assert remaining() is None
    # A failed probe adds no sample, because its size would be an old one.
    decide(database, None, 0, 500, minutes=2 * 24 * 60)
    assert remaining() is None
    decide(database, 200, 0, 500, minutes=4 * 24 * 60)
    # It grows by 25 bytes a day, and 800 remain.
    assert remaining() == 32
    with database.session() as session:
        assert projected_days_remaining(session, DAY.date() + timedelta(days=30)) is None
    decide(database, 50, 0, 500, minutes=5 * 24 * 60)
    assert remaining() is None


def test_refused_detail_is_one_counted_gap_in_each_hour(database: Database) -> None:
    store(database)
    with database.session() as session:
        for since, until, refused in (
            (at(10.25), at(10.5), 3),
            (at(10.5), at(10.75), 4),
            (at(11.5), at(11.75), 5),
        ):
            record_storage_loss(session, SOURCE, since, until, refused)
        with pytest.raises(ValueError):
            record_storage_loss(session, SOURCE, at(10), at(10), 1)
        with pytest.raises(ValueError):
            record_storage_loss(session, SOURCE, at(10), at(11), 0)
    assert count(database, SourceCoverageRow) == 2
    compute(database, at(30))
    dropped = [
        totals(database, RollupFamily.COVERAGE, bucket)[(SOURCE,)]
        for bucket in (hour(10), hour(11), TODAY)
    ]
    assert [row["dropped_count"] for row in dropped] == [7, 5, 12]
    assert [row["gap_us"] for row in dropped] == [1_800_000_000, 900_000_000, 2_700_000_000]
    with database.session() as session:
        (status,) = read_bucket_status(session, Grain.HOURLY, at(10), at(11))
    assert status.completeness is Completeness.LOSS_RECORDED


def test_free_space_uses_blocks_available_to_the_process(monkeypatch: pytest.MonkeyPatch) -> None:
    from bunnyui.storage import disk_usage

    def stat(_path: Path) -> SimpleNamespace:
        return SimpleNamespace(f_bavail=7, f_bfree=19, f_frsize=4096)

    monkeypatch.setattr(disk_usage.os, "statvfs", stat)
    assert free_space(Path("/fictional-volume")) == 7 * 4096
