"""Late records, retries, repeats, and names behave the same after older detail is removed."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from bunnyui.domain.ingestion import PositionSample, TelemetryValue
from bunnyui.domain.observations import IdempotencyConflict, utc_now
from bunnyui.storage import ingestion
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import IngestionReceiptRow, ObservationHistoryRow
from bunnyui.storage.ingestion_maintenance import (
    DETAIL_EXPIRED,
    LATE_BEYOND_WINDOW,
    detail_admission_floor,
    late_receipt_reason,
)
from bunnyui.storage.metadata_baseline import fold_metadata
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.partition_maintenance import partition_days
from bunnyui.storage.retention import PruneCategory
from bunnyui.storage.source_tables import NodeIdentityRow
from sqlalchemy import delete, select, text, update

from backend.tests.data.test_cache_ordering import (
    AWAY,
    HOME,
    RADIOS,
    Radio,
    history,
    references,
)
from backend.tests.data.test_cache_ordering import at as minute
from backend.tests.maintenance_ingestion.support import (
    admit_and_finish,
    coverage,
    finish,
    open_day,
    press,
    receipt,
)
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, observation, seed
from backend.tests.mqtt.test_storage_evidence import (
    NETWORK,
    SENDER,
    facts,
    measured,
    named,
    opaque,
)
from backend.tests.retention.support import count, set_floors
from backend.tests.retention.test_pruning import run

pytestmark = pytest.mark.integration
INSTANT = timedelta(microseconds=1)


def days(database: Database) -> frozenset[object]:
    with database.session() as session:
        return frozenset(partition_days(session))


# The late fence


@pytest.mark.parametrize(
    ("late", "detail", "received", "reason"),
    [
        (None, None, -500, None),
        (-36, None, -36, None),
        (-36, None, -37, LATE_BEYOND_WINDOW),
        (-36, -48, -40, LATE_BEYOND_WINDOW),
        (-36, -48, -49, DETAIL_EXPIRED),
        (None, -48, -49, DETAIL_EXPIRED),
    ],
)
def test_each_floor_names_why_a_record_is_too_old(
    database: Database, late: int | None, detail: int | None, received: int, reason: str | None
) -> None:
    def hours(value: int | None) -> datetime | None:
        return None if value is None else NOW + timedelta(hours=value)

    set_floors(database, late_floor=hours(late), detail_floor=hours(detail))
    at = NOW + timedelta(hours=received)
    with database.session() as session:
        assert late_receipt_reason(session, at) == reason
        floor = detail_admission_floor(session)
    present = [value for value in (hours(late), hours(detail)) if value is not None]
    assert floor == max(present, default=None)
    assert floor is None or floor.tzinfo is UTC


def test_a_late_record_finishes_without_its_partition_or_its_payload(database: Database) -> None:
    repository = seed(database)
    floor = NOW - timedelta(days=60)
    set_floors(database, late_floor=floor)
    before = days(database)
    received = floor - timedelta(minutes=30)
    assert received.date() not in before
    items = [
        delivery(f"late-{index}", observation(received + timedelta(minutes=index)), delayed=True)
        for index in range(2)
    ]
    waiting = [repository.append(item).work_id for item in items]
    with database.session() as session:
        # The decision cannot depend on a payload that no longer decodes.
        session.execute(
            update(IngestionReceiptRow)
            .where(IngestionReceiptRow.id == waiting[1])
            .values(payload={"unreadable": True})
        )
    for work_id in waiting:
        result = finish(database, work_id)
        assert (result["status"], result["reason"]) == ("dropped", LATE_BEYOND_WINDOW)
    stored = receipt(database, "late-0")
    assert stored.projected_at is not None and stored.drop_reason == LATE_BEYOND_WINDOW
    assert days(database) == before and count(database, ObservationHistoryRow) == 0
    note = f"Observation loss: {LATE_BEYOND_WINDOW}"
    assert coverage(database, "loss") == [
        (received, received + timedelta(minutes=1) + INSTANT, "gap", note, 2)
    ]
    assert repository.append(items[0]).duplicate
    # The first admissible instant is stored as before.
    edge = delivery("edge", observation(floor), delayed=True)
    assert apply(database, repository, edge)["status"] == "projected"


def test_expired_detail_is_refused_without_a_loss_that_nobody_can_query(
    database: Database,
) -> None:
    repository = seed(database)
    set_floors(database, late_floor=NOW, detail_floor=NOW - timedelta(days=1))
    item = delivery("expired", observation(NOW - timedelta(days=2)), delayed=True)
    assert admit_and_finish(database, repository, item)["reason"] == DETAIL_EXPIRED
    assert coverage(database, "loss") == [] and count(database, ObservationHistoryRow) == 0


# Retries


@pytest.mark.parametrize("used", [100, 850, 920, 970])
@pytest.mark.parametrize("value", [1.0000000200408773e20, 3.399999952144364e38, 0.1, -0.0, 7.0])
def test_number_forms_never_turn_an_exact_retry_into_a_conflict(
    database: Database, used: int, value: float
) -> None:
    repository = seed(database)
    if used != 970:
        press(database, used)
    open_day(database, NOW)
    data = replace(opaque(NOW), ciphertext=b"fictional opaque bytes", snr_db=value)
    item = delivery("float", data)
    work = repository.append(item)
    if used == 970:
        press(database, used)
    finish(database, work.work_id)
    for _attempt in range(2):
        assert repository.append(item).duplicate
        with pytest.raises(IdempotencyConflict):
            repository.append(replace(item, observation=replace(data, snr_db=value + 1e30)))
        # The second attempt compares with a receipt whose payload was removed.
        with database.session() as session:
            session.execute(
                text(
                    "UPDATE ingestion_receipt SET payload = NULL, payload_digest = "
                    "coalesce(payload_digest, encode(sha256(convert_to("
                    "CAST(payload AS text), 'UTF8')), 'hex'))"
                )
            )


def test_a_pruned_receipt_recognizes_its_retry_through_admission(database: Database) -> None:
    repository = seed(database)
    data = replace(observation(), telemetry=(TelemetryValue("uptime", 1e20, "s"),))
    item = delivery("pruned", data)
    apply(database, repository, item)
    set_floors(database, late_floor=minute(40), settled_floor=minute(40))
    assert run(database, PruneCategory.RECEIPT_PAYLOADS, utc_now() + timedelta(days=9)) == 1
    assert receipt(database, "pruned").payload is None
    assert repository.append(item).duplicate
    with pytest.raises(IdempotencyConflict):
        repository.append(replace(item, observation=replace(data, hop_limit=2)))


# Cached repeats


def remove_payload(database: Database, receipt_id: str) -> None:
    with database.session() as session:
        session.execute(
            text(
                "UPDATE ingestion_receipt SET payload = NULL, payload_digest = 'removed' "
                "WHERE receipt_id = :id"
            ),
            {"id": receipt_id},
        )


@RADIOS
def test_a_repeat_without_a_payload_never_hides_a_later_change(
    database: Database, radio: Radio
) -> None:
    repository = radio.seed(database)

    def store(at: int, sample: PositionSample) -> str:
        item = radio.deliver(f"minute-{at}", radio.record(at, sample))
        return str(apply(database, repository, item)["status"])

    assert [store(0, HOME), store(10, HOME)] == ["projected", "unchanged"]
    remove_payload(database, "minute-10")
    assert store(5, AWAY) == "projected"
    # Nothing can restore the repeat, so its reference no longer proves any value.
    assert references(database) == [(0, True), (5, True), (10, False)]
    assert store(20, HOME) == "projected"
    assert [at for at, _ in history(database)] == [0, 5, 20]


@RADIOS
def test_a_change_still_suppresses_repeats_after_its_history_expires(
    database: Database, radio: Radio
) -> None:
    repository = radio.seed(database)
    apply(database, repository, radio.deliver("minute-0", radio.record(0, HOME)))
    remove_payload(database, "minute-0")
    with database.session() as session:
        session.execute(delete(ObservationHistoryRow))
    item = radio.deliver("minute-10", radio.record(10, HOME))
    assert apply(database, repository, item)["status"] == "unchanged"
    assert history(database) == [] and references(database) == [(0, True), (10, False)]


# Metadata


def test_expired_names_and_metrics_survive_a_rebuild(database: Database) -> None:
    repository = seed(database)
    old = NOW - timedelta(days=5)
    report = replace(
        named(SENDER, "Old", old, 50), telemetry=(TelemetryValue("temperature", 20.5, "C"),)
    )
    apply(database, repository, delivery("old", report, delayed=True))
    until = NOW - timedelta(days=4)
    set_floors(database, settled_floor=until)
    with database.session() as session:
        assert fold_metadata(session, until, ingestion.apply_metadata) == 1
        session.execute(
            delete(ObservationHistoryRow).where(ObservationHistoryRow.received_at < until)
        )
    counted = measured(SENDER, NOW + timedelta(minutes=3), 60)
    copy = replace(counted, received_at=NOW + timedelta(minutes=6))
    apply(database, repository, delivery("counted", counted))
    apply(database, repository, delivery("copy", copy))
    # The late anchor makes "copy" a possible replay, which rebuilds the node's metadata.
    anchor = replace(opaque(NOW - timedelta(minutes=5)), packet_id=60)
    result = apply(database, repository, delivery("anchor", anchor, delayed=True))
    assert result["metadata_complete"] is True
    with database.session() as session:
        name, name_at, metadata_at, metrics, _notes = facts(session, SENDER)
    assert (name, name_at, metadata_at) == ("Old", old, counted.received_at)
    assert [metric["name"] for metric in metrics] == ["temperature", "voltage"]


def test_a_rebuild_continues_strictly_after_the_folded_record(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = seed(database)
    # Three reports share one receive time, so only their receipt IDs order them.
    for index in range(3):
        data = named(SENDER, f"Name {index}", NOW, 50 + index)
        apply(database, repository, delivery(f"name-{index}", data))
    with database.session() as session:
        rows = session.scalars(
            select(ObservationHistoryRow).order_by(ObservationHistoryRow.receipt_id)
        ).all()
        ids = [row.receipt_id for row in rows]
        newest = rows[-1].payload["node_claim"]["name"]
    until = NOW + timedelta(hours=1)
    set_floors(database, settled_floor=until)
    rule, applied = ingestion.apply_metadata, list[str]()

    def recorded(
        identity: NodeIdentityRow, node: NodeProjection, row: ObservationHistoryRow
    ) -> None:
        applied.append(row.receipt_id)
        rule(identity, node, row)

    monkeypatch.setattr(ingestion, "apply_metadata", recorded)
    for folded in range(1, 4):
        applied.clear()
        with database.session() as session:
            assert fold_metadata(session, until, rule, limit=1) == 1
            assert ingestion._rebuild_metadata(  # pyright: ignore[reportPrivateUsage]
                session, NETWORK, SENDER
            )
            assert facts(session, SENDER)[0] == newest
        # The baseline already includes each folded record, so none is applied twice.
        assert applied == ids[folded:]
