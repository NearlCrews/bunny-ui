"""Supervisor policy with scripted processes and database sessions."""

import base64
import errno
import multiprocessing
import os
import signal
import stat
import time
from collections.abc import Callable, Generator, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from threading import Event
from typing import Any, cast

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.runtime_sources import RuntimeCheck, RuntimeSource
from bunnyui.domain.sources import MqttSettings, SourceError, SourceHealth
from bunnyui.ports.plugins import ConfiguredSourceCollector
from bunnyui.runtime import source_supervisor
from bunnyui.runtime.config import Config
from bunnyui.runtime.source_providers import (
    SourceCollectorContext,
    SourceProvider,
    SourceProviderRegistry,
)
from bunnyui.runtime.source_supervisor import (
    CURRENT_SESSION,
    HEARTBEAT_TIMEOUT,
    LOCK_HOLDER,
    SHUTDOWN_TIMEOUT,
    AdmissionGate,
    Child,
    SourceSupervisor,
    ble_endpoint_lock_key,
    source_process_lock,
)
from bunnyui.storage.database import SCHEMA_REVISION, Database
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui_meshtastic_direct import MANIFEST as DIRECT_MANIFEST
from sqlalchemy.engine import URL
from sqlalchemy.exc import OperationalError

from .test_runtime import SupervisorClock

STARTED = datetime(2026, 12, 23, 12, tzinfo=UTC)
EPOCH = "fictional-epoch"
type SessionId = tuple[int, datetime]


def no_delay() -> None:
    """Let a scripted query answer immediately."""


@dataclass
class FakeProcess:
    """A child whose exit the test controls, with every request in one shared log."""

    name: str
    log: list[str]
    ignores_terminate: bool = False
    ignores_kill: bool = False
    alive: bool = True
    closed: bool = False

    def is_alive(self) -> bool:
        assert not self.closed
        return self.alive

    def terminate(self) -> None:
        self.log.append(f"terminate {self.name}")
        self.alive = self.alive and self.ignores_terminate

    def kill(self) -> None:
        self.log.append(f"kill {self.name}")
        self.alive = self.alive and self.ignores_kill

    def join(self, timeout: float | None = None) -> None:
        assert timeout is not None, "waiting for a child must be bounded"
        self.log.append(f"join {self.name}")

    def close(self) -> None:
        assert not self.alive
        self.closed = True


class FakePipe:
    def __init__(self) -> None:
        self.closed = False

    def poll(self) -> bool:
        assert not self.closed
        return False

    def close(self) -> None:
        self.closed = True


@dataclass
class FakeRepository:
    sources: dict[str, int] = field(default_factory=dict[str, int])
    queued: list[RuntimeCheck] = field(default_factory=list[RuntimeCheck])
    claim_limits: list[int] = field(default_factory=list[int])
    finished: list[tuple[str, str | None]] = field(default_factory=list[tuple[str, str | None]])
    reports: list[tuple[str, SourceHealth]] = field(default_factory=list[tuple[str, SourceHealth]])
    generations: dict[str, int] = field(default_factory=dict[str, int])
    # Runs inside the inventory query, where a slow database would spend time.
    on_inventory: Callable[[], None] = no_delay
    # Runs before a status is accepted, where a lost connection would raise.
    on_health: Callable[[], None] = no_delay

    def epoch(self) -> str:
        return EPOCH

    def inventory(self) -> tuple[tuple[str, int], ...]:
        self.on_inventory()
        return tuple(sorted(self.sources.items()))

    def load(self, source_id: str, revision: int, generation: int | None = None) -> RuntimeSource:
        current = self.generations.get(source_id, 0)
        if self.sources.get(source_id) != revision or generation not in {None, current}:
            raise SourceError("source_superseded", 409)
        return RuntimeSource(
            id=source_id,
            revision=revision,
            generation=current,
            client_id=f"bunny-ui-{source_id}",
            settings=DirectSettings(
                "Fictional radio", "network-1", "tcp", "127.0.0.1", "!11111111", enabled=True
            ),
            credentials=None,
            channels=(),
            epoch=EPOCH,
        )

    def health(self, source: RuntimeSource, health: SourceHealth) -> bool:
        self.on_health()
        self.reports.append((source.id, health))
        return True

    def claim_checks(self, _owner: str, limit: int) -> tuple[RuntimeCheck, ...]:
        self.claim_limits.append(limit)
        claimed, self.queued = self.queued[:limit], self.queued[limit:]
        return tuple(claimed)

    def finish_check(self, check: RuntimeCheck, _owner: str, code: str | None) -> bool:
        self.finished.append((check.id, code))
        return True


class FakeResult:
    def __init__(self, value: object) -> None:
        self.value = value

    def scalar_one(self) -> object:
        return self.value

    def one(self) -> object:
        assert self.value is not None
        return self.value

    def one_or_none(self) -> object:
        return self.value


@dataclass(frozen=True)
class SessionRow:
    pid: int
    backend_start: datetime


class FakePostgres:
    """One advisory lock, whose holder can outlive the client that took it."""

    def __init__(self) -> None:
        self.engine = self
        self.url = URL.create("postgresql+psycopg")
        self.sessions = 0
        self.holder: SessionId | None = None
        self.attempts = 0
        self.revision = SCHEMA_REVISION
        self.current: FakeSession | None = None
        self.lose_lock_reply = False
        # Runs inside each ownership query, before its successful reply.
        self.on_verify: Callable[[], None] = no_delay
        self.responsive = Event()
        self.responsive.set()

    def connect(self) -> FakeSession:
        self.sessions += 1
        self.current = FakeSession(
            self, (100 + self.sessions, STARTED + timedelta(seconds=self.sessions))
        )
        return self.current

    def drop_client(self) -> SessionId:
        """End the client side only. The server keeps the session and its lock."""
        assert self.current is not None and self.holder == self.current.identity
        self.current.lost = True
        return self.current.identity


class FakeSession:
    def __init__(self, server: FakePostgres, identity: SessionId) -> None:
        self.server, self.identity = server, identity
        self.lost = self.invalidated = False

    def execute(self, statement: object, _parameters: object = None) -> FakeResult:
        assert self.server.responsive.wait(10)
        if self.lost:
            self._fail()
        sql = str(statement)
        if statement is CURRENT_SESSION:
            return FakeResult(SessionRow(*self.identity))
        if statement is LOCK_HOLDER:
            holder = self.server.holder
            return FakeResult(SessionRow(*holder) if holder else None)
        if "pg_try_advisory_lock" in sql:
            self.server.attempts += 1
            if self.server.holder is not None:
                return FakeResult(False)
            self.server.holder = self.identity
            if self.server.lose_lock_reply:
                self.server.lose_lock_reply = False
                self._fail()
            return FakeResult(True)
        if "pg_advisory_unlock" in sql:
            assert self.server.holder == self.identity
            self.server.holder = None
            return FakeResult(True)
        if "alembic_version" in sql:
            self.server.on_verify()
            return FakeResult(self.server.revision)
        return FakeResult({"current_schema": "public", "current_database": "fixture"}[sql[7:-2]])

    def _fail(self) -> None:
        self.lost = self.invalidated = True
        raise OperationalError("fixture", {}, Exception("fictional connection loss"))

    def commit(self) -> None:
        if self.lost:
            self._fail()

    def rollback(self) -> None:
        pass

    def invalidate(self) -> None:
        self.invalidated = True

    def close(self) -> None:
        pass


class Harness:
    def __init__(self, directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.server = FakePostgres()
        self.repository = FakeRepository()
        self.log: list[str] = []
        self.started: list[tuple[str, int]] = []
        self.processes: dict[str, FakeProcess] = {}
        self.passive: set[str] = set()
        self.supervisor = SourceSupervisor(
            Config(
                URL.create("postgresql+psycopg"),
                "unused",
                fixture_mode=False,
                runtime_dir=directory,
            ),
            cast(Database, self.server),
        )
        self.supervisor.repository = cast(SourceRuntimeRepository, self.repository)
        monkeypatch.setattr(self.supervisor, "_start", self.start)

    def start(self, source_id: str, revision: int, check: RuntimeCheck | None = None) -> Child:
        name = check.id if check else source_id
        self.started.append((name, revision))
        self.processes[name] = FakeProcess(name, self.log)
        generation = None
        if check is None:
            generation = self.repository.generations.get(source_id, 0) + 1
            self.repository.generations[source_id] = generation
        return Child(
            cast(BaseProcess, self.processes[name]),
            cast(Connection, FakePipe()),
            revision,
            source_supervisor.time.monotonic(),
            check,
            None if check else EPOCH,
            direct=check is None and source_id not in self.passive,
            generation=generation,
        )

    def reconcile(self) -> None:
        self.supervisor.admission.set()
        self.supervisor.reconcile()

    @contextmanager
    def running(self) -> Generator[Future[None]]:
        stop = Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.supervisor.run, stop, poll_seconds=0.01)
            try:
                yield future
            finally:
                stop.set()
                self.server.responsive.set()


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Harness:
    return Harness(tmp_path, monkeypatch)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SupervisorClock:
    result = SupervisorClock()
    monkeypatch.setattr(source_supervisor, "time", result)
    return result


def eventually(predicate: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline, "bounded supervision did not complete"
        time.sleep(0.005)


def silence_third_session(
    supervisor: SourceSupervisor, source_id: str, clock: SupervisorClock
) -> FakeProcess:
    """End two verified sessions by exit, then leave a third one silent but still alive."""

    def reconcile() -> None:
        supervisor.admission.set()
        supervisor.reconcile()

    def verified_session() -> FakeProcess:
        reconcile()
        child = supervisor.children[source_id]
        child.verified_once = True
        return cast(FakeProcess, child.process)

    for _ in range(2):
        verified_session().alive = False
        reconcile()
        clock.advance(5)  # Pass either short transport backoff.
    process = verified_session()
    process.ignores_terminate = True
    clock.advance(HEARTBEAT_TIMEOUT + 1)
    reconcile()
    assert process.alive and source_id in supervisor.stopping
    assert supervisor.direct_flaps[source_id] == 3
    return process


def test_replacement_waits_for_a_confirmed_exit_without_blocking_supervision(
    harness: Harness, clock: SupervisorClock
) -> None:
    supervisor = harness.supervisor
    harness.repository.sources = {"edited": 1, "healthy": 1}
    harness.reconcile()
    healthy = supervisor.children["healthy"]
    edited = harness.processes["edited"]
    edited.ignores_terminate = edited.ignores_kill = True

    harness.repository.sources["edited"] = 2
    for _ in range(3):
        harness.reconcile()
    assert "edited" not in supervisor.children and "edited" in supervisor.stopping
    assert harness.log == ["terminate edited"]

    clock.advance(SHUTDOWN_TIMEOUT)
    for _ in range(3):
        harness.reconcile()
    # Even a kill does not permit a replacement before the exit is confirmed.
    assert harness.log == ["terminate edited", "kill edited"]
    assert harness.started == [("edited", 1), ("healthy", 1)]

    edited.alive = False
    harness.reconcile()
    assert edited.closed and supervisor.stopping == {}
    assert harness.started[2:] == [("edited", 2)]
    assert supervisor.children["healthy"] is healthy
    # A wait here would let the lease that healthy sources depend on expire.
    assert not any(entry.startswith("join") for entry in harness.log)


def test_silent_child_is_retired_and_still_backs_off_after_its_exit(
    harness: Harness, clock: SupervisorClock
) -> None:
    supervisor = harness.supervisor
    harness.repository.sources = {"silent": 1}
    harness.reconcile()
    harness.processes["silent"].ignores_terminate = True
    clock.advance(HEARTBEAT_TIMEOUT + 1)
    harness.reconcile()
    assert harness.log == ["terminate silent"] and supervisor.failures == {"silent": 1}
    harness.processes["silent"].alive = False
    harness.reconcile()
    assert supervisor.stopping == {} and supervisor.children == {}
    clock.advance(2)
    harness.reconcile()
    assert harness.started == [("silent", 1), ("silent", 1)]


def test_stopping_source_keeps_its_process_slot(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(source_supervisor, "MAX_ACTIVE_SOURCES", 2)
    harness.repository.sources = {"a": 1, "b": 1}
    harness.reconcile()
    harness.processes["a"].ignores_terminate = True
    harness.repository.sources = {"b": 1, "c": 1}
    harness.reconcile()
    harness.reconcile()
    assert harness.started == [("a", 1), ("b", 1)]
    harness.processes["a"].alive = False
    harness.reconcile()
    assert harness.started[2:] == [("c", 1)]


def test_stopping_check_keeps_its_slot_and_finishes_once(
    harness: Harness, clock: SupervisorClock
) -> None:
    expires = STARTED + timedelta(minutes=5)
    harness.repository.queued = [
        RuntimeCheck(name, "source", 1, expires) for name in ("first", "second", "third", "fourth")
    ]
    harness.reconcile()
    harness.processes["first"].ignores_terminate = True
    harness.supervisor.checks["second"].heartbeat = clock.monotonic() + 21
    clock.advance(21)
    harness.reconcile()
    harness.reconcile()
    assert harness.repository.finished == [("first", "check_failed")]
    # Two slots are occupied, so no further check may be claimed.
    assert harness.repository.claim_limits == [2]
    harness.processes["first"].alive = False
    harness.reconcile()
    assert harness.repository.claim_limits == [2, 1]
    assert [name for name, _ in harness.started] == ["first", "second", "third"]


def test_exiting_supervisor_signals_every_child_and_reports_an_unconfirmed_exit(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(source_supervisor, "SHUTDOWN_TIMEOUT", 0)
    monkeypatch.setattr(source_supervisor, "KILL_TIMEOUT", 0)
    harness.repository.sources = {"a": 1, "b": 1}
    harness.reconcile()
    stuck = harness.processes["b"]
    stuck.ignores_terminate = stuck.ignores_kill = True
    stop = Event()
    stop.set()
    with pytest.raises(SourceError, match="source_exit_unconfirmed"):
        harness.supervisor.run(stop)
    assert harness.log[:2] == ["terminate a", "terminate b"]
    assert "kill b" in harness.log and "kill a" not in harness.log
    assert harness.supervisor.children == {} and not harness.supervisor.admission.is_set()
    stuck.alive = False
    harness.supervisor.run(stop)
    assert harness.supervisor.stopping == {}


def test_lock_kept_by_our_own_lost_session_is_retried_until_it_is_released(
    harness: Harness,
) -> None:
    server, supervisor = harness.server, harness.supervisor
    harness.passive = {"passive"}
    harness.repository.sources = {"direct": 1, "passive": 1}
    with harness.running() as future:
        eventually(lambda: len(supervisor.children) == 2 and supervisor.admission.is_set())
        passive = supervisor.children["passive"]
        harness.processes["direct"].ignores_terminate = True
        abandoned = server.drop_client()
        attempts = server.attempts
        eventually(lambda: server.attempts >= attempts + 5)
        # No admission is possible while the server still holds the old lock.
        assert not future.done() and not supervisor.admission.is_set()
        assert server.holder == abandoned
        assert harness.log == ["terminate direct"]
        assert supervisor.children == {"passive": passive}

        server.holder = None
        eventually(supervisor.admission.is_set)
        assert server.holder is not None and server.holder != abandoned
        assert supervisor.children["passive"] is passive
        assert harness.started == [("direct", 1), ("passive", 1)]
        harness.processes["direct"].alive = False
        eventually(lambda: len(harness.started) == 3)
        assert harness.started[2] == ("direct", 1)
    future.result(5)
    assert server.holder is None


def test_lock_granted_without_a_reply_is_not_mistaken_for_a_competitor(harness: Harness) -> None:
    server = harness.server
    server.lose_lock_reply = True
    with harness.running() as future:
        eventually(lambda: server.attempts >= 4)
        assert not future.done() and not harness.supervisor.admission.is_set()
        server.holder = None
        eventually(harness.supervisor.admission.is_set)
    future.result(5)


@pytest.mark.parametrize("reused_pid", [False, True])
def test_competing_owner_after_a_lost_session_ends_this_supervisor(
    harness: Harness, reused_pid: bool
) -> None:
    server, supervisor = harness.server, harness.supervisor
    harness.repository.sources = {"direct": 1}
    with harness.running() as future:
        eventually(lambda: "direct" in supervisor.children)
        # Replace the holder first so that no retry can take the lock between them.
        assert server.current is not None
        pid, started = server.current.identity
        server.holder = (pid if reused_pid else 999, started + timedelta(hours=1))
        server.current.lost = True
        with pytest.raises(SourceError) as raised:
            future.result(5)
    assert raised.value.code == "supervisor_ownership_lost"
    assert supervisor.children == {} and not supervisor.admission.is_set()


def test_first_attempt_against_a_running_supervisor_does_not_wait(harness: Harness) -> None:
    harness.server.holder = (999, STARTED)
    with pytest.raises(SourceError) as raised:
        harness.supervisor.run(Event())
    assert raised.value.code == "supervisor_already_running" and raised.value.status == 409
    assert harness.server.attempts == 1 and harness.server.holder == (999, STARTED)
    # The scripted server rejects an unlock from a session that is not the holder.
    assert harness.server.current is not None and harness.server.current.invalidated


def test_unexpected_schema_stops_before_any_work_is_claimed(harness: Harness) -> None:
    harness.server.revision = "future"
    harness.repository.sources = {"direct": 1}
    with pytest.raises(RuntimeError, match="database schema is not ready"):
        harness.supervisor.run(Event())
    assert harness.started == [] and harness.repository.claim_limits == []
    assert not harness.supervisor.admission.is_set() and harness.server.holder is None


def test_schema_change_under_a_running_supervisor_ends_its_sources(harness: Harness) -> None:
    harness.repository.sources = {"direct": 1}
    with harness.running() as future:
        eventually(lambda: "direct" in harness.supervisor.children)
        harness.server.revision = "future"
        with pytest.raises(RuntimeError, match="database schema is not ready"):
            future.result(5)
    assert "terminate direct" in harness.log and harness.supervisor.children == {}
    assert not harness.supervisor.admission.is_set() and harness.server.holder is None


def test_lease_expires_while_the_ownership_query_is_stalled(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(source_supervisor, "ADMISSION_LEASE_SECONDS", 0.3)
    with harness.running() as future:
        eventually(harness.supervisor.admission.is_set)
        harness.server.responsive.clear()
        # The loop is blocked in the query, so only the elapsed lease can do this.
        eventually(lambda: not harness.supervisor.admission.is_set())
        time.sleep(0.05)
        assert not harness.supervisor.admission.is_set() and not future.done()
        harness.server.responsive.set()
        eventually(harness.supervisor.admission.is_set)
    future.result(5)


def test_admission_gate_renewal_is_bounded_by_its_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 100.0
    monkeypatch.setattr(source_supervisor, "lease_now", lambda: now)
    gate = AdmissionGate()
    assert not gate.is_set()
    gate.set()
    now += source_supervisor.ADMISSION_LEASE_SECONDS - 0.01
    assert gate.is_set()
    now += 0.02
    assert not gate.is_set()


def test_renewal_reports_a_lapse_once_and_then_extends_the_lease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 100.0
    monkeypatch.setattr(source_supervisor, "lease_now", lambda: now)
    gate = AdmissionGate()
    assert not gate.renew() and gate.is_set()
    now += source_supervisor.ADMISSION_LEASE_SECONDS - 0.01
    assert gate.renew()
    now += source_supervisor.ADMISSION_LEASE_SECONDS
    assert not gate.renew() and gate.is_set()
    gate.clear()
    assert not gate.is_set() and not gate.renew()


@pytest.mark.parametrize("stalled", [True, False])
def test_only_exits_without_an_admission_lapse_count_as_radio_failures(
    harness: Harness,
    clock: SupervisorClock,
    monkeypatch: pytest.MonkeyPatch,
    stalled: bool,
) -> None:
    supervisor, repository = harness.supervisor, harness.repository
    lease = 100.0
    monkeypatch.setattr(source_supervisor, "lease_now", lambda: lease)
    harness.passive = {"passive"}
    repository.sources = {"direct": 1, "passive": 1}
    stop = Event()
    exits = 0

    def verify() -> None:
        """End one verified radio session during each successful ownership query."""
        nonlocal exits, lease
        child = supervisor.children.get("direct")
        if exits == 3:
            stop.set()
        elif child is None:
            clock.advance(5)  # Pass either short transport backoff.
        else:
            exits += 1
            child.verified_once = True
            harness.processes["direct"].alive = False
            if stalled:
                lease += source_supervisor.ADMISSION_LEASE_SECONDS + 1

    harness.server.on_verify = verify
    supervisor.run(stop, poll_seconds=0.001)

    assert exits == 3 and harness.server.holder is None
    direct_starts = [entry for entry in harness.started if entry[0] == "direct"]
    assert harness.started.count(("passive", 1)) == 1
    if stalled:
        # Every lapse is followed by an immediate replacement.
        assert len(direct_starts) == 4
        assert supervisor.failures == supervisor.direct_flaps == supervisor.retry_at == {}
        assert repository.reports == []
    else:
        assert len(direct_starts) == 3
        assert supervisor.failures == supervisor.direct_flaps == {"direct": 3}
        assert supervisor.retry_at["direct"] - clock.monotonic() > 50
        assert [(source, health.state, health.code) for source, health in repository.reports] == [
            ("direct", "contended", "radio_connection_flapping")
        ]


def test_database_errors_keep_the_contention_status_until_ownership_returns(
    harness: Harness, clock: SupervisorClock
) -> None:
    supervisor, repository = harness.supervisor, harness.repository
    repository.sources = {"direct": 1}
    process = silence_third_session(supervisor, "direct", clock)
    harness.reconcile()
    assert repository.reports == [], "a living child can still replace this status"

    failures = 2

    def lose_connection() -> None:
        nonlocal failures
        if failures:
            failures -= 1
            raise OperationalError("fixture", {}, Exception("fictional connection loss"))

    repository.on_health = lose_connection
    process.alive = False
    with pytest.raises(OperationalError):
        harness.reconcile()
    # The exited child still blocks a replacement, because its status is unpublished.
    assert "direct" in supervisor.stopping and not process.closed

    with harness.running() as future:
        eventually(lambda: supervisor.stopping == {})
    future.result(5)
    # The first ownership session failed too, without ending the supervisor.
    assert failures == 0 and harness.server.sessions >= 2 and process.closed
    ((source, health),) = repository.reports
    assert (source, health.state, health.code, health.transport) == (
        "direct",
        "contended",
        "radio_connection_flapping",
        "tcp",
    )
    assert repository.generations == {"direct": 3}


@pytest.mark.parametrize("owned", [True, False])
def test_exiting_supervisor_reports_contention_only_while_it_has_ownership(
    harness: Harness, clock: SupervisorClock, owned: bool
) -> None:
    supervisor, repository = harness.supervisor, harness.repository
    repository.sources = {"direct": 1}
    process = silence_third_session(supervisor, "direct", clock)
    stop = Event()
    if owned:
        # Stop during the first ownership query, after the lock has been acquired.
        harness.server.on_verify = stop.set
    else:
        stop.set()
    supervisor.run(stop, poll_seconds=0.001)
    assert process.closed and supervisor.stopping == {}
    assert [health.state for _, health in repository.reports] == (["contended"] if owned else [])


def test_lapse_inside_a_pass_retires_only_direct_sources_and_waits_for_their_exit(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    supervisor, repository = harness.supervisor, harness.repository
    lease = 100.0
    monkeypatch.setattr(source_supervisor, "lease_now", lambda: lease)
    harness.passive = {"passive"}
    repository.sources = {"direct": 1, "passive": 1}
    repository.queued = [RuntimeCheck("check", "passive", 1, STARTED + timedelta(minutes=5))]
    harness.reconcile()
    passive, check = supervisor.children["passive"], supervisor.checks["check"]
    supervisor.children["direct"].verified_once = True
    harness.processes["direct"].ignores_terminate = True

    def stall() -> None:
        nonlocal lease
        lease += source_supervisor.ADMISSION_LEASE_SECONDS + 1

    repository.on_inventory = stall
    harness.reconcile()
    repository.on_inventory = no_delay
    assert harness.log == ["terminate direct"]
    assert supervisor.children == {"passive": passive}
    assert supervisor.checks == {"check": check} and repository.finished == []

    # Admission has returned, but the previous direct process has not exited.
    harness.reconcile()
    assert harness.started.count(("direct", 1)) == 1
    harness.processes["direct"].alive = False
    harness.reconcile()
    assert harness.started.count(("direct", 1)) == 2
    assert supervisor.failures == supervisor.direct_flaps == supervisor.retry_at == {}
    assert supervisor.children["passive"] is passive and repository.reports == []


def test_typed_queries_name_the_session_and_the_lock_holder() -> None:
    # The scripted server recognizes these statements by identity, so check that
    # they still ask PostgreSQL for both halves of a session's identity.
    for statement in (CURRENT_SESSION, LOCK_HOLDER):
        sql = str(cast(Any, statement))
        assert "pid" in sql and "backend_start" in sql


def _hold_process_lock(directory: Path, key: str, acquired: Connection) -> None:
    source_process_lock(directory, key)
    acquired.send("locked")
    acquired.close()
    # Keep the lock descriptor open until terminated so SIGKILL tests OS release.
    while True:
        time.sleep(10)


class _FakeSpawnProcess(FakeProcess):
    def __init__(self, name: str, log: list[str]) -> None:
        super().__init__(name, log)
        self.started = False

    def start(self) -> None:
        self.started = True


class FakeSpawnContext:
    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.processes: list[_FakeSpawnProcess] = []

    def Pipe(self, *, duplex: bool = True) -> tuple[FakePipe, FakePipe]:
        assert duplex is False
        return FakePipe(), FakePipe()

    def Process(
        self,
        *,
        target: object,
        args: tuple[object, ...],
        kwargs: Mapping[str, object],
        daemon: bool,
        name: str,
    ) -> _FakeSpawnProcess:
        del target, args, kwargs, daemon
        process = _FakeSpawnProcess(name, self.log)
        self.processes.append(process)
        return process


@dataclass
class _DirectStartRepository:
    configured: Mapping[str, DirectSettings | MqttSettings]
    generations: dict[str, int] = field(default_factory=dict[str, int])
    fail_start_for: set[str] = field(default_factory=set[str])
    health_reports: list[tuple[str, SourceHealth]] = field(
        default_factory=list[tuple[str, SourceHealth]]
    )

    def inventory(self) -> tuple[tuple[str, int], ...]:
        return tuple(
            (source_id, 1)
            for source_id, settings in sorted(self.configured.items())
            if settings.enabled
        )

    def load(self, source_id: str, revision: int, generation: int | None = None) -> RuntimeSource:
        return RuntimeSource(
            id=source_id,
            revision=revision,
            generation=self.generations.get(source_id, 0) if generation is None else generation,
            client_id=f"bunny-ui-{source_id}",
            settings=self.configured[source_id],
            credentials=None,
            channels=(),
            epoch=EPOCH,
        )

    def start_generation(self, source_id: str, revision: int) -> RuntimeSource:
        if source_id in self.fail_start_for:
            raise SourceError("source_superseded", 409)
        generation = self.generations.get(source_id, 0) + 1
        self.generations[source_id] = generation
        return self.load(source_id, revision, generation)

    def health(self, source: RuntimeSource, health: SourceHealth) -> bool:
        self.health_reports.append((source.id, health))
        return True

    def claim_checks(self, _owner: str, _limit: int) -> tuple[RuntimeCheck, ...]:
        return ()


@pytest.mark.parametrize(
    "obstacle",
    ["open_directory", "linked_directory", "file_as_directory", "linked_lock", "open_lock"],
)
def test_unsafe_lock_paths_are_refused_without_being_repaired_or_followed(
    tmp_path: Path, obstacle: str
) -> None:
    directory, target = tmp_path / "locks", tmp_path / "target"
    if obstacle == "open_directory":
        directory.mkdir()
        directory.chmod(0o755)
    elif obstacle == "linked_directory":
        target.mkdir(mode=0o700)
        directory.symlink_to(target)
    elif obstacle == "file_as_directory":
        directory.touch(mode=0o600)
    else:
        os.close(source_process_lock(directory, "fictional"))
        (lock,) = directory.iterdir()
        if obstacle == "linked_lock":
            lock.unlink()
            lock.symlink_to(target)
        else:
            lock.chmod(0o644)
    before = stat.S_IMODE(directory.stat().st_mode)

    with pytest.raises(SourceError) as raised:
        source_process_lock(directory, "fictional")

    assert raised.value.code == "source_lock_unavailable"
    assert stat.S_IMODE(directory.stat().st_mode) == before
    if obstacle == "linked_directory":
        assert list(target.iterdir()) == []
    elif obstacle == "linked_lock":
        assert not target.exists()
    elif obstacle == "open_lock":
        (lock,) = directory.iterdir()
        assert stat.S_IMODE(lock.stat().st_mode) == 0o644


def test_failed_lock_request_closes_its_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[int] = []

    def refuse(descriptor: int, _operation: int) -> None:
        os.fstat(descriptor)
        opened.append(descriptor)
        raise OSError(errno.ENOLCK, "fictional lock exhaustion")

    monkeypatch.setattr(source_supervisor.fcntl, "flock", refuse)
    with pytest.raises(SourceError, match="source_lock_unavailable"):
        source_process_lock(tmp_path / "locks", "fictional")
    assert len(opened) == 1
    with pytest.raises(OSError) as closed:
        os.fstat(opened[0])
    assert closed.value.errno == errno.EBADF


@pytest.mark.parametrize("obstacle", ["open_directory", "linked_lock", "full_disk"])
def test_lock_file_failure_stays_local_to_its_source(
    tmp_path: Path,
    clock: SupervisorClock,
    monkeypatch: pytest.MonkeyPatch,
    obstacle: str,
) -> None:
    passive = MqttSettings("Passive", "network-1", "broker.invalid", ("fictional/#",), enabled=True)
    radio = DirectSettings(
        "BLE", "network-1", "ble", "aa:bb:cc:dd:ee:01", "!11111111", enabled=True
    )
    repository = _DirectStartRepository({"passive": passive})
    server = FakePostgres()
    supervisor = SourceSupervisor(
        Config(server.url, "unused", fixture_mode=False, runtime_dir=tmp_path),
        cast(Database, server),
    )
    supervisor.repository = cast(SourceRuntimeRepository, repository)
    fake_spawn = FakeSpawnContext([])

    def get_fake_context(_method: str) -> FakeSpawnContext:
        return fake_spawn

    monkeypatch.setattr(source_supervisor.multiprocessing, "get_context", get_fake_context)
    supervisor.admission.set()
    supervisor.reconcile()
    healthy = supervisor.children["passive"]

    radio_locks = tmp_path / "radio-locks"
    real_open = os.open
    if obstacle == "open_directory":
        radio_locks.mkdir()
        radio_locks.chmod(0o755)
    elif obstacle == "linked_lock":
        os.close(source_process_lock(radio_locks, ble_endpoint_lock_key(radio.endpoint)))
        (lock,) = radio_locks.iterdir()
        lock.unlink()
        lock.symlink_to(tmp_path / "absent")
    else:

        def full_disk(path: Any, flags: int, mode: int = 0o777, **options: Any) -> int:
            if Path(path).parent == radio_locks:
                raise OSError(errno.ENOSPC, "fictional full disk")
            return real_open(path, flags, mode, **options)

        monkeypatch.setattr(source_supervisor.os, "open", full_disk)

    repository.configured = {"passive": passive, "radio": radio}
    supervisor.admission.set()
    supervisor.reconcile()
    assert supervisor.children == {"passive": healthy} and healthy.process.is_alive()
    assert repository.generations == {"passive": 1} and len(fake_spawn.processes) == 1
    assert supervisor.retry_at["radio"] > clock.monotonic()
    assert [(source, health.code) for source, health in repository.health_reports] == [
        ("radio", "source_lock_unavailable")
    ]
    # The source lock acquired before the refused radio lock was released.
    os.close(source_process_lock(tmp_path / "locks", "radio"))

    # Correcting the path is enough for the next attempt to start.
    if obstacle == "open_directory":
        radio_locks.chmod(0o700)
    elif obstacle == "linked_lock":
        for lock in tuple(radio_locks.iterdir()):
            lock.unlink()
    else:
        monkeypatch.setattr(source_supervisor.os, "open", real_open)
    clock.advance(5.1)
    supervisor.admission.set()
    supervisor.reconcile()
    assert supervisor.children["passive"] is healthy and "radio" in supervisor.children
    assert repository.generations == {"passive": 1, "radio": 1} and supervisor.blocked == {}


def test_legacy_duplicate_endpoint_reports_a_rate_limited_lock_refusal(
    tmp_path: Path, clock: SupervisorClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = _DirectStartRepository(
        {
            "ble-a": DirectSettings(
                "BLE A", "network-1", "ble", "aa:bb:cc:dd:ee:01", "!11111111", enabled=True
            ),
            "ble-b": DirectSettings(
                "BLE B", "network-1", "ble", "AA:BB:CC:DD:EE:01", "!22222222", enabled=True
            ),
        }
    )
    server = FakePostgres()
    supervisor = SourceSupervisor(
        Config(server.url, "unused", fixture_mode=False, runtime_dir=tmp_path),
        cast(Database, server),
    )
    supervisor.repository = cast(SourceRuntimeRepository, repository)
    fake_spawn = FakeSpawnContext([])

    def get_fake_context(_method: str) -> FakeSpawnContext:
        return fake_spawn

    monkeypatch.setattr(source_supervisor.multiprocessing, "get_context", get_fake_context)

    counts: list[int] = []
    for _ in range(7):
        supervisor.admission.set()
        supervisor.reconcile()
        counts.append(len(repository.health_reports))
        assert list(supervisor.children) == ["ble-a"]
        clock.advance(5.1)
        supervisor.children["ble-a"].heartbeat = clock.monotonic()
    # Attempts continue every five seconds. The seventh is past the refresh interval.
    assert counts == [1, 1, 1, 1, 1, 1, 2]
    assert repository.generations == {"ble-a": 1}
    for source_id, health in repository.health_reports:
        assert source_id == "ble-b"
        assert (health.state, health.code) == ("failed", "source_lock_unavailable")


def test_ble_endpoint_flock_blocks_cross_case_closes_preflight_fds_and_releases_on_sigkill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = _DirectStartRepository(
        {
            "ble-a": DirectSettings(
                "BLE A", "network-1", "ble", "aa:bb:cc:dd:ee:01", "!11111111", enabled=True
            ),
            "ble-b": DirectSettings(
                "BLE B", "network-1", "ble", "AA:BB:CC:DD:EE:01", "!22222222", enabled=True
            ),
            "ble-other": DirectSettings(
                "BLE Other", "network-1", "ble", "aa:bb:cc:dd:ee:02", "!33333333", enabled=True
            ),
        }
    )
    server = FakePostgres()
    supervisor = SourceSupervisor(
        Config(server.url, "unused", fixture_mode=False, runtime_dir=tmp_path),
        cast(Database, server),
    )
    supervisor.repository = cast(SourceRuntimeRepository, repository)

    context = multiprocessing.get_context("spawn")
    read, write = context.Pipe(duplex=False)
    holder = context.Process(
        target=_hold_process_lock,
        args=(tmp_path / "radio-locks", ble_endpoint_lock_key("aa:bb:cc:dd:ee:01"), write),
    )
    try:
        holder.start()
        write.close()
        assert read.poll(10) and read.recv() == "locked"

        with pytest.raises(SourceError) as blocked:
            supervisor._start("ble-b", 1)  # pyright: ignore[reportPrivateUsage]
        assert blocked.value.code == "source_lock_unavailable"
        assert repository.generations == {}

        # Preflight locks acquired before the BLE lock failed must be closed.
        for directory, key in (
            (tmp_path / "locks", "ble-b"),
            (tmp_path / "radio-locks", "!22222222"),
        ):
            descriptor = source_process_lock(directory, key)
            os.close(descriptor)

        # A failure during start_generation must close all three preflight locks.
        repository.fail_start_for.add("ble-other")
        with pytest.raises(SourceError) as superseded:
            supervisor._start("ble-other", 1)  # pyright: ignore[reportPrivateUsage]
        assert superseded.value.code == "source_superseded"
        for directory, key in (
            (tmp_path / "locks", "ble-other"),
            (tmp_path / "radio-locks", "!33333333"),
            (tmp_path / "radio-locks", ble_endpoint_lock_key("aa:bb:cc:dd:ee:02")),
        ):
            descriptor = source_process_lock(directory, key)
            os.close(descriptor)

        pid = holder.pid
        assert pid is not None
        os.kill(pid, signal.SIGKILL)
        holder.join(5)
        assert holder.exitcode == -signal.SIGKILL
    finally:
        if holder.is_alive():
            holder.kill()
            holder.join(5)
        read.close()
        write.close()

    fake_spawn = FakeSpawnContext([])

    def get_fake_context(_method: str) -> FakeSpawnContext:
        return fake_spawn

    monkeypatch.setattr(source_supervisor.multiprocessing, "get_context", get_fake_context)
    child = supervisor._start("ble-b", 1)  # pyright: ignore[reportPrivateUsage]
    assert repository.generations == {"ble-b": 1}
    assert child.radio_locks == ("!22222222", "ble:AA:BB:CC:DD:EE:01")
    assert len(fake_spawn.processes) == 1 and fake_spawn.processes[0].started


def test_same_supervisor_reconcile_blocks_same_ble_endpoint_without_consuming_generation(
    tmp_path: Path, clock: SupervisorClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = _DirectStartRepository(
        {
            "ble-a": DirectSettings(
                "BLE A", "network-1", "ble", "aa:bb:cc:dd:ee:01", "!11111111", enabled=True
            ),
            "ble-b": DirectSettings(
                "BLE B", "network-1", "ble", "AA:BB:CC:DD:EE:01", "!22222222", enabled=True
            ),
        }
    )
    server = FakePostgres()
    supervisor = SourceSupervisor(
        Config(server.url, "unused", fixture_mode=False, runtime_dir=tmp_path),
        cast(Database, server),
    )
    supervisor.repository = cast(SourceRuntimeRepository, repository)
    fake_spawn = FakeSpawnContext([])

    def get_fake_context(_method: str) -> FakeSpawnContext:
        return fake_spawn

    monkeypatch.setattr(source_supervisor.multiprocessing, "get_context", get_fake_context)

    supervisor.admission.set()
    supervisor.reconcile()
    assert list(supervisor.children) == ["ble-a"]
    assert repository.generations == {"ble-a": 1}
    assert "ble-b" in supervisor.retry_at

    clock.advance(5.1)
    supervisor.admission.set()
    supervisor.reconcile()
    assert list(supervisor.children) == ["ble-a"]
    assert repository.generations == {"ble-a": 1}

    # While ble-a is retiring and still alive, ble-b still cannot start.
    process_a = fake_spawn.processes[0]
    process_a.ignores_terminate = True
    repository.configured = {
        **repository.configured,
        "ble-a": DirectSettings(
            "BLE A", "network-1", "ble", "aa:bb:cc:dd:ee:01", "!11111111", enabled=False
        ),
    }
    supervisor.admission.set()
    supervisor.reconcile()
    assert "ble-a" in supervisor.stopping and "ble-b" not in supervisor.children
    clock.advance(5.1)
    supervisor.admission.set()
    supervisor.reconcile()
    assert "ble-a" in supervisor.stopping and repository.generations == {"ble-a": 1}

    process_a.alive = False
    clock.advance(5.1)
    supervisor.admission.set()
    supervisor.reconcile()
    assert supervisor.stopping == {}
    assert list(supervisor.children) == ["ble-b"]
    assert repository.generations == {"ble-a": 1, "ble-b": 1}


def test_child_ble_endpoint_lock_and_existing_node_id_lock_remain_enforced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = _DirectStartRepository(
        {
            "ble-b": DirectSettings(
                "BLE B", "network-1", "ble", "AA:BB:CC:DD:EE:01", "!22222222", enabled=True
            ),
            "tcp-a": DirectSettings(
                "TCP A", "network-1", "tcp", "127.0.0.1", "!44444444", enabled=True
            ),
        },
        generations={"ble-b": 1},
    )
    factory_calls = 0

    def forbid_collector(_context: SourceCollectorContext) -> ConfiguredSourceCollector:
        nonlocal factory_calls
        factory_calls += 1
        raise AssertionError("blocked child must not create a collector")

    registry = SourceProviderRegistry(
        (
            SourceProvider(
                kind="direct",
                manifest=DIRECT_MANIFEST,
                settings_type=DirectSettings,
                collector_factory=forbid_collector,
                validate_connection=None,
            ),
        )
    )

    class _FakeDatabase:
        def __init__(self, _url: URL, *, schema: str = "public") -> None:
            self.schema = schema

        def dispose(self) -> None:
            return None

    observation_key = tmp_path / "observation-key"
    observation_key.write_text(base64.b64encode(b"s" * 32).decode("ascii"))
    observation_key.chmod(0o600)
    server = FakePostgres()
    config = Config(
        server.url,
        "unused",
        fixture_mode=False,
        runtime_dir=tmp_path,
        observation_fingerprint_key_file=observation_key,
    )

    context = multiprocessing.get_context("spawn")
    lock_read, lock_write = context.Pipe(duplex=False)
    ble_holder = context.Process(
        target=_hold_process_lock,
        args=(tmp_path / "radio-locks", ble_endpoint_lock_key("aa:bb:cc:dd:ee:01"), lock_write),
    )
    child_read, child_write = context.Pipe(duplex=False)
    previous_signals = {
        signum: signal.getsignal(signum) for signum in (signal.SIGTERM, signal.SIGINT)
    }
    try:
        ble_holder.start()
        lock_write.close()
        assert lock_read.poll(10) and lock_read.recv() == "locked"

        def get_repository(_database: object) -> _DirectStartRepository:
            return repository

        with monkeypatch.context() as scoped:
            scoped.setattr(source_supervisor, "Database", _FakeDatabase)
            scoped.setattr(source_supervisor, "SourceRuntimeRepository", get_repository)
            gate = AdmissionGate()
            gate.set()
            source_supervisor._child(  # pyright: ignore[reportPrivateUsage]
                config,
                server.url,
                "public",
                "ble-b",
                1,
                1,
                child_write,
                gate,
                providers=registry,
            )

        assert factory_calls == 0
        assert child_read.poll(0.1) and child_read.recv() == ("failed", "source_failed")
        assert len(repository.health_reports) == 1
        assert repository.health_reports[0][0] == "ble-b"
        assert repository.health_reports[0][1].code == "source_lock_unavailable"

        # Earlier locks acquired by the blocked child must be released on failure.
        for directory, key in (
            (tmp_path / "locks", "ble-b"),
            (tmp_path / "radio-locks", "!22222222"),
        ):
            descriptor = source_process_lock(directory, key)
            os.close(descriptor)
    finally:
        for signum, handler in previous_signals.items():
            signal.signal(signum, handler)
        if ble_holder.is_alive():
            ble_holder.kill()
            ble_holder.join(5)
        lock_read.close()
        lock_write.close()
        child_read.close()
        child_write.close()

    # Existing expected_node_id locking remains enforced for non-BLE transports.
    supervisor = SourceSupervisor(config, cast(Database, server))
    supervisor.repository = cast(SourceRuntimeRepository, repository)
    node_read, node_write = context.Pipe(duplex=False)
    node_holder = context.Process(
        target=_hold_process_lock,
        args=(tmp_path / "radio-locks", "!44444444", node_write),
    )
    try:
        node_holder.start()
        node_write.close()
        assert node_read.poll(10) and node_read.recv() == "locked"

        with pytest.raises(SourceError) as blocked:
            supervisor._start("tcp-a", 1)  # pyright: ignore[reportPrivateUsage]
        assert blocked.value.code == "source_lock_unavailable"
        assert repository.generations.get("tcp-a", 0) == 0

        pid = node_holder.pid
        assert pid is not None
        os.kill(pid, signal.SIGKILL)
        node_holder.join(5)
        assert node_holder.exitcode == -signal.SIGKILL
    finally:
        if node_holder.is_alive():
            node_holder.kill()
            node_holder.join(5)
        node_read.close()
        node_write.close()

    fake_spawn = FakeSpawnContext([])

    def get_fake_context(_method: str) -> FakeSpawnContext:
        return fake_spawn

    monkeypatch.setattr(source_supervisor.multiprocessing, "get_context", get_fake_context)
    tcp_child = supervisor._start("tcp-a", 1)  # pyright: ignore[reportPrivateUsage]
    assert repository.generations["tcp-a"] == 1
    assert tcp_child.radio_locks == ("!44444444", "tcp:127.0.0.1:4403")
