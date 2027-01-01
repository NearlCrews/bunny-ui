"""PostgreSQL summaries of each family, compared with the detail that they describe."""

from datetime import datetime, timedelta

import pytest
from bunnyui.domain.rollups import (
    RSSI_BINS,
    SNR_BINS,
    UNKNOWN_SETTINGS,
    UNRESOLVED_SENDER,
    BlockedReason,
    Bucket,
    BucketState,
    Completeness,
    Grain,
    MaintenanceBlocked,
    RollupFamily,
    RollupSelection,
)
from bunnyui.domain.workspace import MQTT_HOP
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import PacketFact, ReceptionFact
from bunnyui.storage.ingest_tables import IngestionReceiptRow
from bunnyui.storage.retention import advance_floors
from bunnyui.storage.rollup_tables import (
    SuppressedReceptionRow,
    SuppressedSignalRow,
    SuppressedTelemetryRow,
)
from bunnyui.storage.rollups import (
    BucketStatus,
    DirtyMarks,
    finalize_next,
    mark_dirty,
    mark_interval_dirty,
    read_backlog,
    read_bucket_status,
    read_rollups,
    recompute_next,
    seed_buckets,
)
from sqlalchemy import delete, update

from backend.tests.retention.support import (
    DAY,
    NETWORK,
    NEXT_DAY,
    NODE,
    OTHER_NETWORK,
    OTHER_SOURCE,
    RECEIVER,
    SOURCE,
    TODAY,
    at,
    compute,
    coverage,
    hour,
    link,
    loss,
    packet,
    reception,
    settle,
    store,
    telemetry,
    totals,
)

pytestmark = pytest.mark.integration
LATER = NEXT_DAY + timedelta(hours=12)
SETTLED = NEXT_DAY + timedelta(hours=48)
MINUTE = 60_000_000


def status(database: Database, start: datetime, grain: Grain = Grain.HOURLY) -> BucketStatus:
    with database.session() as session:
        (found,) = read_bucket_status(session, grain, start, start + grain.length)
    return found


def mark(database: Database, *times: datetime) -> DirtyMarks:
    with database.session() as session:
        return mark_dirty(session, times)


def test_distinct_counts_come_from_detail_and_not_from_hours(database: Database) -> None:
    other = "meshtastic:other-sender"
    store(
        database,
        packet("crossing"),
        reception("crossing-1", "crossing", at(10.99)),
        reception("crossing-2", "crossing", at(11.01), source_id=OTHER_SOURCE, connection="tcp"),
        packet("sealed", packet_type="encrypted"),
        reception("sealed-1", "sealed", at(11.5)),
        packet("elsewhere", network_id=OTHER_NETWORK, sender=other),
        reception("elsewhere-1", "elsewhere", at(11.5)),
        # None of these is counted traffic.
        packet("cache"),
        reception("cache-1", "cache", at(11.5), counts_as_traffic=False),
        packet("fixture", fixture=True),
        reception("fixture-1", "fixture", at(11.5), fixture=True),
    )
    compute(database, LATER)

    def packets(bucket: Bucket, scope: str) -> dict[tuple[str, ...], int]:
        rows = totals(database, RollupFamily.PACKETS, bucket, scope=scope)
        return {key: row["packets"] for key, row in rows.items()}

    assert packets(hour(10), "all") == {(): 1}
    assert packets(hour(11), "all") == {(): 3}
    # Four hourly counts describe three packets.
    assert packets(TODAY, "all") == {(): 3}
    assert packets(TODAY, "network") == {(NETWORK,): 2, (OTHER_NETWORK,): 1}
    assert packets(TODAY, "network_type") == {
        (NETWORK, "encrypted"): 1,
        (NETWORK, "text_message"): 1,
        (OTHER_NETWORK, "text_message"): 1,
    }
    assert packets(TODAY, "sender") == {(NODE,): 2, (other,): 1}
    nodes = totals(database, RollupFamily.ACTIVE_NODES, TODAY, scope="all")
    assert nodes == {(): {"nodes": 2}}
    receptions = totals(database, RollupFamily.RECEPTIONS, TODAY)
    assert {key: row["receptions"] for key, row in receptions.items()} == {
        (NETWORK, "meshtastic", SOURCE, "mqtt", NODE): 2,
        (NETWORK, "meshtastic", OTHER_SOURCE, "tcp", NODE): 1,
        (OTHER_NETWORK, "meshtastic", SOURCE, "mqtt", other): 1,
    }


def test_unresolved_senders_share_one_row_and_never_count_as_nodes(database: Database) -> None:
    rows: list[object] = []
    for index in range(3):
        rows += [
            packet(f"p{index}", sender=f"unresolved:receipt-{index}"),
            reception(f"r{index}", f"p{index}", at(9)),
        ]
    # A shared copy is traffic, but it does not show that its sender was active.
    rows += [
        packet("shared"),
        reception("shared-1", "shared", at(9), updates_sender_last_heard=False),
    ]
    store(database, *rows)
    compute(database, LATER)
    senders = totals(database, RollupFamily.PACKETS, hour(9), scope="sender")
    assert senders == {(UNRESOLVED_SENDER,): {"packets": 3}, (NODE,): {"packets": 1}}
    assert totals(database, RollupFamily.ACTIVE_NODES, hour(9), scope="all") == {}


def test_signal_bins_and_missing_values_match_the_contract(database: Database) -> None:
    snr = [-40.0, -32.0, -0.25, 0.25, 7.5, 7.5, 32.0, None, None]
    rssi = [-161.0, -160.0, -90.0, -90.25, 0.0, None, None, None, None]
    pairs = list(zip(snr, rssi, strict=True))
    store(
        database,
        *(link(f"l{index}", at(8), snr_db=s, rssi_dbm=r) for index, (s, r) in enumerate(pairs)),
        link("neighbor", at(8.5), evidence="reported_neighbor", snr_db=3.0),
        link("fixture", at(8), fixture=True, snr_db=1.0),
        # Nobody heard a hop over MQTT, so it is no row here.
        link("over-mqtt", at(8), evidence=MQTT_HOP),
    )
    compute(database, LATER)
    for bucket in (hour(8), TODAY):
        rows = totals(database, RollupFamily.SIGNAL, bucket)
        key = (NETWORK, SOURCE, RECEIVER, NODE)
        assert set(rows) == {
            (*key, "gateway_reported_reception", "unknown"),
            (*key, "reported_neighbor", "unknown"),
        }
        gateway = rows[(*key, "gateway_reported_reception", "unknown")]
        # Nine reports exist. The unknown values appear in no known count and in no bin.
        assert (gateway["samples"], gateway["snr_count"], gateway["rssi_count"]) == (9, 7, 5)
        for name, values, bins in (("snr", snr, SNR_BINS), ("rssi", rssi, RSSI_BINS)):
            known = [value for value in values if value is not None]
            expected = [0] * bins.size
            for value in known:
                expected[bins.index(value)] += 1
            assert gateway[f"{name}_bins"] == expected
            assert gateway[f"{name}_sum"] == sum(known)
            assert (gateway[f"{name}_min"], gateway[f"{name}_max"]) == (min(known), max(known))
        neighbor = rows[(*key, "reported_neighbor", "unknown")]
        # An unknown sum is not zero.
        assert neighbor["rssi_count"] == 0 and neighbor["rssi_sum"] is None
        assert sum(neighbor["rssi_bins"]) == 0


def test_telemetry_samples_each_packet_once_in_its_first_bucket(database: Database) -> None:
    store(
        database,
        packet("crossing"),
        telemetry("first", "crossing", at(10.99), 4.0),
        telemetry("copy", "crossing", at(11.01), 4.0),
        telemetry("level", "crossing", at(10.99), 80.0, metric="battery_level", unit="%"),
        telemetry("alone", None, at(11.5), 3.5),
        telemetry("alone-too", None, at(11.5), 3.25),
        telemetry("local", None, at(11.5), 9.0, counts_as_traffic=False),
        telemetry("mixed-1", None, at(12.5), 1.0, metric="current", unit="mA"),
        telemetry("mixed-2", None, at(12.5), 1.0, metric="current", unit="A"),
    )
    compute(database, LATER)
    voltage = (NETWORK, NODE, "voltage")
    first = totals(database, RollupFamily.TELEMETRY, hour(10))
    assert first[voltage]["samples"] == 1 and first[voltage]["value_sum"] == 4.0
    assert first[(NETWORK, NODE, "battery_level")]["unit"] == "%"
    second = totals(database, RollupFamily.TELEMETRY, hour(11))[voltage]
    assert (second["samples"], second["value_sum"]) == (2, 6.75)
    assert (second["value_min"], second["value_max"]) == (3.25, 3.5)
    daily = totals(database, RollupFamily.TELEMETRY, TODAY)
    assert (daily[voltage]["samples"], daily[voltage]["value_sum"]) == (3, 10.75)
    # Values with different units have no common one.
    assert daily[(NETWORK, NODE, "current")]["unit"] is None


def test_coverage_measures_each_instant_once_and_keeps_loss_visible(database: Database) -> None:
    store(
        database,
        coverage("connected", at(10), at(11.5), "connected"),
        loss("loss-1", at(10) + timedelta(minutes=10), at(10.5), 3),
        loss("loss-2", at(10) + timedelta(minutes=20), at(10) + timedelta(minutes=40), 2),
        coverage("doubt", at(10.5), at(10.75), "unknown", "uncertainty"),
        coverage("limited", at(11.5), at(11.75), "limited"),
        # It began in the previous hour, which counts what it dropped.
        loss("loss-3", at(11) - timedelta(minutes=1), at(11) + timedelta(minutes=1), 7),
    )
    compute(database, LATER)
    ten = totals(database, RollupFamily.COVERAGE, hour(10))[(SOURCE,)]
    # The two losses overlap for 10 minutes, and the doubtful time has 5 minutes of its own.
    assert ten == {
        "connected_us": 24 * MINUTE,
        "limited_us": 0,
        "gap_us": 31 * MINUTE,
        "unknown_us": 5 * MINUTE,
        "unrecorded_us": 0,
        "loss_us": 31 * MINUTE,
        "dropped_count": 12,
    }
    eleven = totals(database, RollupFamily.COVERAGE, hour(11))[(SOURCE,)]
    assert eleven["unrecorded_us"] == 15 * MINUTE and eleven["dropped_count"] == 0
    assert eleven["limited_us"] == 15 * MINUTE and eleven["connected_us"] == 29 * MINUTE
    daily = totals(database, RollupFamily.COVERAGE, TODAY)[(SOURCE,)]
    assert daily["dropped_count"] == 12
    assert daily["connected_us"] == ten["connected_us"] + eleven["connected_us"]
    # The day knows this source, so an hour without any record is unrecorded, not absent.
    nine = totals(database, RollupFamily.COVERAGE, hour(9))[(SOURCE,)]
    assert nine["unrecorded_us"] == sum(nine.values()) == 60 * MINUTE
    durations = ("connected_us", "limited_us", "gap_us", "unknown_us", "unrecorded_us")
    assert sum(daily[name] for name in durations) == 24 * 60 * MINUTE
    assert status(database, at(10)).completeness is Completeness.LOSS_RECORDED
    assert status(database, at(12)).completeness is Completeness.COMPLETE


def test_an_open_bucket_measures_only_the_time_that_has_passed(database: Database) -> None:
    store(database, coverage("connected", at(10), at(10.25), "connected"))
    compute(database, at(10.5))
    row = totals(database, RollupFamily.COVERAGE, hour(10))[(SOURCE,)]
    assert (row["connected_us"], row["unrecorded_us"]) == (15 * MINUTE, 15 * MINUTE)


def test_a_late_type_change_replaces_both_grains(database: Database) -> None:
    store(database, packet("late", packet_type="encrypted"), reception("late-1", "late", at(10.99)))
    compute(database, LATER)
    with database.session() as session:
        session.execute(update(PacketFact).values(packet_type="position"))
        session.add(reception("late-0", "late", at(9.99)))
        # The same call names a bucket twice, and marks it once.
        assert mark_dirty(session, (at(10.99), at(9.99), at(9.98))) == DirtyMarks(3)
    assert not status(database, at(10)).current
    # A bucket that was just computed waits, so that a busy hour is not computed constantly.
    assert compute(database, LATER) == []
    assert set(compute(database, LATER + timedelta(minutes=5))) == {hour(9), hour(10), TODAY}
    for bucket in (hour(9), hour(10), TODAY):
        types = totals(database, RollupFamily.PACKETS, bucket, scope="network_type")
        assert types == {(NETWORK, "position"): {"packets": 1}}


def test_a_change_during_computation_leaves_the_bucket_outdated(database: Database) -> None:
    store(database, packet("p"), reception("r", "p", at(10)))
    compute(database, LATER)
    mark(database, at(10))
    now = LATER + timedelta(minutes=5)
    with database.session() as session:
        assert recompute_next(session, now) == TODAY
        mark_dirty(session, (at(10),))
    assert not status(database, DAY, Grain.DAILY).current
    with database.session() as session:
        assert read_backlog(session, now).outdated == 2


def test_empty_hours_complete_and_become_final(database: Database) -> None:
    store(database, packet("p"), reception("r", "p", at(10)))
    mark(database, at(10))
    with database.session() as session:
        # The mark created two buckets. The stored day still receives all of the others.
        session.add(coverage("only", at(3), at(4), "connected"))
        assert seed_buckets(session, at(20)) == 23
        assert seed_buckets(session, at(20)) == 0
    assert len(settle(database, SETTLED)) >= 25
    with database.session() as session:
        hours = read_bucket_status(session, Grain.HOURLY, DAY, NEXT_DAY)
    assert {(item.state, item.current) for item in hours} == {(BucketState.FINAL, True)}
    assert status(database, DAY, Grain.DAILY).state is BucketState.FINAL
    assert totals(database, RollupFamily.PACKETS, hour(5), scope="all") == {}
    # A day that was never recorded is not reported as an empty one.
    assert status(database, DAY - timedelta(days=9), Grain.DAILY).state is None


def test_finalization_includes_a_change_that_nobody_marked(database: Database) -> None:
    store(database, packet("p"), reception("r", "p", at(10)))
    compute(database, LATER)
    store(database, reception("unmarked", "p", at(10.5)))
    settle(database, SETTLED)
    (row,) = totals(database, RollupFamily.RECEPTIONS, hour(10)).values()
    assert row["receptions"] == 2


def test_final_totals_never_change_and_late_changes_stay_visible(database: Database) -> None:
    store(database, packet("p"), reception("r", "p", at(10)))
    compute(database, LATER)
    settle(database, SETTLED)
    before = totals(database, RollupFamily.RECEPTIONS, TODAY)
    store(database, reception("late", "p", at(10.5)))
    assert mark(database, at(10.5)) == DirtyMarks(marked=0, late=2)
    # Later days are still open, but no bucket of this day is computed again.
    assert all(bucket.start >= NEXT_DAY for bucket in compute(database, SETTLED))
    assert totals(database, RollupFamily.RECEPTIONS, TODAY) == before
    assert status(database, DAY, Grain.DAILY).late_changes == 1


def test_backlog_holds_settlement_and_floors_never_move_back(database: Database) -> None:
    with database.session() as session, pytest.raises(MaintenanceBlocked) as blocked:
        finalize_next(session, SETTLED)
    assert blocked.value.reason is BlockedReason.NOT_SETTLED
    pending = IngestionReceiptRow(
        id="pending",
        source_id=SOURCE,
        receipt_id="pending",
        generation=7,
        origin_generation=7,
        network_id=NETWORK,
        received_at=at(6),
        ingest_class="live",
        payload={},
        projected_at=None,
        drop_reason=None,
    )
    store(database, packet("p"), reception("r", "p", at(10)), pending)
    mark(database, at(10))
    assert hour(10) not in settle(database, SETTLED)
    with database.session() as session:
        held = advance_floors(session, SETTLED)
        # The backlog holds the floor, and a clock that moves back cannot lower it.
        assert held.late == at(6)
        assert advance_floors(session, DAY) == held
        session.execute(update(IngestionReceiptRow).values(projected_at=SETTLED))
        assert advance_floors(session, SETTLED).settled == NEXT_DAY
    assert {hour(10), TODAY} <= set(settle(database, SETTLED))


def test_missing_evidence_blocks_a_bucket_and_keeps_its_totals(database: Database) -> None:
    store(database, packet("p"), reception("r", "p", at(10)))
    compute(database, LATER)
    before = totals(database, RollupFamily.PACKETS, hour(10), scope="all")
    with database.session() as session:
        session.execute(delete(PacketFact))
        mark_dirty(session, (at(10),))
    later = LATER + timedelta(minutes=5)
    with pytest.raises(MaintenanceBlocked) as blocked, database.session() as session:
        recompute_next(session, later)
    assert blocked.value.reason is BlockedReason.EVIDENCE_INCOMPLETE
    assert (
        totals(database, RollupFamily.PACKETS, hour(10), scope="all")
        == before
        == {(): {"packets": 1}}
    )


def test_suppressed_counters_survive_every_recomputation_once(database: Database) -> None:
    store(
        database,
        packet("p"),
        reception("r", "p", at(10)),
        link("l", at(10), snr_db=7.5, rssi_dbm=-90.0),
        telemetry("t", "p", at(10), 4.0),
    )
    with database.session() as session:
        # Earlier versions kept these counters for detail that they left out. They still count.
        key = {"bucket_start": at(10), "network_id": NETWORK}
        session.add(
            SuppressedReceptionRow(
                **key,
                protocol="meshtastic",
                source_id=SOURCE,
                connection="mqtt",
                sender=NODE,
                receptions=2,
            )
        )
        snr_bins = [0] * SNR_BINS.size
        snr_bins[SNR_BINS.index(-3.0)] = 1
        session.add(
            SuppressedSignalRow(
                **key,
                source_id=SOURCE,
                receiver=RECEIVER,
                heard=NODE,
                evidence="gateway_reported_reception",
                settings_revision=UNKNOWN_SETTINGS,
                samples=2,
                snr_count=1,
                snr_sum=-3.0,
                snr_min=-3.0,
                snr_max=-3.0,
                snr_bins=snr_bins,
                rssi_count=0,
                rssi_bins=[0] * RSSI_BINS.size,
            )
        )
        session.add(
            SuppressedTelemetryRow(
                **key,
                node_id=NODE,
                metric="voltage",
                unit="V",
                samples=1,
                value_sum=3.0,
                value_min=3.0,
                value_max=3.0,
            )
        )
        mark_dirty(session, (at(10),))
    compute(database, LATER)
    for minutes in (5, 10):
        mark(database, at(10))
        compute(database, LATER + timedelta(minutes=minutes))
    for bucket in (hour(10), TODAY):
        (received,) = totals(database, RollupFamily.RECEPTIONS, bucket).values()
        assert received["receptions"] == 3
        (signal,) = totals(database, RollupFamily.SIGNAL, bucket).values()
        assert (signal["samples"], signal["snr_count"], signal["snr_sum"]) == (3, 2, 4.5)
        assert (signal["snr_min"], signal["snr_max"], signal["rssi_count"]) == (-3.0, 7.5, 1)
        assert signal["snr_bins"][SNR_BINS.index(-3.0)] == 1 and sum(signal["snr_bins"]) == 2
        (metric,) = totals(database, RollupFamily.TELEMETRY, bucket).values()
        assert (metric["samples"], metric["value_sum"], metric["unit"]) == (2, 7.0, "V")
        assert totals(database, RollupFamily.PACKETS, bucket, scope="all") == {(): {"packets": 1}}
    assert status(database, at(10)).completeness is Completeness.DETAIL_LIMITED
    assert status(database, at(11)).completeness is Completeness.COMPLETE


def test_an_interval_marks_each_hour_that_it_overlaps(database: Database) -> None:
    with database.session() as session:
        # Its end is exclusive, so the hour that starts there is untouched.
        assert mark_interval_dirty(session, at(9.5), at(12)) == DirtyMarks(4)
        assert mark_interval_dirty(session, at(9.5), at(9.5)) == DirtyMarks(2)
    assert status(database, at(12)).state is None


def test_pages_visit_every_row_once_in_key_order(database: Database) -> None:
    rows: list[object] = []
    for index in range(7):
        sender = f"meshtastic:sender-{index}"
        rows += [packet(f"p{index}", sender=sender), reception(f"r{index}", f"p{index}", at(index))]
    store(database, *rows)
    compute(database, LATER)
    selection = RollupSelection(RollupFamily.PACKETS, Grain.HOURLY, DAY, NEXT_DAY, "sender")
    seen: list[tuple[datetime, str]] = []
    after: tuple[str, ...] | None = None
    with database.session() as session:
        while True:
            page = read_rollups(session, selection, limit=3, after=after)
            seen += [(row.bucket_start, row.dimensions["sender"]) for row in page.records]
            after = page.after
            if after is None:
                break
    assert seen == [(at(index), f"meshtastic:sender-{index}") for index in range(7)]
    one = totals(
        database,
        RollupFamily.PACKETS,
        TODAY,
        scope="sender",
        filters=(("sender", "meshtastic:sender-3"),),
    )
    assert one == {("meshtastic:sender-3",): {"packets": 1}}


def test_removing_the_last_reception_empties_the_bucket(database: Database) -> None:
    store(database, packet("p"), reception("r", "p", at(10)))
    compute(database, LATER)
    with database.session() as session:
        session.execute(delete(ReceptionFact))
        mark_dirty(session, (at(10),))
    compute(database, LATER + timedelta(minutes=5))
    assert totals(database, RollupFamily.RECEPTIONS, hour(10)) == {}
    assert totals(database, RollupFamily.PACKETS, TODAY, scope="all") == {}
