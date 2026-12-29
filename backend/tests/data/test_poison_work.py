"""One bad work item is set aside visibly, while temporary database errors are retried."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import SourceError, mesh_node_id
from bunnyui.domain.workspace import TimeRange, WorkspaceQuery
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import (
    IngestionReceiptRow,
    ObservationHistoryRow,
    WorkQuarantineRow,
)
from bunnyui.storage.models import (
    CommittedWork,
    NodeProjection,
    RuntimeState,
    SourceProjection,
    UIEvent,
)
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector, ProjectorLostLock
from bunnyui.storage.quarantine import INVALID_PAYLOAD, MalformedWork, quarantine_reason
from bunnyui.storage.source_tables import SourceCoverageRow, SourceHealthRow
from bunnyui.storage.sources import health_view
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError

from backend.tests.mqtt.test_ingestion import NOW, QUERY, delivery, observation, read, seed

SOURCE = "fictional-source"
CANARY = "fictional-private-canary"


def changed(**values: Any) -> Callable[[dict[str, Any]], dict[str, Any]]:
    return lambda payload: {**payload, **values}


def without(name: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    return lambda payload: {key: value for key, value in payload.items() if key != name}


def add_work(database: Database, kind: str, payload: object, seconds: int = 0) -> UUID:
    id = uuid4()
    with database.session() as session:
        session.add(
            CommittedWork(
                id=id,
                idempotency_key=f"fixture:{id}",
                kind=kind,
                payload=cast(dict[str, Any], payload),
                created_at=utc_now() + timedelta(seconds=seconds),
            )
        )
    return id


def quarantined(database: Database) -> dict[UUID, WorkQuarantineRow]:
    with database.session() as session:
        return {row.work_id: row for row in session.scalars(select(WorkQuarantineRow))}


def pending(database: Database) -> int:
    return PostgresObservationRepository(database).read_snapshot().pending_work


def visible_losses(database: Database, period: TimeRange) -> list[int]:
    workspace = PostgresObservationRepository(database).read_workspace(WorkspaceQuery(range=period))
    return [row.dropped_count for row in workspace.coverage if row.dropped_count]


def run_once(database: Database) -> int:
    with Projector(database) as projector:
        return projector.run_once()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("corrupt", "reason"),
    [
        pytest.param(changed(received_at=CANARY), INVALID_PAYLOAD, id="invalid-time"),
        pytest.param(without("received_at"), INVALID_PAYLOAD, id="missing-field"),
        pytest.param(changed(node_claim=CANARY), INVALID_PAYLOAD, id="wrong-type"),
        pytest.param(
            changed(schema_version=99), "unsupported_observation_version", id="unknown-version"
        ),
        pytest.param(changed(packet_id=2**70), "invalid_database_value", id="out-of-range"),
    ],
)
def test_good_bad_good_projects_both_and_reports_one_loss(
    database: Database, corrupt: Callable[[dict[str, Any]], dict[str, Any]], reason: str
) -> None:
    repository = seed(database)
    receipts = [
        repository.append(delivery(name, replace(observation(), packet_id=packet_id))).work_id
        for name, packet_id in (("good", 1), ("bad", 2), ("also-good", 3))
    ]
    with database.session() as session:
        row = session.get(IngestionReceiptRow, receipts[1])
        assert row is not None
        row.payload = corrupt(row.admitted_payload)
    assert run_once(database) == 3
    assert run_once(database) == 0 and pending(database) == 0
    result = read(database)
    assert {packet.packet_id for packet in result.packets} == {1, 3}
    assert len(result.receptions) == 2

    (item,) = quarantined(database).values()
    assert (str(item.work_id), item.kind) == (receipts[1], "mqtt.observation")
    assert (item.source_id, item.reason) == (SOURCE, reason)
    with database.session() as session:
        states = [session.get(IngestionReceiptRow, id) for id in receipts]
        assert [row.drop_reason for row in states if row is not None] == [None, reason, None]
        assert all(row is not None and row.projected_at is not None for row in states)
        # The public counter and the coverage interval both report exactly one loss.
        assert health_view(session.get(SourceHealthRow, SOURCE)).recorded_loss == 1
        loss = session.scalars(
            select(SourceCoverageRow).where(SourceCoverageRow.kind == "loss")
        ).one()
        assert (loss.state, loss.dropped_count, loss.since) == ("gap", 1, NOW)
        assert loss.until == NOW + timedelta(microseconds=1)
        events = list(session.scalars(select(UIEvent)))
        assert [(row.kind, row.payload) for row in events] == [
            ("source.observation", {"observations": 3, "dropped": 1}),
            ("messages.changed", {}),
        ]
        assert CANARY not in loss.note and reason in loss.note
    workspace = PostgresObservationRepository(database).read_workspace(QUERY)
    assert [row.dropped_count for row in workspace.coverage if row.state == "gap"] == [1]


@pytest.mark.integration
def test_every_malformed_kind_is_set_aside_between_good_items(database: Database) -> None:
    repository = seed(database)
    repository.append(delivery("before", observation()))
    empty: dict[str, Any] = {"nodes": [], "sources": [], "links": []}
    bad: dict[UUID, str] = {}
    for kind, payload, reason in (
        ("unknown", {"note": CANARY}, "unknown_work_kind"),
        ("node.watch", [CANARY], INVALID_PAYLOAD),
        ("node.watch", {"node_id": {"id": CANARY}, "watched": True}, INVALID_PAYLOAD),
        ("node.watch", {"node_id": CANARY, "watched": True}, "invalid_watched_node_work"),
        ("mqtt.observation", {}, INVALID_PAYLOAD),
        ("mqtt.observation", {"receipt_id": CANARY}, "observation_receipt_unavailable"),
        ("fixture.load", {}, INVALID_PAYLOAD),
        ("fixture.load", {**empty, "replay": CANARY}, INVALID_PAYLOAD),
        ("node.position.override", {"node_id": CANARY}, INVALID_PAYLOAD),
        ("mqtt.source.health", {"source_id": SOURCE}, INVALID_PAYLOAD),
    ):
        bad[add_work(database, kind, payload, len(bad) + 1)] = reason
    good = delivery("after", replace(observation(), packet_id=43))
    last = repository.append(good).work_id
    with database.session() as session:
        work = session.get(CommittedWork, UUID(last))
        assert work is not None
        work.created_at = utc_now() + timedelta(minutes=1)
    assert run_once(database) == len(bad) + 2 and pending(database) == 0
    assert len(read(database).receptions) == 2
    rows = quarantined(database)
    assert {id: row.reason for id, row in rows.items()} == bad
    # Only the source report names a configured source, so only it changes a source's status.
    assert [row.kind for row in rows.values() if row.source_id is not None] == [
        "mqtt.source.health"
    ]
    with database.session() as session:
        interval = session.scalars(
            select(SourceCoverageRow).where(SourceCoverageRow.kind == "loss")
        ).one()
        # A lost status report is not a lost observation.
        assert (interval.state, interval.dropped_count) == ("limited", 0)
        events = list(session.scalars(select(UIEvent).order_by(UIEvent.sequence)))
        assert [row.sequence for row in events] == list(range(1, 11))
        # Each item is announced once: by itself, by its source, or in the batch total.
        assert [(row.kind, row.payload) for row in events] == [
            *[("projection.health", {"status": "quarantined", "count": 1})] * 7,
            ("source.health", {"source_id": SOURCE, "status": "quarantined"}),
            ("source.observation", {"observations": 4, "dropped": 2}),
            ("messages.changed", {}),
        ]
        assert CANARY not in interval.note
        assert all(CANARY not in str(row.payload) for row in events)


@pytest.mark.integration
def test_failed_item_leaves_none_of_its_own_changes(database: Database) -> None:
    fixture: dict[str, Any] = {
        "sources": [
            {
                "id": "half-applied",
                "name": "Half applied",
                "protocol": "meshtastic",
                "state": "simulated",
                "capabilities": [],
            }
        ],
        "nodes": [
            {
                "id": "orphan",
                "name": "Orphan",
                "protocol": "meshtastic",
                "network_id": "fictional",
                "source_id": "absent",
                "watched": False,
            }
        ],
        "links": [],
    }
    id = add_work(database, "fixture.load", fixture)
    assert run_once(database) == 1
    assert quarantined(database)[id].reason == "integrity_violation"
    with database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None and not state.fixture_mode
        # The only event reports the set-aside item, not the fixture it failed to load.
        assert state.sequence == 1
        assert list(session.scalars(select(UIEvent.kind))) == ["projection.health"]
        assert session.get(SourceProjection, "half-applied") is None
        assert session.get(NodeProjection, "orphan") is None


@pytest.mark.integration
@pytest.mark.parametrize(
    "received_at",
    [datetime(9999, 12, 31, 12, tzinfo=UTC), datetime.max.replace(tzinfo=UTC)],
    ids=["last-day", "last-instant"],
)
def test_unstorable_receive_time_is_counted_instead_of_retried(
    database: Database, received_at: datetime
) -> None:
    repository = seed(database)
    id = repository.append(delivery("last-day", observation(received_at))).work_id
    repository.append(delivery("good", observation()))
    assert run_once(database) == 2 and pending(database) == 0
    assert quarantined(database)[UUID(id)].reason == "unsupported_receive_time"
    assert len(read(database).receptions) == 1
    with database.session() as session:
        work = session.get(CommittedWork, UUID(id))
        assert work is not None
        queued_at = work.created_at
        loss = session.scalars(
            select(SourceCoverageRow).where(SourceCoverageRow.kind == "loss")
        ).one()
        # No query can reach the reported time, so the loss appears where it was queued.
        assert (loss.since, loss.until) == (queued_at, queued_at + timedelta(microseconds=1))
    recent = TimeRange(queued_at - timedelta(hours=1), queued_at + timedelta(hours=1))
    assert visible_losses(database, recent) == [1]


@pytest.mark.integration
def test_loss_belongs_to_exactly_one_adjacent_range(database: Database) -> None:
    repository = seed(database)
    at = NOW - timedelta(hours=5)
    # The valid record makes the source visible, so that its coverage is reported.
    repository.append(delivery("good", replace(observation(), packet_id=43)))
    id = repository.append(delivery("late", observation(at), delayed=True)).work_id
    with database.session() as session:
        row = session.get(IngestionReceiptRow, id)
        assert row is not None
        row.payload = changed(received_at=CANARY)(row.admitted_payload)
    assert run_once(database) == 2
    # A range includes its start and excludes its end, for a loss as for a reception.
    assert visible_losses(database, TimeRange(at, at + timedelta(hours=1))) == [1]
    assert visible_losses(database, TimeRange(at - timedelta(hours=1), at)) == []
    after = at + timedelta(microseconds=1)
    assert visible_losses(database, TimeRange(after, after + timedelta(hours=1))) == []
    workspace = PostgresObservationRepository(database).read_workspace(
        WorkspaceQuery(range=TimeRange(at, at + timedelta(hours=1)))
    )
    loss = next(row for row in workspace.coverage if row.dropped_count)
    assert (loss.state, loss.since, loss.until) == ("gap", at, after)
    with database.session() as session:
        assert health_view(session.get(SourceHealthRow, SOURCE)).recorded_loss == 1


@pytest.mark.integration
@pytest.mark.parametrize("code", ["40001", "40P01", "55P03", "57014", "53200"])
def test_temporary_server_errors_keep_work_pending(database: Database, code: str) -> None:
    repository = seed(database)
    repository.append(delivery("first", observation()))
    repository.append(delivery("second", replace(observation(), packet_id=43)))
    with database.session() as session:
        session.execute(
            text(f"""CREATE FUNCTION fixture_failure() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'fixture' USING ERRCODE = '{code}'; END $$""")
        )
        session.execute(
            text("""CREATE TRIGGER fixture_failure BEFORE INSERT ON logical_packet
                FOR EACH ROW EXECUTE FUNCTION fixture_failure()""")
        )
    with pytest.raises(ProjectorLostLock):
        run_once(database)
    assert quarantined(database) == {} and pending(database) == 2
    with database.session() as session:
        assert session.get(SourceHealthRow, SOURCE) is None
        session.execute(text("DROP TRIGGER fixture_failure ON logical_packet"))
    assert run_once(database) == 2
    assert len(read(database).receptions) == 2


@pytest.mark.integration
def test_missing_partition_is_not_mistaken_for_bad_data(database: Database) -> None:
    def history(at: datetime, protocol: str) -> ObservationHistoryRow:
        return ObservationHistoryRow(
            received_at=at,
            receipt_id=str(uuid4()),
            network_id="fictional",
            source_id=SOURCE,
            protocol=protocol,
            native_sender=1,
            packet_id=1,
            logical_id=str(uuid4()),
            counts_as_traffic=False,
            possible_replay=False,
            notes=[],
            payload={},
        )

    with pytest.raises(IntegrityError) as missing, database.session() as session:
        session.add(history(datetime(2001, 1, 1, tzinfo=UTC), "meshtastic"))
    assert quarantine_reason(missing.value) is None
    with pytest.raises(IntegrityError) as invalid, database.session() as session:
        session.add(history(utc_now(), "fictional"))
    assert quarantine_reason(invalid.value) == "integrity_violation"
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(ObservationHistoryRow)) == 0


def test_only_data_errors_have_a_reason_and_it_never_repeats_their_text() -> None:
    assert quarantine_reason(MalformedWork("unknown_work_kind")) == "unknown_work_kind"
    assert quarantine_reason(SourceError("invalid_meshcore_observation")) == (
        "invalid_meshcore_observation"
    )
    for error in (
        ValueError(CANARY),
        KeyError(CANARY),
        TypeError(CANARY),
        SourceError("No! " * 40),
    ):
        assert quarantine_reason(error) == INVALID_PAYLOAD
    for error in (
        RuntimeError(CANARY),
        AssertionError(CANARY),
        AttributeError(CANARY),
        MemoryError(),
        OperationalError("SELECT 1", {}, Exception(CANARY)),
    ):
        assert quarantine_reason(error) is None


@pytest.mark.integration
def test_good_item_still_describes_its_node_beside_a_bad_one(database: Database) -> None:
    repository = seed(database)
    add_work(database, "unknown", {})
    repository.append(delivery("good", observation()))
    assert run_once(database) == 2
    with database.session() as session:
        assert session.get(NodeProjection, mesh_node_id("fictional-network", 0x12345678))
