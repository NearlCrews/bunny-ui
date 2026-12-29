"""A day stays while a later packet or the next day's summaries can still need its rows."""

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from bunnyui.domain.ingestion import MeshObservation, TelemetryValue
from bunnyui.domain.packet_windows import STORED_BASIS
from bunnyui.domain.retention import ROLLUP_FINAL_DELAY
from bunnyui.domain.rollups import (
    MAX_OCCURRENCE,
    BlockedReason,
    Bucket,
    BucketState,
    Completeness,
    Grain,
    RollupFamily,
)
from bunnyui.runtime.maintenance import Maintenance
from bunnyui.storage import ingestion, meshcore_ingestion
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import PacketFact, ReceptionFact
from bunnyui.storage.partition_maintenance import partition_days
from bunnyui.storage.retention import RetirementPhase, RetirementStep, read_floors
from bunnyui.storage.rollups import BucketStatus, read_bucket_status
from sqlalchemy import select

from backend.tests.maintenance_ingestion.support import finish, open_day
from backend.tests.mqtt.test_ingestion import apply, delivery, observation, seed
from backend.tests.retention.support import (
    DAY,
    EXPIRED,
    NEXT_DAY,
    TODAY,
    at,
    set_floors,
    settle,
    store,
    store_history,
    store_node,
    totals,
)
from backend.tests.retention.test_maintenance import RULES, Host, attached, drain
from backend.tests.retention.test_retirement import fold, refusal, retire

ONE_DAY = timedelta(days=1)
TOMORROW = Bucket(NEXT_DAY, Grain.DAILY)
DETACHING = RetirementStep(DAY.date(), RetirementPhase.DETACHING)


def retire_completely(database: Database) -> None:
    while (step := retire(database)) is not None:
        assert step.day == DAY.date() and step.retry is None
    assert not attached(database)


def statuses(database: Database, grain: Grain) -> tuple[BucketStatus, ...]:
    with database.session() as session:
        return read_bucket_status(session, grain, NEXT_DAY, NEXT_DAY + ONE_DAY)


def measured(received_at: datetime, voltage: float) -> MeshObservation:
    return replace(observation(received_at), telemetry=(TelemetryValue("voltage", voltage, "V"),))


def test_every_reader_of_earlier_copies_uses_the_same_windows() -> None:
    assert timedelta(hours=72, minutes=20) == STORED_BASIS == ingestion.STORED_BASIS
    assert timedelta(minutes=10) == MAX_OCCURRENCE == ingestion.PROPAGATION_WINDOW
    # MeshCore looks back by two of its own windows.
    assert 2 * meshcore_ingestion.PROPAGATION_WINDOW < STORED_BASIS


@pytest.mark.integration
def test_a_waiting_replay_on_the_next_day_keeps_the_packet_that_it_repeats(
    database: Database,
) -> None:
    repository = seed(database)
    original = apply(database, repository, delivery("original", observation(at(23.9))))
    replay = delivery("replay", observation(NEXT_DAY + timedelta(hours=20)), delayed=True)
    waiting = repository.append(replay)
    set_floors(database)
    settle(database, EXPIRED)
    fold(database)
    with database.session() as session:
        # The day itself is settled, so only the later record still needs it.
        settled = read_floors(session).settled
        assert settled is not None and settled > NEXT_DAY
    assert refusal(database) is BlockedReason.LATER_PACKETS_ADMISSIBLE
    assert attached(database)

    open_day(database, NEXT_DAY)
    result = finish(database, waiting.work_id)
    assert (result["status"], result["possible_replay"]) == ("projected", True)
    assert (result["packet_id"], result["counts_as_traffic"]) == (original["packet_id"], False)

    settle(database, EXPIRED)
    assert retire(database) == DETACHING
    retire_completely(database)
    # The replay never became a packet of its own, before or after the retirement.
    assert totals(database, RollupFamily.PACKETS, TOMORROW, scope="all") == {}
    (packets,) = totals(database, RollupFamily.PACKETS, TODAY, scope="all").values()
    assert packets["packets"] == 1
    with database.session() as session:
        assert set(session.scalars(select(PacketFact.id))) == {original["packet_id"]}
        assert set(session.scalars(select(ReceptionFact.id))) == {result["receipt_id"]}


@pytest.mark.integration
def test_a_metric_reported_across_midnight_is_sampled_once(database: Database) -> None:
    repository = seed(database)
    first, second = NEXT_DAY - timedelta(minutes=5), NEXT_DAY + timedelta(minutes=3)
    packets = {
        apply(database, repository, delivery(name, measured(received_at, voltage)))["packet_id"]
        for name, received_at, voltage in (("first", first, 4.0), ("second", second, 3.0))
    }
    assert len(packets) == 1
    # Nothing can join the packet now, but the next day's summaries are still open.
    set_floors(database, late_floor=NEXT_DAY + STORED_BASIS)
    settle(database, NEXT_DAY + ROLLUP_FINAL_DELAY)
    fold(database)
    assert refusal(database) is BlockedReason.NEXT_DAY_NOT_FINAL
    assert attached(database)

    settle(database, NEXT_DAY + ONE_DAY + ROLLUP_FINAL_DELAY)
    assert retire(database) == DETACHING
    retire_completely(database)
    (sample,) = totals(database, RollupFamily.TELEMETRY, TODAY).values()
    assert (sample["samples"], sample["value_sum"]) == (1, 4.0)
    for bucket in (TOMORROW, Bucket(NEXT_DAY, Grain.HOURLY)):
        assert totals(database, RollupFamily.TELEMETRY, bucket) == {}


def store_day_before_a_gap(database: Database) -> None:
    """Store one day of history, and nothing for the day after it."""
    store(database)
    with database.session() as session:
        store_node(session)
        store_history(session, "only", [at(10)])
        assert NEXT_DAY.date() not in partition_days(session)
    set_floors(database)


@pytest.mark.integration
def test_a_next_day_that_was_never_recorded_is_summarized_before_retirement(
    database: Database,
) -> None:
    store_day_before_a_gap(database)
    settle(database, EXPIRED)
    fold(database)
    # Seeding began after the gap, and it never looks back.
    assert [status.state for status in statuses(database, Grain.DAILY)] == [None]
    for _ in range(2):
        assert refusal(database) is BlockedReason.NEXT_DAY_NOT_FINAL
        # The refusal kept the new buckets, so finalization can now reach them.
        states = [status.state for grain in Grain for status in statuses(database, grain)]
        assert states == [BucketState.OPEN] * 25
    settle(database, EXPIRED)
    assert retire(database) == DETACHING
    (day,) = statuses(database, Grain.DAILY)
    assert (day.state, day.completeness) == (BucketState.FINAL, Completeness.COMPLETE)
    retire_completely(database)


@pytest.mark.integration
def test_the_scheduler_retires_a_day_before_a_gap(database: Database, tmp_path: Path) -> None:
    store_day_before_a_gap(database)
    host = Host(EXPIRED)
    maintenance = Maintenance(
        database.session, database.engine, RULES, free_space_path=tmp_path, clock=host.clock
    )
    for _ in range(12):
        drain(maintenance, host)
        host.wait(301)
    assert not attached(database)
    with database.session() as session:
        assert read_floors(session).detail == NEXT_DAY
