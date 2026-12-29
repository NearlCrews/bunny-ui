"""Storage policy changes are revisioned, retryable for 24 hours, audited, and announced."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.domain.retention import StoragePolicy
from bunnyui.domain.sources import SourceError
from bunnyui.storage.database import Database
from bunnyui.storage.disk_usage import StorageProbe, record_probe
from bunnyui.storage.history import PostgresHistoryRepository
from bunnyui.storage.models import CommittedWork
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui.storage.source_tables import RequestRow
from sqlalchemy import select, update

from backend.tests.history_api.support import (
    ORIGIN,
    Harness,
    audits,
    expect_problem,
    restore_epoch,
)

pytestmark = pytest.mark.integration
GIBIBYTE = 1024**3


def save(
    harness: Harness,
    key: str,
    *,
    revision: int = 1,
    limit: int = 50 * GIBIBYTE,
    headers: dict[str, str] | None = None,
) -> Any:
    return harness.client.patch(
        "/api/v1/storage/policy",
        headers={"Idempotency-Key": key, **(headers or {"Origin": ORIGIN})},
        json={"revision": revision, "limit_bytes": limit, "minimum_free_bytes": GIBIBYTE},
    )


def policy_work(database: Database) -> list[CommittedWork]:
    with database.session() as session:
        return list(
            session.scalars(
                select(CommittedWork)
                .where(CommittedWork.kind == "storage.policy.changed")
                .order_by(CommittedWork.created_at)
            )
        )


def age_requests(database: Database, age: timedelta) -> None:
    with database.session() as session:
        session.execute(update(RequestRow).values(created_at=utc_now() - age))


def test_a_retry_repeats_the_first_answer_and_one_change_is_announced(harness: Harness) -> None:
    database, key = harness.database, str(uuid4())
    observations = PostgresObservationRepository(database)
    before = observations.read_snapshot().cursor
    saved = save(harness, key)
    assert saved.status_code == 200, saved.text
    assert saved.json() == {
        "revision": 2,
        "limit_bytes": 50 * GIBIBYTE,
        "minimum_free_bytes": GIBIBYTE,
        "detail_days": 90,
    }
    # The repeated request still names revision 1, and is not a conflict.
    assert save(harness, key).json() == saved.json()
    expect_problem(save(harness, key, limit=60 * GIBIBYTE), 409, "idempotency_conflict")
    expect_problem(save(harness, key, revision=2), 409, "idempotency_conflict")
    expect_problem(save(harness, str(uuid4())), 409, "revision_conflict")
    assert harness.read("/storage/policy") == saved.json()
    # Neither a retry nor a refused change leaves a trace of its own.
    assert len(policy_work(database)) == 1
    ((actor, target, result),) = audits(database, "storage.policy.update")
    assert actor.startswith("session:") and (target, result) == ("storage", "saved")
    with Projector(database) as projector:
        assert [projector.run_once() for _ in range(2)] == [1, 0]
    batch = observations.read_events(before, frozenset({"observe:read"}))
    assert [(event.kind, event.payload) for event in batch.events] == [
        ("storage.policy.changed", {"revision": 2})
    ]


def test_a_new_limit_applies_at_once_to_the_last_measurement(harness: Harness) -> None:
    with harness.database.session() as session:
        record_probe(session, StorageProbe(utc_now(), 18 * GIBIBYTE, GIBIBYTE // 2, 90 * GIBIBYTE))
    assert harness.read("/storage/status")["pressure"]["stage"] == "detail_limited"
    assert save(harness, str(uuid4())).status_code == 200
    assert harness.read("/storage/status")["pressure"]["stage"] == "normal"


def test_a_request_key_belongs_to_one_actor(harness: Harness) -> None:
    key = str(uuid4())
    assert save(harness, key).json()["revision"] == 2
    administrator = harness.credential("admin")
    # The same key from another client is another request, not a retry or a conflict.
    other = save(harness, key, revision=2, limit=60 * GIBIBYTE, headers=administrator)
    assert other.status_code == 200 and other.json()["revision"] == 3
    entries = audits(harness.database, "storage.policy.update")
    assert [actor.split(":")[0] for actor, *_ in entries] == ["session", "credential"]


def test_a_request_key_is_kept_for_24_hours_and_while_its_work_is_pending(
    harness: Harness,
) -> None:
    database, key = harness.database, str(uuid4())
    first = save(harness, key).json()
    age_requests(database, timedelta(hours=25))
    # The change was not projected yet, so releasing its key could announce it twice.
    assert save(harness, key).json() == first
    expect_problem(save(harness, key, revision=2), 409, "idempotency_conflict")
    with Projector(database) as projector:
        assert projector.run_once() == 1
    age_requests(database, timedelta(hours=23, minutes=59))
    assert save(harness, key).json() == first
    age_requests(database, timedelta(hours=24, seconds=1))
    # An expired key is a new request, so its old revision no longer matches.
    expect_problem(save(harness, key), 409, "revision_conflict")
    renewed = save(harness, key, revision=2, limit=60 * GIBIBYTE)
    assert renewed.status_code == 200 and renewed.json()["revision"] == 3
    old, new = policy_work(database)
    assert (old.payload, new.payload) == ({"revision": 2}, {"revision": 3})
    assert old.idempotency_key == f"expired:{old.id}" and new.processed_at is None


def test_a_restore_does_not_turn_a_retry_into_a_second_change(harness: Harness) -> None:
    key = str(uuid4())
    first = save(harness, key).json()
    restore_epoch(harness.database)
    assert save(harness, key).json() == first
    assert harness.read("/storage/policy")["revision"] == 2
    assert len(policy_work(harness.database)) == 1


def test_concurrent_changes_have_one_winner(database: Database) -> None:
    repository = PostgresHistoryRepository(database)

    def submit(request: tuple[str, int]) -> int | str:
        key, revision = request
        try:
            saved = repository.save_storage_policy(
                StoragePolicy(50 * GIBIBYTE, 0), revision, "session:synthetic", key
            )
        except SourceError as error:
            return error.code
        return saved.revision

    with ThreadPoolExecutor(max_workers=6) as pool:
        assert list(pool.map(submit, [("same", 1)] * 6)) == [2] * 6
        distinct = list(pool.map(submit, [(f"key-{index}", 2) for index in range(6)]))
    assert sorted(map(str, distinct)) == ["3", *["revision_conflict"] * 5]
    assert len(policy_work(database)) == len(audits(database, "storage.policy.update")) == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"limit_bytes": 0},
        {"limit_bytes": 2**63},
        {"limit_bytes": True},
        {"limit_bytes": "1000"},
        {"limit_bytes": 1000.0},
        {"minimum_free_bytes": -1},
        {"revision": 0},
        {"detail_days": 30},
    ],
)
def test_an_invalid_policy_changes_nothing(harness: Harness, changes: dict[str, object]) -> None:
    body = {"revision": 1, "limit_bytes": 1000, "minimum_free_bytes": 0, **changes}
    response = harness.client.patch(
        "/api/v1/storage/policy",
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json=body,
    )
    expect_problem(response, 422, "invalid_request")
    assert harness.read("/storage/policy")["revision"] == 1


def test_status_reports_unknown_measurements_instead_of_zero(harness: Harness) -> None:
    def measure(database_bytes: int | None, wal: int | None, free: int | None) -> dict[str, Any]:
        with harness.database.session() as session:
            record_probe(session, StorageProbe(utc_now(), database_bytes, wal, free))
        return harness.read("/storage/status")

    status = harness.read("/storage/status")
    assert status["pressure"]["stage"] == "unknown" and status["usage"] is None
    assert status["maintenance_state"] == "not_started"
    assert status["detail_floor"] is None and status["summary_final_until"] is None
    assert status["policy"] == harness.read("/storage/policy")

    measured = measure(18 * GIBIBYTE, GIBIBYTE // 2, 100 * GIBIBYTE)
    assert measured["pressure"]["stage"] == "detail_limited"
    assert measured["pressure"]["retain_detail"] and not measured["pressure"]["retain_raw"]
    assert measured["usage"]["database_bytes"] == 18 * GIBIBYTE
    # A failed free-space probe keeps the known sizes, and does not repeat the old value.
    partial = measure(18 * GIBIBYTE, GIBIBYTE // 2, None)
    assert partial["usage"]["free_bytes"] is None
    assert partial["pressure"]["free_space_known"] is False
    # Without one of the sizes, their sum is unknown, but the restriction stays.
    lost = measure(18 * GIBIBYTE, None, 100 * GIBIBYTE)
    assert lost["usage"] is None and lost["pressure"]["stage"] == "detail_limited"


@pytest.mark.integration
def test_measured_growth_and_runway_share_recent_daily_samples(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from bunnyui.domain.retention import StoragePolicy
    from bunnyui.storage import history
    from bunnyui.storage.disk_usage import StorageProbe, record_probe, save_policy

    from backend.tests.retention.support import DAY

    with harness.database.session() as session:
        save_policy(session, StoragePolicy(1000, 100), 1)
        record_probe(session, StorageProbe(DAY, 100, 0, 500))
        record_probe(session, StorageProbe(DAY + timedelta(days=4), 200, 0, 500))
    monkeypatch.setattr(history, "utc_now", lambda: DAY + timedelta(days=4))
    status = harness.read("/storage/status")
    assert status["growth_bytes_per_day"] == 25
    assert status["projected_days_remaining"] == 32
    monkeypatch.setattr(history, "utc_now", lambda: DAY + timedelta(days=30))
    status = harness.read("/storage/status")
    assert status["growth_bytes_per_day"] is status["projected_days_remaining"] is None
