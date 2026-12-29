"""Each prune batch keeps every row that a later record, retry, or query still needs."""

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from bunnyui.domain.ingestion import TelemetryValue
from bunnyui.domain.observation_codec import encode_observation
from bunnyui.domain.observations import utc_now
from bunnyui.domain.rollups import BlockedReason, MaintenanceBlocked
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import (
    PacketKeyRow,
    PositionCandidateRow,
    WorkQuarantineRow,
)
from bunnyui.storage.models import CommittedWork
from bunnyui.storage.position_projection import positions_as_of
from bunnyui.storage.retention import (
    PruneCategory,
    PruneResult,
    prune,
    stored_receipt_matches,
)
from bunnyui.storage.source_tables import (
    RequestRow,
    SourceConfigurationRow,
    SourceCoverageRow,
    SourceGenerationRow,
)
from sqlalchemy import select, text

from backend.tests.data.test_cache_ordering import (
    AWAY,
    HOME,
    MESHCORE,
    MESHTASTIC,
    Radio,
    history,
    position_as_of,
    references,
)
from backend.tests.data.test_cache_ordering import at as minute
from backend.tests.data.test_cache_ordering import store as admit
from backend.tests.mqtt.test_ingestion import apply, delivery, observation, seed
from backend.tests.retention.support import (
    DAY,
    NODE,
    SOURCE,
    at,
    coverage,
    loss,
    release_request,
    set_floors,
    store,
    store_node,
)

pytestmark = pytest.mark.integration


def run(database: Database, category: PruneCategory, now: datetime, limit: int = 1000) -> int:
    with database.session() as session:
        result = prune(session, category, now, release_request, limit=limit)
    assert result == PruneResult(category, result.removed, result.removed == limit)
    return result.removed


def ids(database: Database, column: Any) -> set[Any]:
    with database.session() as session:
        return set(session.scalars(select(column)))


def stored_receipts(database: Database) -> dict[str, bool]:
    """Report which receipts still hold their payload."""
    with database.session() as session:
        rows = session.execute(
            text("SELECT receipt_id, payload IS NOT NULL, payload_digest FROM ingestion_receipt")
        ).all()
    assert all(present or digest is not None for _, present, digest in rows)
    return {id: present for id, present, _ in rows}


@pytest.mark.parametrize(
    "category",
    [
        PruneCategory.CACHE_REFERENCES,
        PruneCategory.RECEIPT_PAYLOADS,
        PruneCategory.PACKET_KEYS,
    ],
)
def test_pruning_waits_for_the_guarantee_that_it_depends_on(
    database: Database, category: PruneCategory
) -> None:
    repository = seed(database)
    for minutes in (0, 10, 20):
        admit(database, repository, MESHTASTIC, minutes, HOME)
    before = references(database), stored_receipts(database)
    with pytest.raises(MaintenanceBlocked) as blocked:
        run(database, category, utc_now() + timedelta(days=9))
    assert blocked.value.reason is BlockedReason.LATE_FENCE_INACTIVE
    assert (references(database), stored_receipts(database)) == before


@pytest.mark.parametrize(
    "radio", [pytest.param(MESHTASTIC, id="meshtastic"), pytest.param(MESHCORE, id="meshcore")]
)
def test_compacted_references_still_suppress_repeats_and_restore_changes(
    database: Database, radio: Radio
) -> None:
    repository = radio.seed(database)
    for minutes, sample in ((0, HOME), (10, HOME), (20, AWAY), (30, AWAY), (50, AWAY)):
        admit(database, repository, radio, minutes, sample)
    stored = history(database)
    set_floors(database, late_floor=minute(40), settled_floor=minute(40))
    now = utc_now() + timedelta(days=9)
    # Small batches stop in the middle of one radio's references, which must stay correct.
    assert [run(database, PruneCategory.CACHE_REFERENCES, now, limit=2) for _ in range(3)] == [
        2,
        1,
        0,
    ]
    # The newest settled change stays, and so does the repeat that is not settled yet.
    assert references(database) == [(20, True), (50, False)]
    assert history(database) == stored

    assert run(database, PruneCategory.RECEIPT_PAYLOADS, now) == 4
    assert stored_receipts(database) == {
        "minute-0": False,
        "minute-10": False,
        "minute-20": False,
        "minute-30": False,
        # An admissible late change can still restore this one.
        "minute-50": True,
    }
    admit(database, repository, radio, 60, AWAY)
    assert history(database) == stored
    admit(database, repository, radio, 45, HOME)
    assert [minutes for minutes, _ in history(database)] == [0, 20, 45, 50]
    assert position_as_of(database, radio, 46) == (HOME.latitude, minute(45))
    assert position_as_of(database, radio, 61) == (AWAY.latitude, minute(50))


def test_a_repeat_with_an_unexpected_value_is_never_compacted(database: Database) -> None:
    repository = seed(database)
    for minutes in (0, 10):
        admit(database, repository, MESHTASTIC, minutes, HOME)
    with database.session() as session:
        session.execute(
            text("UPDATE cached_receipt SET value_digest = 'other' WHERE NOT in_history")
        )
    set_floors(database, late_floor=minute(40), settled_floor=minute(40))
    now = utc_now() + timedelta(days=9)
    assert run(database, PruneCategory.CACHE_REFERENCES, now) == 0
    assert run(database, PruneCategory.RECEIPT_PAYLOADS, now) == 1
    assert stored_receipts(database) == {"minute-0": False, "minute-10": True}


def test_a_compacted_receipt_still_recognizes_its_exact_retry(database: Database) -> None:
    repository = seed(database)
    # JSONB returns this value in another number form than Python submitted.
    data = replace(observation(), telemetry=(TelemetryValue("uptime", 1e20, "s"),))
    same = encode_observation(data)
    changed = encode_observation(replace(data, hop_limit=2))
    id = str(apply(database, repository, delivery("compacted", data))["receipt_id"])

    def matches() -> tuple[bool, bool, bool]:
        with database.session() as session:
            return (
                stored_receipt_matches(session, id, same),
                stored_receipt_matches(session, id, changed),
                stored_receipt_matches(session, "absent", same),
            )

    assert matches() == (True, False, False)
    set_floors(database, late_floor=minute(40), settled_floor=minute(40))
    # The receipt finished too recently, so a retry can still arrive.
    assert run(database, PruneCategory.RECEIPT_PAYLOADS, utc_now()) == 0
    assert run(database, PruneCategory.RECEIPT_PAYLOADS, utc_now() + timedelta(days=9)) == 1
    assert stored_receipts(database) == {"compacted": False}
    assert matches() == (True, False, False)


def test_position_checkpoints_keep_the_fix_that_they_name(database: Database) -> None:
    fine, dropped, before, after = (UUID(int=index) for index in (1, 2, 3, 4))

    def candidate(id: UUID, days: int, effective: UUID, bits: int) -> PositionCandidateRow:
        received_at = DAY + timedelta(days=days)
        return PositionCandidateRow(
            id=id,
            effective_id=effective,
            node_id=NODE,
            fallback=False,
            received_at=received_at,
            observed_at=received_at,
            fix_time=None,
            longitude=-83.5,
            latitude=42.5,
            precision_bits=bits,
            origin="position_packet",
            ingest_class="live",
            age_unknown=False,
        )

    with database.session() as session:
        store_node(session)
        session.add_all(
            [
                candidate(fine, 0, fine, 32),
                candidate(dropped, 1, fine, 13),
                candidate(before, 2, fine, 13),
                candidate(after, 4, fine, 13),
            ]
        )
    floor = DAY + timedelta(days=3)
    cutoffs = [floor, floor + timedelta(hours=1), DAY + timedelta(days=5)]

    def answers() -> list[set[str]]:
        with database.session() as session:
            return [{item.id for item in positions_as_of(session, at, 10)} for at in cutoffs]

    expected = answers()
    assert run(database, PruneCategory.POSITIONS, floor) == 0
    set_floors(database, detail_floor=floor)
    assert run(database, PruneCategory.POSITIONS, floor) == 1
    assert ids(database, PositionCandidateRow.id) == {fine, before, after}
    assert answers() == expected
    # Once nothing names the fix, it expires like any other superseded report.
    with database.session() as session:
        session.execute(
            text("UPDATE position_candidate SET effective_id = id WHERE received_at > :at"),
            {"at": DAY},
        )
    assert run(database, PruneCategory.POSITIONS, floor) == 1
    assert ids(database, PositionCandidateRow.id) == {before, after}


def test_coverage_keeps_the_row_that_the_timeline_continues_from(database: Database) -> None:
    store(
        database,
        coverage("old", at(1), at(2), "connected"),
        coverage("latest", at(2), at(3), "gap"),
        loss("old-loss", at(1), at(2), 1),
        # It crosses the floor, so part of it is still queryable.
        loss("crossing", at(4), at(6), 1),
    )
    set_floors(database, detail_floor=at(5))
    assert run(database, PruneCategory.COVERAGE, at(9)) == 2
    assert ids(database, SourceCoverageRow.id) == {"latest", "crossing"}


def test_only_superseded_generations_from_expired_days_are_removed(database: Database) -> None:
    seed(database)
    with database.session() as session:
        for generation, day in ((4, 0), (5, 1), (6, 2)):
            session.add(
                SourceGenerationRow(
                    source_id=SOURCE,
                    generation=generation,
                    network_id="fictional-network",
                    revision=1,
                    started_at=DAY + timedelta(days=day),
                )
            )
    # Generation 7 started after this floor, so generation 6 still explains queryable detail.
    set_floors(database, detail_floor=DAY + timedelta(days=3))
    assert run(database, PruneCategory.SOURCE_GENERATIONS, DAY) == 2
    assert ids(database, SourceGenerationRow.generation) == {6, 7}
    with database.session() as session:
        source = session.get(SourceConfigurationRow, SOURCE)
        assert source is not None and source.generation == 7


def test_finished_work_expires_only_where_another_record_keeps_its_identity(
    database: Database,
) -> None:
    repository = seed(database)
    observed = delivery("observed", observation())
    apply(database, repository, observed)
    now = utc_now()
    finished = now + timedelta(days=9)
    with database.session() as session:
        for kind, processed in (
            ("mqtt.source.health", now),
            ("mqtt.source.health", None),
            ("messages.changed", now),
            ("messages.changed", None),
            ("mqtt.source.gap", now),
            ("mqtt.source.changed", now),
            ("node.watch", now),
            ("fixture.load", now),
        ):
            session.add(
                CommittedWork(
                    id=uuid4(),
                    idempotency_key=f"{kind}:{processed}",
                    kind=kind,
                    payload={},
                    created_at=now,
                    processed_at=processed,
                )
            )
    assert run(database, PruneCategory.FINISHED_WORK, now) == 0
    assert run(database, PruneCategory.FINISHED_WORK, finished) == 3
    with database.session() as session:
        left = session.execute(select(CommittedWork.kind, CommittedWork.processed_at)).all()
    assert {(kind, processed is None) for kind, processed in left} == {
        ("mqtt.source.health", True),
        ("messages.changed", True),
        ("mqtt.source.gap", False),
        ("mqtt.source.changed", False),
        ("node.watch", False),
        ("fixture.load", False),
    }
    # The receipt still makes a retry a duplicate, although its work is gone.
    assert repository.append(observed).duplicate


def test_quarantine_expires_with_its_work_and_receipt(database: Database) -> None:
    repository = seed(database)
    now = utc_now()
    old, recent = now - timedelta(days=91), now - timedelta(days=89)
    admitted = {
        name: UUID(repository.append(delivery(name, observation())).work_id)
        for name in ("old", "recent")
    }
    fixture = uuid4()
    with database.session() as session:
        session.execute(
            text("UPDATE ingestion_receipt SET projected_at = :at, drop_reason = 'fictional'"),
            {"at": old},
        )
        session.execute(text("UPDATE committed_work SET processed_at = :at"), {"at": old})
        session.add(
            CommittedWork(
                id=fixture,
                idempotency_key="fixture:kept",
                kind="fixture.load",
                payload={},
                created_at=old,
                processed_at=old,
            )
        )
        for id, kind, quarantined_at in (
            (admitted["old"], "mqtt.observation", old),
            (admitted["recent"], "mqtt.observation", recent),
            (fixture, "fixture.load", old),
        ):
            session.add(
                WorkQuarantineRow(
                    work_id=id,
                    kind=kind,
                    source_id=None,
                    reason="fictional",
                    quarantined_at=quarantined_at,
                )
            )
    # Ordinary pruning leaves quarantined work and its receipt together.
    assert run(database, PruneCategory.FINISHED_WORK, now) == 0
    set_floors(database, settled_floor=now, detail_floor=now)
    assert run(database, PruneCategory.RECEIPT_PAYLOADS, now) == 0
    assert run(database, PruneCategory.RECEIPTS, now) == 0
    assert run(database, PruneCategory.QUARANTINE, now) == 1
    kept = {admitted["recent"], fixture}
    assert ids(database, WorkQuarantineRow.work_id) == kept
    assert ids(database, CommittedWork.id) == kept
    assert stored_receipts(database) == {"recent": True}


def test_expired_requests_wait_for_their_own_work(database: Database) -> None:
    now = utc_now()
    with database.session() as session:
        for name, age, processed in (
            ("finished", 25, now),
            ("pending", 25, None),
            ("recent", 23, now),
        ):
            session.add(
                RequestRow(
                    id=name,
                    fingerprint="fictional",
                    result={},
                    created_at=now - timedelta(hours=age),
                )
            )
            session.add(
                CommittedWork(
                    id=uuid4(),
                    idempotency_key=f"{name}:projection",
                    kind="node.position.override",
                    payload={},
                    created_at=now,
                    processed_at=processed,
                )
            )
    assert run(database, PruneCategory.SOURCE_REQUESTS, now) == 1
    assert ids(database, RequestRow.id) == {"pending", "recent"}
    # The work's own facts stay. Only its key becomes reusable.
    keys = ids(database, CommittedWork.idempotency_key)
    assert len(keys) == 3 and "finished:projection" not in keys


def test_packet_keys_expire_after_their_window(database: Database) -> None:
    with database.session() as session:
        for name, expires_at in (("old", at(1)), ("current", at(9))):
            session.add(
                PacketKeyRow(
                    id=name,
                    network_id="fictional-network",
                    native_sender=1,
                    packet_id=42,
                    first_received_at=expires_at - timedelta(days=1),
                    expires_at=expires_at,
                    fingerprints=[],
                )
            )
    set_floors(database, settled_floor=at(5))
    assert run(database, PruneCategory.PACKET_KEYS, at(5)) == 1
    assert ids(database, PacketKeyRow.id) == {"current"}


@pytest.mark.parametrize("limit", [0, 1001])
def test_a_batch_is_always_bounded(database: Database, limit: int) -> None:
    with pytest.raises(ValueError), database.session() as session:
        prune(session, PruneCategory.QUARANTINE, utc_now(), release_request, limit=limit)
