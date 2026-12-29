"""Limited detail is reduced only after settlement, and every summary stays exact."""

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest
from bunnyui.domain.ingestion import MeshObservation, TelemetryValue
from bunnyui.domain.rollups import (
    BlockedReason,
    Bucket,
    Completeness,
    Grain,
    MaintenanceBlocked,
    RollupFamily,
)
from bunnyui.storage import ingestion
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import LinkFact, ReceptionFact, TelemetryFact
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.retention import (
    PACKET_REACH,
    REDUCED_DUPLICATES_NOTE,
    REDUCED_TELEMETRY_NOTE,
    TEMPORARY_DUPLICATES_NOTE,
    TEMPORARY_TELEMETRY_NOTE,
    PruneCategory,
)
from bunnyui.storage.rollup_tables import RollupBucketRow
from bunnyui.storage.rollups import read_bucket_status
from bunnyui.storage.source_tables import NodeIdentityRow
from sqlalchemy import func, select

from backend.tests.evidence.support import all_facts, rebuild
from backend.tests.maintenance_ingestion.support import HOUR, coverage, hour_at, press
from backend.tests.meshcore import test_projection as mesh
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, observation, seed
from backend.tests.mqtt.test_storage_evidence import workspace
from backend.tests.retention.support import NODE, count, set_floors, settle, store, totals
from backend.tests.retention.test_pruning import run

DUPLICATES, TELEMETRY = PruneCategory.DUPLICATE_RECEPTIONS, PruneCategory.TELEMETRY_SAMPLES
MIDNIGHT = NOW.replace(hour=0)
NEXT_MIDNIGHT = MIDNIGHT + timedelta(days=1)
SETTLED = NOW + timedelta(days=5)
SCOPES = {RollupFamily.PACKETS: "all", RollupFamily.ACTIVE_NODES: "all"}
type Totals = dict[tuple[RollupFamily, Grain], dict[tuple[str, ...], dict[str, Any]]]


def copy(at: datetime, gateway: int, *, hops: int = 2, voltage: float = 3.9) -> MeshObservation:
    """One gateway's copy with a metric. Two of three hops left means that it was relayed."""
    return replace(
        observation(at),
        gateway_id=gateway,
        hop_limit=hops,
        telemetry=(TelemetryValue("voltage", voltage, "V"),),
    )


def summaries(database: Database) -> Totals:
    return {
        (family, bucket.grain): totals(database, family, bucket, scope=SCOPES.get(family))
        for family in RollupFamily
        for bucket in (hour_at(NOW), Bucket(MIDNIGHT, Grain.DAILY))
    }


def finish(database: Database, now: datetime) -> None:
    """Record the guarantees of a running worker, and finalize everything that is settled."""
    store(database)
    set_floors(database)
    settle(database, now)


def late_changes(database: Database, before: datetime) -> int:
    with database.session() as session:
        found = select(func.sum(RollupBucketRow.late_changes)).where(
            RollupBucketRow.bucket_start < before
        )
        return int(session.scalar(found) or 0)


def notes(database: Database) -> set[str]:
    return {note for *_, note, _ in coverage(database, "retention")}


def test_a_packet_cannot_change_after_its_reach() -> None:
    assert PACKET_REACH == ingestion.REPLAY_WINDOW + ingestion.PROPAGATION_WINDOW


@pytest.mark.integration
def test_settled_detail_is_reduced_without_changing_any_summary(database: Database) -> None:
    repository = seed(database, second_source=True)
    press(database, 920)
    # Five relayed copies, two direct copies through one gateway, and one from another source.
    copies = [copy(NOW + timedelta(seconds=index), 0x11111111) for index in range(5)]
    copies += [copy(NOW + timedelta(seconds=5 + index), 0x87654321, hops=3) for index in range(2)]
    for index, data in enumerate(copies):
        apply(database, repository, delivery(f"copy-{index}", data))
    other = delivery("other", copy(NOW + timedelta(seconds=7), 0x22222222), source="second-source")
    apply(database, repository, other)
    # Nothing is omitted yet, and the coverage says so.
    assert (count(database, ReceptionFact), count(database, TelemetryFact)) == (8, 8)
    assert notes(database) == {TEMPORARY_DUPLICATES_NOTE, TEMPORARY_TELEMETRY_NOTE}

    finish(database, SETTLED)
    expected, facts = summaries(database), all_facts(database)
    view = workspace(database)
    (received,) = [
        row["receptions"]
        for key, row in expected[RollupFamily.RECEPTIONS, Grain.DAILY].items()
        if "fictional-source" in key
    ]
    assert received == 7

    # The first and last relayed copy stay, and small batches continue where they stopped.
    assert [run(database, DUPLICATES, SETTLED, limit=2) for _ in range(3)] == [2, 1, 0]
    assert run(database, TELEMETRY, SETTLED) == 7
    assert run(database, TELEMETRY, SETTLED) == 1
    assert run(database, TELEMETRY, SETTLED) == 0
    assert (count(database, ReceptionFact), count(database, TelemetryFact)) == (5, 0)
    assert notes(database) == {REDUCED_DUPLICATES_NOTE, REDUCED_TELEMETRY_NOTE}

    assert summaries(database) == expected
    assert late_changes(database, SETTLED) == 0
    with database.session() as session:
        (status,) = read_bucket_status(session, Grain.HOURLY, NOW, NOW + HOUR)
        identity = session.get(NodeIdentityRow, NODE)
        assert identity is not None
        # Current state follows the newest copy, and never depends on the removed samples.
        assert [metric["value"] for metric in identity.metrics] == [3.9]
        assert identity.metadata_at == NOW + timedelta(seconds=7)
    # The final totals include every copy, so they are complete.
    assert status.completeness is Completeness.COMPLETE
    after = workspace(database)
    assert after.statistics.logical_packets == view.statistics.logical_packets == 1
    assert (view.statistics.receptions, after.statistics.receptions) == (8, 5)
    assert after.links == view.links and all_facts(database)["link_fact"] == facts["link_fact"]
    assert [node.last_heard for node in after.nodes] == [node.last_heard for node in view.nodes]

    # History still holds every copy, so a rebuild restores the same facts.
    assert count(database, ObservationHistoryRow) == 8
    rebuild(database)
    assert all_facts(database) == facts
    assert late_changes(database, SETTLED) == 0


@pytest.mark.integration
def test_a_final_day_still_waits_for_late_replays_of_its_packets(database: Database) -> None:
    repository = seed(database)
    press(database, 920)
    late_evening = NEXT_MIDNIGHT - timedelta(minutes=30)
    for index in range(4):
        data = copy(late_evening + timedelta(seconds=index), 0x11111111)
        apply(database, repository, delivery(f"copy-{index}", data))
    now = NEXT_MIDNIGHT + timedelta(hours=49)
    finish(database, now)
    with database.session() as session:
        (day,) = read_bucket_status(session, Grain.DAILY, MIDNIGHT, NEXT_MIDNIGHT)
    assert day.finalized_at is not None
    assert (run(database, DUPLICATES, now), run(database, TELEMETRY, now)) == (0, 0)

    # This record is still admissible, and it joins the packet of that final day.
    replay = delivery("replay", copy(now - timedelta(hours=36), 0x33333333), delayed=True)
    assert apply(database, repository, replay)["possible_replay"] is True
    assert late_changes(database, NEXT_MIDNIGHT) == 0

    later = late_evening + timedelta(hours=61)
    finish(database, later)
    assert (run(database, DUPLICATES, later), run(database, TELEMETRY, later)) == (2, 4)
    assert late_changes(database, NEXT_MIDNIGHT) == 0


@pytest.mark.integration
def test_a_metric_stays_while_the_next_day_looks_back_for_its_first_report(
    database: Database,
) -> None:
    repository = seed(database)
    press(database, 920)
    first, second = NEXT_MIDNIGHT - timedelta(minutes=5), NEXT_MIDNIGHT + timedelta(minutes=3)
    apply(database, repository, delivery("first", copy(first, 1, voltage=4.0)))
    apply(database, repository, delivery("second", copy(second, 2, voltage=3.0)))
    # Only the first day is final here, although nothing can change either copy.
    now = NEXT_MIDNIGHT + timedelta(hours=62)
    finish(database, now)
    assert run(database, TELEMETRY, now) == 0
    now = NEXT_MIDNIGHT + timedelta(hours=73)
    finish(database, now)
    assert [run(database, TELEMETRY, now) for _ in range(3)] == [1, 1, 0]
    (sample,) = totals(database, RollupFamily.TELEMETRY, hour_at(first)).values()
    assert (sample["samples"], sample["value_sum"]) == (1, 4.0)
    assert totals(database, RollupFamily.TELEMETRY, Bucket(NEXT_MIDNIGHT, Grain.DAILY)) == {}


@pytest.mark.integration
def test_meshcore_duplicates_are_reduced_by_the_same_rule(database: Database) -> None:
    repository = mesh.seed(database)
    press(database, 920)
    for seconds in range(4):
        data = mesh.heard(NOW + timedelta(seconds=seconds))
        mesh.apply(database, repository, mesh.delivery(f"copy-{seconds}", data))
    data = mesh.logged(NOW + timedelta(seconds=4))
    mesh.apply(database, repository, mesh.delivery("log", data, mesh.REPEATER))
    finish(database, SETTLED)
    expected, links = summaries(database), count(database, LinkFact)
    assert run(database, DUPLICATES, SETTLED) == 2
    assert run(database, DUPLICATES, SETTLED) == 0
    assert (count(database, ReceptionFact), count(database, LinkFact)) == (3, links)
    assert summaries(database) == expected


@pytest.mark.integration
def test_detail_from_before_the_limit_is_never_reduced(database: Database) -> None:
    repository = seed(database)
    press(database, 919)
    for index in range(4):
        data = copy(NOW + timedelta(seconds=index), 0x11111111 + index)
        apply(database, repository, delivery(f"copy-{index}", data))
    # The limit now applies, but to new records only.
    press(database, 920)
    finish(database, SETTLED)
    assert (run(database, DUPLICATES, SETTLED), run(database, TELEMETRY, SETTLED)) == (0, 0)
    assert (count(database, ReceptionFact), count(database, TelemetryFact)) == (4, 4)
    assert coverage(database, "retention") == []


@pytest.mark.integration
@pytest.mark.parametrize("category", [DUPLICATES, TELEMETRY])
def test_reduction_waits_for_the_late_fence(database: Database, category: PruneCategory) -> None:
    seed(database)
    with pytest.raises(MaintenanceBlocked) as blocked:
        run(database, category, SETTLED)
    assert blocked.value.reason is BlockedReason.LATE_FENCE_INACTIVE


@pytest.mark.integration
def test_distinct_relay_receivers_are_not_coalesced(database: Database) -> None:
    repository = seed(database)
    press(database, 920)
    for index in range(4):
        data = copy(NOW + timedelta(seconds=index), 0x11111111 + index)
        apply(database, repository, delivery(f"relay-{index}", data))
    finish(database, SETTLED)
    assert run(database, DUPLICATES, SETTLED) == 0
    with database.session() as session:
        receivers = set(session.scalars(select(ReceptionFact.receiver)))
    assert len(receivers) == count(database, ReceptionFact) == 4
