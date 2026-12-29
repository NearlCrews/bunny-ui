"""Bounded position reads and cached records over months of PostgreSQL history."""

import json
import random
import tracemalloc
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from itertools import batched
from time import monotonic
from typing import Any, cast

import pytest
from bunnyui.domain.ingestion import (
    IngestionDelivery,
    MeshObservation,
    NodeClaim,
    PositionSample,
    TelemetryValue,
)
from bunnyui.domain.observation_codec import encode_observation
from bunnyui.domain.observations import IdempotencyConflict
from bunnyui.domain.positions import (
    WIRE_UNITS,
    OverrideRemoval,
    PositionSelection,
    select_position,
    valid_position,
)
from bunnyui.domain.retention import ROLLUP_FINAL_DELAY
from bunnyui.domain.rollups import (
    BlockedReason,
    BucketState,
    Completeness,
    Grain,
    MaintenanceBlocked,
    PacketScope,
    RollupFamily,
    day_buckets,
)
from bunnyui.domain.sources import mesh_node_id
from bunnyui.domain.workspace import (
    POSITION_LIMIT,
    Position,
    PositionRecord,
    ReplayBatch,
    TimeRange,
    WorkspaceNode,
    WorkspaceQuery,
)
from bunnyui.domain.workspace_query import position
from bunnyui.storage import workspace as workspace_storage
from bunnyui.storage.accounts import Account
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import PacketFact, ReceptionFact
from bunnyui.storage.ingest_tables import (
    IngestionReceiptRow,
    LogicalPacketRow,
    ObservationHistoryRow,
    PacketKeyRow,
    PositionCandidateRow,
    ingestion_identity,
)
from bunnyui.storage.ingestion import PostgresIngestionRepository, ensure_ingestion_partitions
from bunnyui.storage.migrations import migrate
from bunnyui.storage.models import Base, CommittedWork, NodeProjection, SourceProjection
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.position_projection import is_selectable, position_record
from bunnyui.storage.projector import Projector
from bunnyui.storage.replay import ReplayPosition, encode_replay
from bunnyui.storage.retention import (
    FINISHED_GRACE,
    PruneCategory,
    activate_guarantees,
    advance_floors,
    next_expired_day,
    prune,
)
from bunnyui.storage.rollup_tables import (
    RollupBucketRow,
    RollupPacketRow,
    RollupReceptionRow,
    RollupSignalRow,
)
from bunnyui.storage.rollups import finalize_next, read_bucket_status, recompute_next
from bunnyui.storage.source_tables import NodeIdentityRow, PositionRemovalRow, SourceHealthRow
from bunnyui.storage.sources import health_view, release_request
from process_accounts import Accounts
from sqlalchemy import event, func, select, text

from backend.tests.data.retention_growth import (
    PACKET_KEY_LIFE,
    delivery_id,
    recent_payload_bytes,
    run_steps,
    seed_every_day,
    store_connected_coverage,
    store_finished_admission,
    stored_size,
    summary_rows,
)
from backend.tests.meshcore import test_advert_authentication as mesh
from backend.tests.meshcore.test_compatibility import schema_at
from backend.tests.meshcore.test_shared_adverts import shared
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, observation, read, seed

pytestmark = pytest.mark.integration
NETWORK, SOURCE = "fictional-network", "fictional-source"
SENDER = 0x12345678
MEBIBYTE = 1024 * 1024


def coarse(sample: PositionSample, bits: int) -> PositionSample:
    """Report the center of the reduced-precision cell that contains a fine position."""
    step = 1 << (32 - bits)

    def center(degrees: float) -> float:
        return (round(degrees * WIRE_UNITS) // step * step + step // 2) / WIRE_UNITS

    return PositionSample(center(sample.latitude), center(sample.longitude), bits)


HOME = PositionSample(42.1234567, -83.7654321, 32)
AWAY = PositionSample(45.7654321, -80.1234567, 32)


def count(database: Database, model: type[Base]) -> int:
    with database.session() as session:
        return session.scalar(select(func.count()).select_from(model)) or 0


# Growth


NODES, SLOTS, FIRST_FINE = 300, 180, 100
# Limits for this workload only. They include receipts and computed summaries, which the
# earlier limit of 384 MiB did not.
STORAGE_BUDGET = 512 * MEBIBYTE
# The complete workload measured 138.4 MiB of summaries, including fixed signal bins
# and indexes. This ceiling allows bounded growth without reducing retained dimensions.
SUMMARY_BUDGET = 160 * MEBIBYTE
OBSERVATION_BUDGET = 10 * 1024
# Stops a stalled run. It is not a performance budget.
SUMMARY_SECONDS = 300.0


def slot_time(node: int, slot: int) -> datetime:
    return NOW - timedelta(hours=12 * slot + 1, seconds=node)


def store_ninety_days(database: Database) -> None:
    """Store two reports a day from each node, in the shape that revision 08 used."""
    seed(database)
    days = {slot_time(node, slot).date() for node in (1, NODES) for slot in range(SLOTS)}
    reports = [(node, slot) for node in range(1, NODES + 1) for slot in range(SLOTS)]
    # Admission and projection derive these IDs, and finished work is stored under the first.
    receipts = [
        ingestion_identity("receipt", SOURCE, delivery_id(node, slot + 1)) for node, slot in reports
    ]
    packets = [ingestion_identity("packet", receipt) for receipt in receipts]
    with database.session() as session:
        session.execute(text("SET LOCAL statement_timeout = 0"))
        for page in batched(sorted(days), 8, strict=False):
            ensure_ingestion_partitions(session, page)
        session.add(
            SourceProjection(
                id=SOURCE,
                name=SOURCE,
                protocol="meshtastic",
                state="unknown",
                capabilities=["observe"],
            )
        )
        session.flush()
        session.execute(
            text("""INSERT INTO node_projection
            (id,name,protocol,network_id,source_id,watched)
            VALUES (:id,:name,'meshtastic',:network,:source,false)"""),
            [
                {
                    "id": mesh_node_id(NETWORK, node),
                    "name": f"!{node:08x}",
                    "network": NETWORK,
                    "source": SOURCE,
                }
                for node in range(1, NODES + 1)
            ],
        )
        session.execute(
            text("""INSERT INTO observation_history
                (received_at, receipt_id, network_id, source_id, native_sender, packet_id,
                 logical_id, counts_as_traffic, possible_replay, notes, payload)
                SELECT CAST(:now AS timestamptz) - slot * interval '12 hours'
                        - interval '1 hour' - node * interval '1 second',
                    receipt, :network, :source, node, slot + 1,
                    packet, true, false, CAST('[]' AS jsonb),
                    CAST(:payload AS jsonb) || jsonb_build_object(
                        'native_sender', node, 'packet_id', slot + 1,
                        'received_at', CAST(:now AS timestamptz) - slot * interval '12 hours'
                            - interval '1 hour' - node * interval '1 second', 'position',
                        CASE WHEN slot >= CAST(:first_fine AS integer)
                            THEN CAST(:fine AS jsonb) ELSE CAST(:coarse AS jsonb) END)
                FROM unnest(CAST(:nodes AS integer[]), CAST(:slots AS integer[]),
                    CAST(:receipts AS text[]), CAST(:packets AS text[]))
                    AS report (node, slot, receipt, packet)"""),
            {
                "now": NOW,
                "network": NETWORK,
                "source": SOURCE,
                "payload": json.dumps(encode_observation(observation())),
                "first_fine": FIRST_FINE,
                "fine": json.dumps(asdict(HOME)),
                "coarse": json.dumps(asdict(coarse(HOME, 13))),
                "nodes": [node for node, _ in reports],
                "slots": [slot for _, slot in reports],
                "receipts": receipts,
                "packets": packets,
            },
        )
        session.add_all(
            LogicalPacketRow(
                id=packet,
                network_id=NETWORK,
                payload={
                    "packet": {
                        "id": packet,
                        "protocol": "meshtastic",
                        "network_id": NETWORK,
                        "sender": mesh_node_id(NETWORK, node),
                        "destination": None,
                        "packet_id": slot + 1,
                        "packet_type": "position",
                        "provenance": "Fictional growth",
                    },
                    "reports": {},
                    "source_ids": [SOURCE],
                },
            )
            for (node, slot), packet in zip(reports, packets, strict=True)
        )
        session.flush()
        session.execute(text("ANALYZE observation_history"))


def assert_receipts_match_history(database: Database) -> None:
    """Prove that the stored receipts are the ones that admission and pruning produce."""
    times = [slot_time(node, slot) for node in range(1, NODES + 1) for slot in range(SLOTS)]
    with database.session() as session:
        stored = session.execute(
            select(
                IngestionReceiptRow.id,
                IngestionReceiptRow.source_id,
                IngestionReceiptRow.receipt_id,
                IngestionReceiptRow.payload.is_(None),
                IngestionReceiptRow.received_at,
            ).join(
                ObservationHistoryRow,
                (ObservationHistoryRow.receipt_id == IngestionReceiptRow.id)
                & (ObservationHistoryRow.received_at == IngestionReceiptRow.received_at),
            )
        ).all()
        # Nothing is left for ordinary pruning, so the stored state is the retained one.
        activate_guarantees(session, late_fence=True, digest_retry=True)
        for category in (
            PruneCategory.RECEIPT_PAYLOADS,
            PruneCategory.FINISHED_WORK,
            PruneCategory.PACKET_KEYS,
        ):
            assert prune(session, category, NOW, release_request).removed == 0
        assert next_expired_day(session, NOW) is None
    assert len(stored) == count(database, IngestionReceiptRow) == NODES * SLOTS
    assert all(
        compact == (at < NOW - FINISHED_GRACE)
        and id == ingestion_identity("receipt", source, delivered)
        for id, source, delivered, compact, at in stored
    )
    recent = sum(at >= NOW - FINISHED_GRACE for at in times)
    assert count(database, CommittedWork) == recent > 0
    settled = NOW - ROLLUP_FINAL_DELAY
    unexpired = sum(at + PACKET_KEY_LIFE >= settled for at in times)
    assert count(database, PacketKeyRow) == unexpired > 0

    repository = PostgresIngestionRepository(database)
    for slot, sample in ((0, coarse(HOME, 13)), (SLOTS - 1, HOME)):
        data = replace(
            observation(slot_time(1, slot)), native_sender=1, packet_id=slot + 1, position=sample
        )
        name = delivery_id(1, slot + 1)
        assert repository.append(delivery(name, data)).duplicate
        with pytest.raises(IdempotencyConflict):
            repository.append(delivery(name, replace(data, rssi_dbm=-91.0)))


def summarize_ninety_days(database: Database) -> float:
    """Compute every summary once through maintenance, and return the elapsed seconds."""
    first = slot_time(NODES, SLOTS - 1).date()
    days = (NOW.date() - first).days + 1
    buckets = [
        bucket for offset in range(days) for bucket in day_buckets(first + timedelta(days=offset))
    ]
    settled = NOW - ROLLUP_FINAL_DELAY
    final = sum(bucket.end <= settled for bucket in buckets)
    started = sum(bucket.start <= NOW for bucket in buckets)

    store_connected_coverage(database, SOURCE, NOW)
    begun = monotonic()
    assert seed_every_day(database, NOW, days=days) == len(buckets)
    with (
        pytest.raises(MaintenanceBlocked, match=BlockedReason.NOT_SETTLED.value),
        database.session() as session,
    ):
        finalize_next(session, NOW)
    # A receipt or work item that was still pending would hold the settled floor back.
    with database.session() as session:
        assert advance_floors(session, NOW).settled == settled
    # Finalizing computes a bucket, so only the newer ones need a separate computation.
    finalized = run_steps(database, finalize_next, NOW, limit=final, seconds=SUMMARY_SECONDS)
    assert finalized == final > 0
    newer = started - final
    recomputed = run_steps(database, recompute_next, NOW, limit=newer, seconds=SUMMARY_SECONDS)
    assert recomputed == newer > 0
    elapsed = monotonic() - begun

    since, until = buckets[0].start, buckets[0].start + timedelta(days=days)
    # Each report belongs to one hour and one day, whichever bucket is final.
    everything = {grain.value: NODES * SLOTS for grain in Grain}
    with database.session() as session:
        for grain in Grain:
            for status in read_bucket_status(session, grain, since, until, now=NOW):
                closed = status.start + grain.length <= settled
                assert status.state is (BucketState.FINAL if closed else BucketState.OPEN)
                assert status.current is (status.start <= NOW)
                if status.current:
                    assert status.completeness is Completeness.COMPLETE
        for statement in (
            select(RollupReceptionRow.grain, func.sum(RollupReceptionRow.receptions)).group_by(
                RollupReceptionRow.grain
            ),
            select(RollupSignalRow.grain, func.sum(RollupSignalRow.samples)).group_by(
                RollupSignalRow.grain
            ),
            select(RollupPacketRow.grain, func.sum(RollupPacketRow.packets))
            .where(RollupPacketRow.scope == PacketScope.ALL.value)
            .group_by(RollupPacketRow.grain),
        ):
            assert {name: total for name, total in session.execute(statement)} == everything
    rows = summary_rows(database)
    each_node = {Grain.HOURLY.value: NODES * SLOTS, Grain.DAILY.value: NODES * days}
    assert rows[RollupFamily.RECEPTIONS] == rows[RollupFamily.SIGNAL] == each_node
    for family in (RollupFamily.PACKETS, RollupFamily.ACTIVE_NODES):
        assert set(rows[family]) == {grain.value for grain in Grain}
    # Every hour of the first day has a row, although its coverage began late that day.
    measured = sum(bucket.start < NOW for bucket in buckets)
    assert sum(rows[RollupFamily.COVERAGE].values()) == measured
    # Position reports carry no metric, and none is invented for them.
    assert rows[RollupFamily.TELEMETRY] == {}
    return elapsed


def growth_measurement(database: Database, summary_seconds: float) -> dict[str, Any]:
    """Describe what this workload stores, and extrapolate only its own summary growth."""
    observations, days = NODES * SLOTS, SLOTS // 2
    size, rows = stored_size(database), summary_rows(database)
    hourly, daily = (
        sum(family.get(grain.value, 0) for family in rows.values())
        for grain in (Grain.HOURLY, Grain.DAILY)
    )
    annual = size.summaries * 365 // days
    return {
        "kind": "owned synthetic 90-day PostgreSQL history",
        "nodes": NODES,
        "days": days,
        "utc_calendar_days": (NOW.date() - slot_time(NODES, SLOTS - 1).date()).days + 1,
        "observations": observations,
        "logical_packets": observations,
        "receipts": count(database, IngestionReceiptRow),
        "finished_work": count(database, CommittedWork),
        "packet_keys": count(database, PacketKeyRow),
        "summary_buckets": count(database, RollupBucketRow),
        "summary_rows": rows,
        "schema_total_bytes": size.total,
        "storage_budget_bytes": STORAGE_BUDGET,
        "bytes_per_observation": size.total / observations,
        "bytes_per_observation_budget": OBSERVATION_BUDGET,
        "summary_bytes": size.summaries,
        "summary_budget_bytes": SUMMARY_BUDGET,
        "summary_bytes_per_observation": size.summaries / observations,
        "detail_bytes_per_observation": (size.total - size.summaries) / observations,
        "receipt_bytes": size.tables["ingestion_receipt"],
        "finished_work_bytes": size.tables["committed_work"],
        "packet_key_bytes": size.tables["packet_key"],
        "table_bytes": size.tables,
        "recent_receipt_payload_bytes": recent_payload_bytes(database, NOW - FINISHED_GRACE),
        "annual_summary_bytes_estimate": annual,
        "annual_daily_summary_bytes_estimate": annual * daily // (hourly + daily),
        "summary_seconds": summary_seconds,
        "limitations": [
            "One local fixture workload. Python allocation peaks exclude PostgreSQL and process "
            "RSS, and sizes exclude the write-ahead log.",
            "History, receipts, finished work, and packet keys are inserted in their retained "
            "form. None of them passed admission, and no space from removed rows is included.",
            "Recent receipts retain their payloads for the ordinary 48-hour grace period. "
            "Older receipts are compact; payload bytes are also reported separately.",
            "The annual estimates assume the same nodes, one source, and reports in two hours of "
            "each day. More active hours, links, or metrics add more summary rows. The daily "
            "share is estimated from row counts.",
        ],
    }


def test_ninety_days_of_positions_stay_bounded_in_upgrade_and_default_query(
    database: Database,
    process_accounts: Accounts,
    monkeypatch: pytest.MonkeyPatch,
    record_property: Callable[[str, object], None],
) -> None:
    monkeypatch.setattr(workspace_storage, "utc_now", lambda: NOW)
    query = WorkspaceQuery(use_default_range=True)
    lookups: list[tuple[str, Any]] = []

    def record(*values: Any) -> None:
        if "LATERAL" in values[2] and "position_candidate" in values[2]:
            lookups.append((values[2], values[3]))

    with schema_at(database, "20261223_08") as candidate:
        store_ninety_days(candidate)
        assert count(candidate, ObservationHistoryRow) == NODES * SLOTS == 54_000

        tracemalloc.start()
        try:
            migrate(candidate)
            _, upgrade_peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert candidate.schema_ready()
        assert upgrade_peak < 64 * MEBIBYTE
        assert count(candidate, PositionCandidateRow) == NODES * SLOTS
        assert count(candidate, PacketFact) == count(candidate, ReceptionFact) == NODES * SLOTS
        store_finished_admission(candidate, NOW)
        summary_seconds = summarize_ninety_days(candidate)
        assert_receipts_match_history(candidate)
        measurement = growth_measurement(candidate, summary_seconds)

        # The query and its plans are measured with every retained table in place.
        views = PostgresObservationRepository(candidate)
        views.read_workspace(query)
        app_engine = process_accounts.database(candidate.engine, Account.APP).engine
        event.listen(app_engine, "before_cursor_execute", record)
        try:
            started = monotonic()
            result = views.read_workspace(query)
            elapsed = monotonic() - started
        finally:
            event.remove(app_engine, "before_cursor_execute", record)
        tracemalloc.start()
        try:
            views.read_workspace(query)
            _, read_peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        # Recorded before any budget is enforced, so that a failure still shows its values.
        record_property(
            "retention_measurement",
            json.dumps(
                {
                    **measurement,
                    "query_seconds": elapsed,
                    "query_budget_seconds": 5,
                    "read_peak_python_bytes": read_peak,
                    "read_peak_budget_bytes": 48 * MEBIBYTE,
                    "upgrade_peak_python_bytes": upgrade_peak,
                    "upgrade_peak_budget_bytes": 64 * MEBIBYTE,
                }
            ),
        )
        assert elapsed < 5
        # Loading every stored report took hundreds of mebibytes at this size.
        assert read_peak < 48 * MEBIBYTE
        assert measurement["schema_total_bytes"] < STORAGE_BUDGET
        assert measurement["summary_bytes"] < SUMMARY_BUDGET
        assert measurement["bytes_per_observation"] < OBSERVATION_BUDGET

        with candidate.session() as session:
            for statement, parameters in lookups:
                plan = session.connection().exec_driver_sql("EXPLAIN " + statement, parameters)
                assert any("ix_position_candidate_as_of" in str(step) for step in plan.scalars())
    # Checkpoints and recent reports are each read once for each series.
    assert len(lookups) == 4
    assert result.statistics.nodes == result.statistics.positioned_nodes
    assert result.statistics.nodes == len(result.nodes) == NODES
    for row in result.nodes:
        native = int(row.name[1:], 16)
        # Fifty days of coarse reports still retain the last fine one.
        assert row.position is not None and row.latest_position_report is not None
        assert row.position_selection_reason == "retained_finer"
        assert row.position.received_at == slot_time(native, FIRST_FINE)
        assert (row.position.latitude, row.position.longitude) == (HOME.latitude, HOME.longitude)
        assert row.latest_position_report.received_at == slot_time(native, 0)
        # The older report that supplies the position is not part of the range's history.
        history = [entry.received_at for entry in row.position_history]
        assert history == [slot_time(native, 0), slot_time(native, 1)]


# Selection parity


type History = dict[str, list[PositionRecord]]


def full_history(database: Database) -> History:
    """Read every stored report, which is what the earlier query did."""
    history: History = defaultdict(list)
    with database.session() as session:
        for row in session.scalars(select(ObservationHistoryRow)):
            record = position_record(row)
            if record is not None:
                history[record.node].append(record)
    return history


def shown(record: PositionRecord | None, until: datetime) -> Position | None:
    return position(record, until) if record is not None else None


def assert_same_selection(
    row: WorkspaceNode, selection: PositionSelection, period: TimeRange
) -> None:
    until = period.until
    assert row.position == shown(selection.effective, until)
    other = selection.latest_automatic != selection.effective
    assert row.latest_position_report == (
        shown(selection.latest_automatic, until) if other else None
    )
    assert row.position_selection_reason == selection.reason
    assert (
        row.position_history
        == tuple(
            position(record, until)
            for record in selection.history
            if period.since <= (record.received_at or record.observed_at) and valid_position(record)
        )[:POSITION_LIMIT]
    )


def assert_parity(
    database: Database,
    period: TimeRange,
    history: History,
    removals: tuple[OverrideRemoval, ...] = (),
) -> None:
    result = PostgresObservationRepository(database).read_workspace(WorkspaceQuery(range=period))
    assert result.nodes
    for row in result.nodes:
        selection = select_position(
            history.get(row.id, []),
            until=period.until,
            removals=[removal for removal in removals if removal.node == row.id],
        )
        assert_same_selection(row, selection, period)


def random_report(chooser: random.Random, native: int) -> MeshObservation:
    at = NOW - timedelta(minutes=30 * chooser.randrange(6 * 48))
    ingest_class = chooser.choices(
        ("live", "map_report", "retained", "device_cache"), (8, 2, 2, 2)
    )[0]
    sample = chooser.choice(
        (
            HOME,
            HOME,
            coarse(HOME, 13),
            coarse(HOME, 13),
            coarse(HOME, 10),
            AWAY,
            coarse(AWAY, 13),
            replace(HOME, precision_bits=None),
            PositionSample(0, 0, 32),
        )
    )
    origin = {"map_report": "map_report", "device_cache": "device_cache"}.get(ingest_class)
    fix_time = chooser.choice((None, at - timedelta(hours=5), at + timedelta(days=9)))
    return replace(
        observation(at),
        native_sender=native,
        # Few packet IDs and digests produce copies, replays, and reuse.
        packet_id=chooser.randrange(1, 6),
        fingerprint=chooser.choice("ab") * 64,
        ingest_class=ingest_class,
        is_map_report=ingest_class == "map_report",
        position=replace(sample, origin=origin or "position_packet", fix_time=fix_time),
    )


def store_overrides(
    database: Database, chooser: random.Random, nodes: list[str], history: History
) -> tuple[OverrideRemoval, ...]:
    removals: list[OverrideRemoval] = []
    with database.session() as session:
        for index, node in enumerate(nodes):
            tied = NOW - timedelta(hours=chooser.randrange(10, 100))
            # Locale-aware sorting would put these tied IDs in the opposite order.
            times = {
                f"a-override-{index}": tied,
                f"B-override-{index}": tied,
                f"c-override-{index}": NOW - timedelta(hours=chooser.randrange(140)),
            }
            for offset, (id, at) in enumerate(times.items()):
                record = PositionRecord(
                    id, node, 10 + offset, 20, None, at, "operator_override", received_at=at
                )
                history[node].append(record)
                payload = encode_replay(ReplayBatch(positions=(record,)))["positions"][0]
                session.add(ReplayPosition(id=id, node=node, observed_at=at, payload=payload))
            removed_at = chooser.choice(
                (tied, tied - timedelta(hours=1), tied + timedelta(hours=3))
            )
            removals.append(OverrideRemoval(f"removal-{index}", node, removed_at))
            session.add(
                PositionRemovalRow(id=f"removal-{index}", node_id=node, occurred_at=removed_at)
            )
    return tuple(removals)


@pytest.mark.parametrize("seed_value", [1, 2, 3])
def test_checkpoints_match_full_history_after_any_arrival_order(
    database: Database, seed_value: int
) -> None:
    chooser = random.Random(seed_value)
    repository = seed(database)
    natives = [SENDER, 0x20000001, 0x20000002]
    # Reports are generated without regard to time, so most of them arrive late.
    for index in range(90):
        report = random_report(chooser, natives[index % 3])
        assert (
            apply(database, repository, delivery(f"report-{index}", report, delayed=True))["status"]
            == "projected"
        )
    history = full_history(database)
    records = [record for reports in history.values() for record in reports]
    assert any(record.ingest_class == "possible_replay" for record in records)
    with database.session() as session:
        stored = {str(id) for id in session.scalars(select(PositionCandidateRow.id))}
    assert stored == {record.id for record in records if is_selectable(record)}
    # The third node keeps automatic positions only.
    nodes = [mesh_node_id(NETWORK, native) for native in natives[:2]]
    removals = store_overrides(database, chooser, nodes, history)
    for _ in range(20):
        until = NOW - timedelta(minutes=chooser.randrange(5 * 24 * 60))
        length = chooser.choice((timedelta(minutes=30), timedelta(hours=6), timedelta(days=2)))
        assert_parity(database, TimeRange(until - length, until), history, removals)


@pytest.mark.parametrize(
    "order",
    [("contact", "old", "live", "moved"), ("moved", "live", "old", "contact")],
)
def test_meshcore_contacts_and_shared_adverts_keep_their_precedence_before_the_range(
    database: Database, order: tuple[str, ...]
) -> None:
    repository = mesh.seed(database)
    hour = timedelta(hours=1)
    items = {
        "contact": (mesh.cached_contact(NOW - 9 * hour), mesh.COMPANION),
        "old": (shared(mesh.advert(), NOW - 6 * hour), mesh.REPEATER),
        "live": (mesh.heard(mesh.advert(), at=NOW - 3 * hour), mesh.COMPANION),
        "moved": (
            shared(mesh.advert(mesh.app_data(location=mesh.MOVED)), NOW - hour),
            mesh.REPEATER,
        ),
    }
    for name in order:
        data, source = items[name]
        mesh.apply(database, repository, name, data, source=source)
    history = full_history(database)
    seen: list[float] = []
    for hours in (8, 5, 2, 0):
        until = NOW - hours * hour + timedelta(minutes=30)
        # Every report is older than this range, so only checkpoints supply positions.
        period = TimeRange(until - timedelta(minutes=10), until)
        assert_parity(database, period, history)
        views = PostgresObservationRepository(database)
        result = views.read_workspace(WorkspaceQuery(range=period))
        sender = next(row for row in result.nodes if row.id == mesh.node(mesh.SENDER))
        assert sender.position is not None and sender.position_history == ()
        seen.append(sender.position.latitude)
    # A cached claim yields to a shared one, and neither replaces the live advert.
    assert seen == [41.0, 42.0, 42.0, 42.0]


def test_copy_reclassified_as_a_replay_withdraws_its_checkpoint(database: Database) -> None:
    repository = seed(database)
    counted = replace(observation(NOW + timedelta(minutes=3)), packet_id=60, position=HOME)
    moved = replace(counted, received_at=NOW + timedelta(minutes=6), position=AWAY)
    after = replace(
        observation(NOW + timedelta(minutes=9)), packet_id=61, position=coarse(HOME, 13)
    )
    for name, data in (("counted", counted), ("moved", moved), ("after", after)):
        apply(database, repository, delivery(name, data))
    period = TimeRange(NOW + timedelta(hours=1), NOW + timedelta(hours=2))
    views = PostgresObservationRepository(database)
    node = mesh_node_id(NETWORK, SENDER)

    def current() -> tuple[str, datetime | None]:
        result = views.read_workspace(WorkspaceQuery(range=period))
        row = next(row for row in result.nodes if row.id == node)
        assert row.position is not None
        return row.position_selection_reason, row.position.received_at

    # Movement replaced the fine position, so the later coarse one stands alone.
    assert current() == ("latest", after.received_at)
    anchor = replace(
        observation(NOW - timedelta(minutes=5)),
        packet_id=60,
        packet_type="encrypted",
        port=None,
        decode_state="encrypted_no_matching_key",
        fingerprint_kind="ciphertext",
        fingerprint="b" * 64,
    )
    apply(database, repository, delivery("late-anchor", anchor, delayed=True))
    # The movement turned out to be a replay, so the fine position was never replaced.
    assert current() == ("retained_finer", counted.received_at)
    assert count(database, PositionCandidateRow) == 2
    assert_parity(database, period, full_history(database))


# Cached records


def project(database: Database) -> None:
    with Projector(database) as projector:
        while projector.run_once():
            pass


def test_unchanged_contacts_across_reconnects_are_stored_once(database: Database) -> None:
    repository = mesh.seed(database)

    def reconnect(id: str, data: MeshObservation, source: str = mesh.COMPANION) -> None:
        repository.append(IngestionDelivery(source, 7, 7, mesh.NETWORK, id, data))
        project(database)

    for index in range(5):
        reconnect(f"connection-{index}", mesh.cached_contact(NOW + timedelta(hours=index)))
    assert count(database, ObservationHistoryRow) == count(database, PositionCandidateRow) == 1
    with database.session() as session:
        receipts = list(session.scalars(select(IngestionReceiptRow)))
        # Every admission is complete, and none of them is reported as a loss.
        assert len(receipts) == 5
        assert all(row.projected_at is not None and row.drop_reason is None for row in receipts)
        assert health_view(session.get(SourceHealthRow, mesh.COMPANION)).recorded_loss == 0
        identity = session.get(NodeIdentityRow, mesh.node(mesh.SENDER))
        assert identity is not None and identity.metadata_at is None and identity.name_at is None
    contact = mesh.sender_node(database)
    assert contact.last_heard is None and contact.position is not None
    assert contact.position.received_at == NOW
    # A retry is still the same receipt.
    repeated = IngestionDelivery(
        mesh.COMPANION,
        7,
        7,
        mesh.NETWORK,
        "connection-4",
        mesh.cached_contact(NOW + timedelta(hours=4)),
    )
    assert repository.append(repeated).duplicate

    base = mesh.cached_contact(NOW + timedelta(hours=5))
    assert base.position is not None
    moved = replace(base, position=replace(base.position, latitude=44.0))
    reconnect("moved", moved)
    # Returning to an earlier value is a change from the stored one.
    reconnect("returned", mesh.cached_contact(NOW + timedelta(hours=6)))
    newer = mesh.cached_contact(NOW + timedelta(hours=7))
    assert newer.reported_at is not None
    reconnect("advertised", replace(newer, reported_at=newer.reported_at + timedelta(hours=1)))
    # Another source's copy is its own evidence.
    other = replace(mesh.cached_contact(NOW + timedelta(hours=8)), gateway_key=mesh.REPEATER_KEY)
    reconnect("other-source", other, mesh.REPEATER)
    assert count(database, ObservationHistoryRow) == 5


def test_repeated_radio_database_keeps_every_real_reception(database: Database) -> None:
    repository = seed(database)
    cached = replace(
        observation(),
        packet_id=0,
        packet_type="nodeinfo",
        ingest_class="device_cache",
        connection="tcp",
        rssi_dbm=None,
        snr_db=None,
        notes=("direct_radio_report", "radio_node_database_snapshot"),
        node_claim=NodeClaim(SENDER, "Fictional cached name"),
        position=replace(HOME, origin="device_cache"),
        telemetry=(TelemetryValue("battery", 80, "%"),),
        reported_at=NOW - timedelta(days=1),
        reported_time_state="plausible",
    )

    def add(id: str, minutes: int, data: MeshObservation, **changes: object) -> None:
        at = NOW + timedelta(minutes=minutes)
        repository.append(delivery(id, replace(data, received_at=at, **cast(Any, changes))))
        project(database)

    add("first", 0, cached)
    # The radio heard the node again, but its saved values are the same.
    add("reconnected", 60, cached, reported_at=NOW)
    assert count(database, ObservationHistoryRow) == 1
    add("earlier-spool", -60, cached)
    add("discharged", 120, cached, telemetry=(TelemetryValue("battery", 70, "%"),))
    assert count(database, ObservationHistoryRow) == 3

    # A packet with its own ID is evidence, and identical receptions are never merged.
    replayed = replace(cached, packet_id=900, notes=("reception_evidence_absent",))
    add("replayed", 121, replayed)
    add("replayed-again", 122, replayed)
    heard = replace(observation(), node_claim=NodeClaim(SENDER, "Fictional heard name"))
    for index in range(3):
        add(f"heard-{index}", 130, heard)
    assert count(database, ObservationHistoryRow) == 8
    assert len(read(database).receptions) == 8
    assert sum(row.counts_as_traffic for row in read(database).receptions) == 3
    with database.session() as session:
        node = session.get(NodeProjection, mesh_node_id(NETWORK, SENDER))
        assert node is not None and node.name == "Fictional heard name"


def test_stored_contact_survives_a_new_repository_and_projector(database: Database) -> None:
    mesh.seed(database)
    for index in range(2):
        # Nothing in memory connects these two deliveries.
        PostgresIngestionRepository(database).append(
            IngestionDelivery(
                mesh.COMPANION,
                7,
                7,
                mesh.NETWORK,
                f"process-{index}",
                mesh.cached_contact(NOW + timedelta(days=index)),
            )
        )
        project(database)
    assert count(database, ObservationHistoryRow) == 1
