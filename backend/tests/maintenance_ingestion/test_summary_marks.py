"""Every projected change marks each summary that it can alter, in the same transaction."""

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.ingestion import TelemetryValue
from bunnyui.domain.observations import utc_now
from bunnyui.domain.rollups import Grain, RollupFamily
from bunnyui.domain.workspace import PacketRecord, ReceptionRecord, ReplayBatch
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_projection import install_fixture_evidence, sync_packet_evidence
from bunnyui.storage.ingest_tables import LogicalPacketRow, ObservationHistoryRow
from bunnyui.storage.models import CommittedWork, RuntimeState
from bunnyui.storage.quarantine import quarantine_work
from bunnyui.storage.source_projection import project_source_work
from bunnyui.storage.source_tables import SourceHealthRow
from sqlalchemy import func, select, text

from backend.tests.maintenance_ingestion.support import HOUR, hour_at, outdated, summarize
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, observation, seed
from backend.tests.mqtt.test_storage_evidence import SENDER, measured, opaque
from backend.tests.retention.support import totals

pytestmark = pytest.mark.integration
BEFORE, AFTER = NOW - timedelta(minutes=2), NOW + timedelta(minutes=2)


def test_a_late_copy_marks_the_unchanged_reception_of_its_retyped_packet(
    database: Database,
) -> None:
    repository = seed(database)
    # Relayed copies supply no signal sample, so no link can cause the marks.
    apply(database, repository, delivery("opaque", replace(opaque(AFTER), hop_limit=2)))
    assert outdated(database) == {NOW}
    assert outdated(database, Grain.DAILY) == {NOW.replace(hour=0)}
    summarize(database)
    assert outdated(database) == set()
    # Only the packet's type changes for the first copy. Its reception stays the same.
    decoded = replace(observation(BEFORE), hop_limit=2)
    apply(database, repository, delivery("decoded", decoded, delayed=True))
    assert outdated(database) == {NOW - HOUR, NOW}
    summarize(database)
    types = totals(database, RollupFamily.PACKETS, hour_at(NOW), scope="network_type")
    assert {key[-1] for key in types} == {"text_message"}


def test_an_earlier_report_moves_the_telemetry_sample_across_the_hour(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, delivery("second", measured(SENDER, AFTER, 60)))
    summarize(database)
    assert len(totals(database, RollupFamily.TELEMETRY, hour_at(NOW))) == 1
    first = replace(measured(SENDER, BEFORE, 60), telemetry=(TelemetryValue("voltage", 3.8, "V"),))
    apply(database, repository, delivery("first", first, delayed=True))
    assert outdated(database) == {NOW - HOUR, NOW}
    summarize(database)
    assert totals(database, RollupFamily.TELEMETRY, hour_at(NOW)) == {}
    (sample,) = totals(database, RollupFamily.TELEMETRY, hour_at(BEFORE)).values()
    assert (sample["samples"], sample["value_sum"]) == (1, 3.8)


def test_a_split_marks_both_packets_and_a_repeated_sync_marks_nothing(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, delivery("moved", opaque(NOW + timedelta(minutes=8))))
    apply(database, repository, delivery("kept", observation(AFTER)))
    summarize(database)
    apply(database, repository, delivery("late", observation(BEFORE - timedelta(minutes=2))))
    assert outdated(database) == {NOW - HOUR, NOW}
    summarize(database)
    with database.session() as session:
        sync_packet_evidence(session, session.scalars(select(LogicalPacketRow.id)).all())
    assert outdated(database) == set()


def test_fixture_evidence_marks_no_summary(database: Database) -> None:
    packet = PacketRecord("p", "meshtastic", "n", "node", None, 1, "text_message", "Fictional")
    reception = ReceptionRecord(
        "r", "p", "s", None, NOW, "mqtt", "live", "decoded", "none", False, None, None, "x", True
    )
    with database.session() as session:
        install_fixture_evidence(session, ReplayBatch((packet,), (reception,)))
    assert outdated(database) == set()


def test_projection_needs_no_summary_table(database: Database) -> None:
    repository = seed(database)
    with database.session() as session:
        session.execute(text("DROP TABLE rollup_bucket CASCADE"))
    assert apply(database, repository, delivery("early", observation()))["status"] == "projected"


def work(kind: str, payload: dict[str, Any], at: datetime = NOW) -> CommittedWork:
    return CommittedWork(
        id=uuid4(),
        idempotency_key=f"test:{uuid4()}",
        kind=kind,
        payload=payload,
        created_at=at,
        processed_at=None,
    )


def gap(database: Database, since: datetime, until: datetime) -> CommittedWork:
    with database.session() as session:
        epoch = session.scalars(select(RuntimeState.epoch)).one()
    return work(
        "mqtt.source.gap",
        {
            "restore_epoch": str(epoch),
            "source_id": "fictional-source",
            "gap_id": str(uuid4()),
            "since": since.isoformat(),
            "until": until.isoformat(),
            "reason": "spool_limit",
            "count": 4,
        },
    )


def test_a_recorded_gap_marks_every_hour_that_it_overlaps(database: Database) -> None:
    seed(database)
    item = gap(database, BEFORE, NOW + 2 * HOUR + timedelta(minutes=1))
    with database.session() as session:
        assert project_source_work(session, item) is not None
    assert outdated(database) == {NOW + index * HOUR for index in (-1, 0, 1, 2)}


def test_a_gap_that_ends_before_it_starts_is_refused(database: Database) -> None:
    seed(database)
    item = gap(database, NOW, NOW - HOUR)
    with pytest.raises(ValueError, match="cannot end before"), database.session() as session:
        project_source_work(session, item)
    assert outdated(database) == set()


def test_projecting_a_loss_first_does_not_hide_a_queued_health_report(database: Database) -> None:
    seed(database)
    item = gap(database, BEFORE, NOW)
    with database.session() as session:
        assert project_source_work(session, item) is not None
    healthy = work(
        "mqtt.source.health",
        {
            "source_id": "fictional-source",
            "revision": 1,
            "generation": 7,
            "occurred_at": AFTER.isoformat(),
            "health": {"state": "subscribed"},
        },
        AFTER,
    )
    with database.session() as session:
        project_source_work(session, healthy)
        health = session.get(SourceHealthRow, "fictional-source")
        assert health is not None
        assert health.payload["state"] == "subscribed"
        assert health.payload["_recorded_loss"] == 4


def test_health_reports_mark_the_time_since_the_previous_one(database: Database) -> None:
    seed(database)

    def changed(at: datetime) -> None:
        item = work("mqtt.source.changed", {"source_id": "fictional-source"}, at)
        with database.session() as session:
            project_source_work(session, item)

    changed(NOW)
    assert outdated(database) == {NOW}
    summarize(database)
    # The missing heartbeat is a gap from the last report until this one.
    changed(NOW + 2 * HOUR)
    assert outdated(database) == {NOW, NOW + HOUR, NOW + 2 * HOUR}


@pytest.mark.parametrize("year", [1, 1999, 2026, 9999])
def test_quarantine_marks_its_loss_and_accepts_every_calendar_year(
    database: Database, year: int
) -> None:
    repository = seed(database)
    at = NOW.replace(year=year, month=12, day=30)
    admitted = repository.append(delivery("bad", observation(at), delayed=True))
    with database.session() as session:
        item = session.scalars(select(CommittedWork)).one()
        assert str(item.id) == admitted.work_id
        quarantine_work(session, item, "invalid_work_payload")
        item.processed_at = utc_now()
    assert (at in outdated(database)) == (year >= 2000)
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(ObservationHistoryRow)) == 0
