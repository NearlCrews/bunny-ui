"""Storage pressure never changes how copies are grouped, counted, or recognized."""

import random
from dataclasses import replace
from datetime import datetime, timedelta
from itertools import permutations

import pytest
from bunnyui.domain.ingestion import TelemetryValue
from bunnyui.domain.observations import IdempotencyConflict
from bunnyui.domain.retention import StorageStage
from bunnyui.domain.rollups import Bucket, Grain, RollupFamily
from bunnyui.storage.database import Database

from backend.tests.data.test_cache_ordering import AWAY, HOME, MESHCORE, MESHTASTIC, Radio, history
from backend.tests.data.test_cache_ordering import store as admit
from backend.tests.evidence.support import assert_current
from backend.tests.maintenance_ingestion.support import HOUR, hour_at, press, receipt, summarize
from backend.tests.maintenance_ingestion.test_packet_identity import (
    assert_parity,
    classified,
    copy_at,
)
from backend.tests.meshcore import test_projection as mesh
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, observation, seed
from backend.tests.retention.support import totals

pytestmark = pytest.mark.integration
DAY = Bucket(NOW.replace(hour=0), Grain.DAILY)


def after(minutes: float) -> datetime:
    return NOW + timedelta(minutes=minutes)


def packets(database: Database, bucket: Bucket) -> int:
    (row,) = totals(database, RollupFamily.PACKETS, bucket, scope="all").values()
    return row["packets"]


def receptions(database: Database, bucket: Bucket) -> int:
    rows = totals(database, RollupFamily.RECEPTIONS, bucket).values()
    return sum(row["receptions"] for row in rows)


def test_a_late_anchor_reclassifies_a_duplicate_that_arrived_under_pressure(
    database: Database,
) -> None:
    repository = seed(database)
    assert press(database, 920) is StorageStage.DETAIL_LIMITED

    def measured(minutes: int, value: float) -> str:
        data = replace(
            observation(after(minutes)), telemetry=(TelemetryValue("voltage", value, "V"),)
        )
        result = apply(database, repository, delivery(f"minute-{minutes}", data, delayed=True))
        assert result["status"] == "projected"
        return str(result["receipt_id"])

    first, repeated = measured(0, 3.9), measured(8, 3.8)
    before = classified(database)
    assert before[first] == before[repeated]

    # The late copy anchors the ten-minute window, so the copy at eight minutes is now outside
    # it. The same content there is a possible replay, and no longer counts.
    late = measured(-3, 4.1)
    split = classified(database)
    assert split[late][:3] == split[first][:3] == (before[first][0], True, False)
    assert split[repeated][:3] == (before[first][0], False, True)
    summarize(database)
    buckets = (hour_at(NOW - HOUR), hour_at(NOW), DAY)
    assert [packets(database, bucket) for bucket in buckets] == [1, 1, 1]
    assert [receptions(database, bucket) for bucket in buckets] == [1, 1, 2]
    # The new first report supplies the packet's only sample.
    (sample,) = totals(database, RollupFamily.TELEMETRY, DAY).values()
    assert (sample["samples"], sample["value_sum"]) == (1, 4.1)
    assert_current(database)


def test_every_arrival_order_under_pressure_matches_a_complete_scan(database: Database) -> None:
    repository = seed(database)
    press(database, 920)
    copies = [
        copy_at("late", after(-3)),
        copy_at("first", after(0)),
        copy_at("repeated", after(8)),
        copy_at("reused", after(9), "b"),
    ]
    for packet_id, order in enumerate(permutations(copies), start=1):
        items = [
            replace(
                item,
                receipt_id=f"{packet_id}-{item.receipt_id}",
                observation=replace(item.observation, packet_id=packet_id),
            )
            for item in order
        ]
        assert_parity(database, repository, items)
    assert_current(database)


@pytest.mark.parametrize("seed_value", range(4))
def test_dense_random_arrivals_under_pressure_match_a_complete_scan(
    database: Database, seed_value: int
) -> None:
    chooser = random.Random(seed_value)
    press(database, 920)
    # Most copies repeat the same content, so nearly every arrival is a duplicate at first.
    items = [
        copy_at(
            f"copy-{index}",
            after(minute),
            chooser.choice("aaaabo"),
            chooser.choice(("live", "live", "live", "retained")),
        )
        for index, minute in enumerate(chooser.sample(range(-20, 21), 14))
    ]
    assert_parity(database, seed(database), items)
    assert_current(database)


@pytest.mark.parametrize("order", list(permutations((-60, 0, 90))))
def test_meshcore_groups_every_arrival_order_as_receive_order_does(
    database: Database, order: tuple[int, ...]
) -> None:
    repository = mesh.seed(database)
    press(database, 920)
    for seconds in order:
        item = mesh.delivery(f"second-{seconds}", mesh.heard(NOW + timedelta(seconds=seconds)))
        assert mesh.apply(database, repository, item)["status"] == "projected"
    groups: dict[str, set[int]] = {}
    for row in mesh.read(database).receptions:
        assert row.counts_as_traffic
        groups.setdefault(row.packet, set()).add(int((row.received_at - NOW).total_seconds()))
    # Two minutes after the first copy, the same content is another packet.
    assert sorted(map(sorted, groups.values())) == [[-60, 0], [90]]
    summarize(database)
    buckets = (hour_at(NOW - HOUR), hour_at(NOW), DAY)
    assert [packets(database, bucket) for bucket in buckets] == [1, 2, 2]
    assert [receptions(database, bucket) for bucket in buckets] == [1, 2, 3]
    assert_current(database)


@pytest.mark.parametrize(("used", "kept"), [(919, True), (920, False)])
def test_a_released_receipt_recognizes_its_retry_after_a_late_classification(
    database: Database, used: int, kept: bool
) -> None:
    repository = seed(database)
    press(database, used)
    items = [
        delivery(f"minute-{minutes}", observation(after(minutes)), delayed=True)
        for minutes in (0, 8, -3)
    ]
    for item in items:
        apply(database, repository, item)
    for item in items:
        stored = receipt(database, item.receipt_id)
        assert (stored.payload is not None, stored.payload_digest is None) == (kept, kept)
        assert repository.append(item).duplicate
        with pytest.raises(IdempotencyConflict):
            repository.append(replace(item, observation=replace(item.observation, hop_limit=1)))
    assert len(classified(database)) == 3


@pytest.mark.parametrize(
    "radio", [pytest.param(MESHTASTIC, id="meshtastic"), pytest.param(MESHCORE, id="meshcore")]
)
def test_an_unchanged_cached_record_keeps_the_only_copy_of_its_observation(
    database: Database, radio: Radio
) -> None:
    repository = radio.seed(database)
    press(database, 920)
    for minutes in (0, 10):
        admit(database, repository, radio, minutes, HOME)
    assert receipt(database, "minute-0").payload is None
    assert receipt(database, "minute-10").payload is not None
    # The late change makes the repeat a change too, and its receipt supplies that record.
    admit(database, repository, radio, 5, AWAY)
    assert history(database) == [(0, HOME.latitude), (5, AWAY.latitude), (10, HOME.latitude)]
