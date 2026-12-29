"""Each storage stage omits only what it names, and every omission stays visible."""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from bunnyui.domain.ingestion import IngestionDelivery, MeshObservation, TelemetryValue
from bunnyui.domain.observations import IdempotencyConflict
from bunnyui.domain.retention import StorageStage
from bunnyui.domain.rollups import Completeness, Grain, RollupFamily
from bunnyui.domain.sources import SourceError
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import ReceptionFact
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.ingestion import PostgresIngestionRepository
from bunnyui.storage.ingestion_maintenance import (
    RAW_COVERAGE_NOTE,
    RAW_NOTE,
    RAW_OMITTED,
    STORAGE_LIMIT,
    TEMPORARY_DUPLICATES_NOTE,
    TEMPORARY_TELEMETRY_NOTE,
)
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.rollup_tables import SuppressedReceptionRow
from bunnyui.storage.rollups import read_bucket_status
from bunnyui.storage.source_tables import SourceConfigurationRow
from sqlalchemy import select

from backend.tests.maintenance_ingestion.support import (
    HOUR,
    admit_and_finish,
    coverage,
    finish,
    hour_at,
    open_day,
    press,
    receipt,
    summarize,
)
from backend.tests.meshcore import test_projection as mesh
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, observation, seed
from backend.tests.mqtt.test_storage_evidence import SENDER, facts, named, opaque
from backend.tests.retention.support import count, totals

pytestmark = pytest.mark.integration
INSTANT = timedelta(microseconds=1)


def undecoded(at: datetime, raw: bytes = b"fictional opaque bytes") -> MeshObservation:
    return replace(opaque(at), ciphertext=raw)


def history(database: Database) -> dict[str, ObservationHistoryRow]:
    with database.session() as session:
        rows = session.scalars(select(ObservationHistoryRow)).all()
        session.expunge_all()
    return {row.receipt_id: row for row in rows}


def assert_retry(
    repository: PostgresIngestionRepository, item: IngestionDelivery, changed: MeshObservation
) -> None:
    assert repository.append(item).duplicate
    with pytest.raises(IdempotencyConflict):
        repository.append(replace(item, observation=changed))


@pytest.mark.parametrize(
    ("used", "stage", "raw"),
    [
        (None, StorageStage.UNKNOWN, True),
        (749, StorageStage.NORMAL, True),
        (849, StorageStage.WARNING, True),
        (850, StorageStage.RAW_LIMITED, False),
        (919, StorageStage.RAW_LIMITED, False),
    ],
)
def test_raw_bytes_are_omitted_only_from_the_raw_limit(
    database: Database, used: int | None, stage: StorageStage, raw: bool
) -> None:
    repository = seed(database)
    assert press(database, used) is stage
    item = delivery("opaque", undecoded(NOW))
    id = str(apply(database, repository, item)["receipt_id"])
    stored, row = receipt(database, "opaque"), history(database)[id]
    for payload in (stored.admitted_payload, row.payload):
        assert (payload["ciphertext"] is not None) == raw
        assert (RAW_NOTE in payload["notes"]) != raw
    assert (stored.payload_digest is None, stored.retention_state is None) == (raw, raw)
    assert (RAW_NOTE in row.notes) != raw
    expected = [] if raw else [(NOW, NOW + INSTANT, "limited", RAW_COVERAGE_NOTE, 0)]
    assert coverage(database, "retention") == expected
    # The receipt still proves the exact bytes that it no longer holds.
    assert_retry(repository, item, undecoded(NOW, b"other fictional bytes"))


def test_raw_bytes_admitted_before_the_limit_are_omitted_by_projection(database: Database) -> None:
    repository = seed(database)
    items = [delivery(f"opaque-{index}", undecoded(NOW + index * HOUR / 4)) for index in range(3)]
    waiting = [repository.append(item).work_id for item in items]
    open_day(database, NOW)
    assert receipt(database, "opaque-0").admitted_payload["ciphertext"] is not None
    press(database, 900)
    for item, work_id in zip(items, waiting, strict=True):
        assert_retry(repository, item, undecoded(NOW, b"other fictional bytes"))
        assert finish(database, work_id)["status"] == "projected"
        assert_retry(repository, item, undecoded(NOW, b"other fictional bytes"))
        assert receipt(database, item.receipt_id).retention_state == RAW_OMITTED
    assert all(row.payload["ciphertext"] is None for row in history(database).values())
    # One row describes the whole hour, however many records it covers.
    assert coverage(database, "retention") == [
        (NOW, NOW + HOUR / 2 + INSTANT, "limited", RAW_COVERAGE_NOTE, 0)
    ]


def heard_by(
    at: datetime, gateway: int = 0x87654321, *, hops: int = 3, name: str = "Current"
) -> MeshObservation:
    return replace(named(SENDER, name, at, 42), gateway_id=gateway, hop_limit=hops)


def test_pressure_keeps_reclassifiable_details_until_settlement(
    database: Database,
) -> None:
    repository = seed(database, second_source=True)

    def at(seconds: int) -> datetime:
        return NOW + timedelta(seconds=seconds)

    press(database, 920)
    changed = replace(heard_by(at(6), name="Renamed"), fingerprint="b" * 64)
    metered = replace(heard_by(at(7)), telemetry=(TelemetryValue("voltage", 3.9, "V"),))
    items = [
        # Each first copy of a source, a gateway's signal, or other content keeps its detail.
        ("first", delivery("first", heard_by(at(0))), "projected"),
        ("again", delivery("again", heard_by(at(1))), "projected"),
        ("gateway", delivery("gateway", heard_by(at(2), 0x11111111)), "projected"),
        ("relayed", delivery("relayed", heard_by(at(3), 0x22222222, hops=2)), "projected"),
        ("relayed-2", delivery("relayed-2", heard_by(at(4), 0x33333333, hops=1)), "projected"),
        ("source", delivery("source", heard_by(at(5)), source="second-source"), "projected"),
        ("metered", delivery("metered", metered), "projected"),
        ("changed", delivery("changed", changed), "projected"),
        ("late", delivery("late", heard_by(at(-1)), delayed=True), "projected"),
    ]
    for name, item, status in items:
        result = apply(database, repository, item)
        assert result["status"] == status, name
        stored = receipt(database, name)
        assert stored.payload is None and stored.payload_digest is not None
        assert_retry(repository, item, replace(item.observation, rssi_dbm=-1.0))
        if name in {"again", "relayed-2"}:
            with database.session() as session:
                assert facts(session, SENDER)[2] == item.observation.received_at
    assert len(history(database)) == 9
    limited = coverage(database, "retention")
    assert {row[3] for row in limited} == {TEMPORARY_DUPLICATES_NOTE, TEMPORARY_TELEMETRY_NOTE}
    assert all(state == "limited" and dropped == 0 for _, _, state, _, dropped in limited)
    assert any(since <= at(1) and until > at(4) for since, until, _, _, _ in limited)

    summarize(database)
    bucket = hour_at(NOW)
    receptions = totals(database, RollupFamily.RECEPTIONS, bucket)
    # Eight copies arrived in this hour, and "late" belongs to the previous one.
    assert sum(row["receptions"] for row in receptions.values()) == 8
    packets = totals(database, RollupFamily.PACKETS, bucket, scope="all")
    assert [row["packets"] for row in packets.values()] == [1]
    with database.session() as session:
        (status,) = read_bucket_status(session, Grain.HOURLY, NOW, NOW + HOUR)
    assert status.completeness is Completeness.COMPLETE


def test_duplicate_without_another_copy_in_its_hour_keeps_its_detail(database: Database) -> None:
    repository = seed(database)
    press(database, 920)
    for minutes in (-3, 3):
        item = delivery(f"minute-{minutes}", heard_by(NOW + timedelta(minutes=minutes)))
        assert apply(database, repository, item)["status"] == "projected"
    item = delivery("minute-4", heard_by(NOW + timedelta(minutes=4)))
    assert apply(database, repository, item)["status"] == "projected"
    # Outside the occurrence window, the same content is a possible replay with its own row.
    item = delivery("minute-30", heard_by(NOW + timedelta(minutes=30)))
    assert apply(database, repository, item)["possible_replay"] is True
    assert (len(history(database)), count(database, SuppressedReceptionRow)) == (4, 0)


def test_meshcore_duplicates_follow_the_same_rule(database: Database) -> None:
    repository = mesh.seed(database)
    press(database, 920)
    copies = [
        (mesh.delivery("first", mesh.heard()), "projected"),
        (mesh.delivery("again", mesh.heard(NOW + timedelta(seconds=1))), "projected"),
        (
            mesh.delivery("log", mesh.logged(NOW + timedelta(seconds=2)), mesh.REPEATER),
            "projected",
        ),
        # Outside the two-minute window this is another packet.
        (mesh.delivery("next", mesh.heard(NOW + timedelta(minutes=3))), "projected"),
    ]
    for item, status in copies:
        assert mesh.apply(database, repository, item)["status"] == status, item.receipt_id
        assert repository.append(item).duplicate
    assert len(history(database)) == 4
    assert count(database, ReceptionFact) == 4
    assert count(database, SuppressedReceptionRow) == 0


def assert_paused(repository: PostgresIngestionRepository, item: IngestionDelivery) -> None:
    with pytest.raises(SourceError, match="storage_admission_paused") as refused:
        repository.append(item)
    assert refused.value.status == 503


def test_the_limit_drops_admitted_records_and_pauses_new_ones(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, delivery("before", heard_by(NOW)))
    items = [
        delivery(f"admitted-{index}", heard_by(NOW + timedelta(minutes=20 + index), name="Lost"))
        for index in range(3)
    ]
    paused = delivery("paused", heard_by(NOW + timedelta(minutes=30), name="Paused"))
    waiting = [repository.append(item).work_id for item in items]
    assert press(database, 970) is StorageStage.STOPPED
    assert_paused(repository, paused)
    for item, work_id in zip(items, waiting, strict=True):
        assert finish(database, work_id) == {
            "receipt_id": work_id,
            "status": "dropped",
            "reason": STORAGE_LIMIT,
        }
        stored = receipt(database, item.receipt_id)
        assert stored.payload is None and stored.payload_digest is not None
        assert stored.drop_reason == stored.retention_state == STORAGE_LIMIT
        assert stored.projected_at is not None
        assert finish(database, work_id)["status"] == "duplicate"
        assert_retry(repository, item, replace(item.observation, hop_limit=1))
    assert_paused(repository, paused)
    assert len(history(database)) == 1
    first, last = (item.observation.received_at for item in (items[0], items[-1]))
    # Only the dropped records are lost. The paused one still waits with its source.
    losses = [(first, last + INSTANT, "gap", "Observation loss: storage_limit", 3)]
    assert coverage(database, "loss") == losses
    with database.session() as session:
        assert facts(session, SENDER)[0] == "Current"
        assert [node.id for node in session.scalars(select(NodeProjection))]
    # Space returned. A dropped record stays dropped, and a paused one is stored late.
    press(database, 500)
    assert repository.append(items[0]).duplicate
    late = admit_and_finish(database, repository, replace(paused, delayed=True))
    assert late["status"] == "projected"
    stored_late = history(database)[str(late["receipt_id"])]
    assert stored_late.payload["ingest_class"] == "delayed"
    assert stored_late.received_at == paused.observation.received_at
    fresh = delivery("after", heard_by(NOW + timedelta(minutes=40), name="Newer"))
    assert admit_and_finish(database, repository, fresh)["status"] == "projected"
    assert coverage(database, "loss") == losses


def test_the_source_fence_precedes_the_storage_decision(database: Database) -> None:
    repository = seed(database)
    press(database, 970)
    with database.session() as session:
        source = session.get(SourceConfigurationRow, "fictional-source")
        assert source is not None
        source.generation = 8
    with pytest.raises(SourceError, match="ingestion_fenced"):
        repository.append(delivery("stale", observation()))


def test_a_failed_probe_never_lifts_or_invents_a_restriction(database: Database) -> None:
    repository = seed(database)
    # Nothing was ever measured, so nothing is omitted.
    assert press(database, None) is StorageStage.UNKNOWN
    item = delivery("unknown", undecoded(NOW))
    assert apply(database, repository, item)["status"] == "projected"
    assert receipt(database, "unknown").admitted_payload["ciphertext"] is not None
    assert press(database, 970) is press(database, None) is StorageStage.STOPPED
    paused = delivery("stopped", observation(NOW + HOUR))
    # The failed probe keeps the restriction, so the record is refused, not dropped.
    assert_paused(repository, paused)
    assert coverage(database, "loss") == []
    assert press(database, 100) is StorageStage.NORMAL
    assert admit_and_finish(database, repository, paused)["status"] == "projected"
    fresh = delivery("normal", replace(observation(NOW + HOUR), packet_id=43))
    assert admit_and_finish(database, repository, fresh)["status"] == "projected"
