"""Local source processes fenced by a PostgreSQL singleton and private locks.

The first host implementation admits five active sources and two validation
processes. These are resource bounds, not a measured capacity guarantee. Sources
beyond the active bound remain visible with capacity_wait status. A child must
exit, and its local exclusive lock must be available, before generation advances.

Healthy sources depend on a short lease that only the supervision loop renews.
The loop therefore never waits for a child to exit. A stopping child keeps its slot
and blocks its own replacement until a later pass confirms that it is gone.
"""

import asyncio
import base64
import fcntl
import hashlib
import multiprocessing
import os
import signal
import stat
import time
from contextlib import suppress
from ctypes import c_double
from dataclasses import dataclass, replace
from datetime import datetime
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from threading import Event
from time import monotonic as lease_now
from typing import cast
from uuid import NAMESPACE_URL, uuid4, uuid5

from bunnyui.domain.radio_runtime import ble_endpoint_lock_key as ble_endpoint_lock_key
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import SourceError, SourceHealth
from bunnyui.runtime.config import (
    Config,
    ConfigError,
    load_observation_fingerprinter,
    read_secret_file,
)
from bunnyui.runtime.source_providers import (
    SourceCollectorContext,
    SourceProviderRegistry,
    default_source_providers,
)
from bunnyui.runtime.spool import ObservationSpool, SpoolError, private_directory
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.security.secrets import HpkeSecretOpener, MappingPrivateKeys
from bunnyui.storage.database import SCHEMA_REVISION, Database
from bunnyui.storage.source_runtime import RuntimeCheck, SourceRuntimeRepository
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.engine import Connection as DatabaseConnection
from sqlalchemy.exc import SQLAlchemyError

HEARTBEAT_TIMEOUT = 25.0
SHUTDOWN_TIMEOUT = 12.0
KILL_TIMEOUT = 3.0
MAX_ACTIVE_SOURCES = 5
MAX_ACTIVE_CHECKS = 2
STABLE_SUBSCRIBED_SECONDS = 30.0
WAITING_REFRESH_SECONDS = 30.0
ADMISSION_LEASE_SECONDS = 5.0
GAP_FLUSH_SECONDS = 1.0

# A backend PID can be reused, so its start time completes the identity.
CURRENT_SESSION = text(
    "SELECT pid, backend_start FROM pg_stat_activity WHERE pid = pg_backend_pid()"
)
# PostgreSQL splits a bigint advisory key across classid and objid.
LOCK_HOLDER = text(
    "SELECT held.pid, session.backend_start FROM pg_locks AS held "
    "LEFT JOIN pg_stat_activity AS session ON session.pid = held.pid "
    "WHERE held.locktype = 'advisory' AND held.granted AND held.objsubid = 1 "
    "AND held.database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
    "AND ((CAST(held.classid AS bigint) << 32) | CAST(held.objid AS bigint)) = :key"
)


class AdmissionGate:
    """One supervisor renews a monotonic lease; children only read it.

    No interprocess lock can remain held when a child is forcibly terminated.
    Expiry suspends work even while the parent's database call is stalled.
    PostgreSQL still enforces transaction ownership.
    """

    def __init__(self) -> None:
        self._value = cast(c_double, multiprocessing.get_context("spawn").RawValue("d", 0))

    def set(self) -> None:
        self._value.value = lease_now() + ADMISSION_LEASE_SECONDS

    def renew(self) -> bool:
        """Extend the lease, and return whether it had remained valid until now.

        The clock is read after the write, so an expiry that a child could have
        observed is never reported as an uninterrupted lease.
        """
        previous = self._value.value
        self.set()
        return lease_now() < previous

    def clear(self) -> None:
        self._value.value = 0

    def is_set(self) -> bool:
        return lease_now() < self._value.value


def secret_opener(config: Config) -> HpkeSecretOpener:
    keys = (
        {
            config.master_key_id: base64.b64decode(
                read_secret_file(config.master_private_key_file), validate=True
            )
        }
        if config.master_private_key_file
        else {}
    )
    return HpkeSecretOpener(MappingPrivateKeys(keys))


def observation_fingerprinter(config: Config) -> HmacObservationFingerprinter:
    """Configured collection never starts without its shared private key."""
    try:
        return load_observation_fingerprinter(
            config.observation_fingerprint_key_file, config.observation_fingerprint_key_id
        )
    except ConfigError:
        raise SourceError("observation_fingerprint_key_unavailable") from None


def radio_lock_keys(
    source: RuntimeSource, providers: SourceProviderRegistry | None = None
) -> tuple[str, ...]:
    """Name the locks that fence one source's radio, as its registered provider declares."""
    registry = default_source_providers() if providers is None else providers
    binding = registry.radio_binding(source)
    return binding.lock_keys if binding is not None else ()


def source_process_lock(directory: Path, source_id: str) -> int:
    descriptor: int | None = None
    try:
        private_directory(directory)
        name = uuid5(NAMESPACE_URL, "hoptrellis.source:" + source_id).hex + ".lock"
        descriptor = os.open(
            directory / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600
        )
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise SourceError("source_lock_unavailable")
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except SpoolError, OSError, SourceError:
        if descriptor is not None:
            os.close(descriptor)
        raise SourceError("source_lock_unavailable") from None
    return descriptor


def send_heartbeat(pipe: Connection, state: str, *, serves_apps: bool = False) -> None:
    """A busy supervisor cannot make passive collection wait on a full pipe."""
    with suppress(BlockingIOError):
        pipe.send(("serving" if serves_apps else "heartbeat", state))


def _child(
    config: Config,
    url: URL,
    schema: str,
    source_id: str,
    revision: int,
    generation: int | None,
    pipe: Connection,
    admission: AdmissionGate,
    *,
    providers: SourceProviderRegistry | None = None,
) -> None:
    """Spawn entry: never print exceptions, secrets, endpoints, or payloads."""
    database = Database(url, schema=schema)
    collector_started = False
    try:
        runtime_dir = config.runtime_dir
        if generation is not None and runtime_dir is None:
            raise SourceError("runtime_storage_unavailable")
        source = SourceRuntimeRepository(database).load(source_id, revision, generation)
        opener = secret_opener(config)
        registry = default_source_providers() if providers is None else providers

        async def session() -> None:
            nonlocal collector_started
            stop = asyncio.Event()
            loop = asyncio.get_running_loop()
            for signum in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(signum, stop.set)
            if generation is None:
                code = await registry.validate_connection(source, opener, stop)
                pipe.send(("check", code))
            else:
                assert runtime_dir is not None
                fingerprinter = observation_fingerprinter(config)
                spool = ObservationSpool(runtime_dir / "spool", epoch=source.epoch)
                collector = registry.create_collector(
                    SourceCollectorContext(
                        config=config,
                        database=database,
                        source=source,
                        opener=opener,
                        spool=spool,
                        admission_allowed=admission.is_set,
                        fingerprinter=fingerprinter,
                    )
                )
                collector_started = True
                os.set_blocking(pipe.fileno(), False)
                await collector.run(
                    stop,
                    lambda: send_heartbeat(
                        pipe, collector.transport_state, serves_apps=collector.serves_apps
                    ),
                )

        if generation is not None:
            assert runtime_dir is not None
            # Keep these descriptors open through interpreter shutdown. Only the
            # operating system releasing them at process exit proves that another
            # supervisor can safely start a replacement after ownership changes.
            acquired: list[int] = []
            try:
                acquired.append(source_process_lock(runtime_dir / "locks", source_id))
                for key in radio_lock_keys(source, registry):
                    acquired.append(source_process_lock(runtime_dir / "radio-locks", key))
            except BaseException:
                for descriptor in reversed(acquired):
                    os.close(descriptor)
                raise
        asyncio.run(session())
    except Exception as error:
        code = error.code if isinstance(error, SourceError) else "source_failed"
        # The parent observes exit and bounded, finite status. Upstream exception
        # strings may contain credentials or database connection details.
        with suppress(OSError):
            pipe.send(("failed", "source_failed"))
        if generation is not None and not collector_started and admission.is_set():
            with suppress(Exception):
                repository = SourceRuntimeRepository(database)
                repository.health(
                    repository.load(source_id, revision, generation),
                    SourceHealth(
                        state="failed", code=code, note="Source process could not continue."
                    ),
                )
    finally:
        database.dispose()
        pipe.close()


@dataclass
class Child:
    process: BaseProcess
    pipe: Connection
    revision: int
    heartbeat: float
    check: RuntimeCheck | None = None
    epoch: str | None = None
    subscribed_since: float | None = None
    # Owns a physical radio, whichever protocol that radio speaks.
    direct: bool = False
    verified_once: bool = False
    # Apps receive packets through this child, also while the database is unavailable.
    serving: bool = False
    kill_at: float = float("inf")
    # Every lock key of its radio. A replacement must not share one while this child lives.
    radio_locks: tuple[str, ...] = ()
    generation: int | None = None
    # Published only after a confirmed exit, so the child's last report cannot replace it.
    final_health: SourceHealth | None = None


class SourceSupervisor:
    def __init__(
        self,
        config: Config,
        database: Database,
        providers: SourceProviderRegistry | None = None,
    ) -> None:
        self.config, self.database = config, database
        # Every child receives this registry, so both sides apply one provider policy.
        self.providers = default_source_providers() if providers is None else providers
        self.repository = SourceRuntimeRepository(database)
        self.owner = "collector-" + uuid4().hex
        self.children: dict[str, Child] = {}
        self.checks: dict[str, Child] = {}
        self.stopping: dict[str, Child] = {}
        self.stopping_checks: dict[str, Child] = {}
        self.retry_at: dict[str, float] = {}
        self.failures: dict[str, int] = {}
        self.direct_flaps: dict[str, int] = {}
        self.schema = "public"
        self.backend_pid: int | None = None
        self.acquired_before = False
        self.lock_sessions: set[tuple[int, datetime]] = set()
        # Revision and time of the last report, for capacity waits and refused locks.
        self.waiting: dict[str, tuple[int, float]] = {}
        self.blocked: dict[str, tuple[int, float]] = {}
        self.admission = AdmissionGate()

    def _start(self, source_id: str, revision: int, check: RuntimeCheck | None = None) -> Child:
        if check is None and self.config.runtime_dir is None:
            raise SourceError("runtime_storage_unavailable")
        generation = None
        epoch = None
        direct = False
        radio_locks: tuple[str, ...] = ()
        name = "bunny-ui-source-check"
        if check is None:
            assert self.config.runtime_dir is not None
            descriptors: list[int] = []
            try:
                descriptors.append(
                    source_process_lock(self.config.runtime_dir / "locks", source_id)
                )
                source = self.repository.load(source_id, revision)
                name = self.providers.provider_for(source).process_name
                binding = self.providers.radio_binding(source)
                if binding is not None:
                    direct, radio_locks = True, binding.lock_keys
                # A child takes its file locks only after it has started, so they cannot
                # yet fence a child that was launched or retired moments ago.
                if any(
                    not set(radio_locks).isdisjoint(child.radio_locks) and child.process.is_alive()
                    for child in (*self.children.values(), *self.stopping.values())
                ):
                    raise SourceError("source_lock_unavailable")
                for key in radio_locks:
                    descriptors.append(
                        source_process_lock(self.config.runtime_dir / "radio-locks", key)
                    )
                launch = self.repository.start_generation(source_id, revision)
                generation, epoch = launch.generation, launch.epoch
            finally:
                for descriptor in reversed(descriptors):
                    os.close(descriptor)
        context = multiprocessing.get_context("spawn")
        read, write = context.Pipe(duplex=False)
        process = context.Process(
            target=_child,
            args=(
                self.config,
                self.database.engine.url,
                self.schema,
                source_id,
                revision,
                generation,
                write,
                self.admission,
            ),
            kwargs={"providers": self.providers},
            daemon=True,
            name=name,
        )
        try:
            process.start()
        except Exception:
            read.close()
            write.close()
            raise SourceError("source_start_failed") from None
        write.close()
        return Child(
            process,
            read,
            revision,
            time.monotonic(),
            check,
            epoch,
            direct=direct,
            radio_locks=radio_locks,
            generation=generation,
        )

    @staticmethod
    def _retire(active: dict[str, Child], stopping: dict[str, Child], id: str) -> None:
        """Ask one child to exit without waiting for it."""
        child = active.pop(id)
        if child.process.is_alive():
            child.process.terminate()
        child.kill_at = time.monotonic() + SHUTDOWN_TIMEOUT
        stopping[id] = child

    def _report_final(self, source_id: str, child: Child) -> None:
        """Publish an exited child's final status, unless its launch was superseded.

        A database error leaves the status pending. Its child then still blocks a
        replacement until a pass under recovered ownership publishes the status.
        """
        if child.final_health is not None and child.generation is not None:
            with suppress(SourceError):
                source = self.repository.load(source_id, child.revision, child.generation)
                binding = self.providers.radio_binding(source)
                # A restore can repeat a revision and generation, but not an epoch.
                if source.epoch == child.epoch and binding is not None:
                    self.repository.health(
                        source, replace(child.final_health, transport=binding.transport)
                    )
        child.final_health = None

    def _reap(self, *, report: bool) -> None:
        """Release confirmed exits, and kill a child that has outlived its deadline.

        Without permission to report, an exited child with a final status is kept.
        """
        for stopping in (self.stopping, self.stopping_checks):
            for id, child in tuple(stopping.items()):
                if not child.process.is_alive():
                    if child.final_health is not None:
                        if not report:
                            continue
                        self._report_final(id, child)
                    child.pipe.close()
                    child.process.close()
                    del stopping[id]
                elif time.monotonic() >= child.kill_at:
                    child.process.kill()
                    child.kill_at = float("inf")

    def _messages(self, child: Child, *, allow_database: bool = True) -> None:
        while child.pipe.poll():
            try:
                kind, code = child.pipe.recv()
            except EOFError:
                break
            if kind in {"heartbeat", "serving"}:
                child.serving = kind == "serving"
                if code == "connected":
                    child.verified_once = True
                child.heartbeat = time.monotonic()
                child.subscribed_since = (
                    (child.subscribed_since or child.heartbeat)
                    if code in {"subscribed", "connected"}
                    else None
                )
            elif kind == "check" and child.check is not None and allow_database:
                self.repository.finish_check(child.check, self.owner, code)

    def _fence_direct(self, *, keep_serving: bool = False) -> None:
        """Retire radio owners after an admission lapse, without a radio penalty.

        Passive sources and checks do not stop on a lapse, so they are left alone. A child
        that serves apps ends its own writes on the lapse, and can keep forwarding while no
        database exists. Recovered ownership always replaces it.
        """
        for source_id, child in tuple(self.children.items()):
            if child.direct and not (keep_serving and child.serving):
                self._retire(self.children, self.stopping, source_id)

    def _report_waiting(
        self,
        reported: dict[str, tuple[int, float]],
        source_id: str,
        revision: int,
        now: float,
        health: SourceHealth,
    ) -> None:
        """Report why a source has no process, at most once per refresh interval."""
        previous = reported.get(source_id)
        if (
            previous is None
            or previous[0] != revision
            or now - previous[1] >= WAITING_REFRESH_SECONDS
        ):
            try:
                if self.repository.health(self.repository.load(source_id, revision), health):
                    reported[source_id] = (revision, now)
            except SourceError:
                return

    def reconcile(self) -> None:
        if not self.admission.is_set():
            return
        configured = dict(self.repository.inventory()) if not self.config.fixture_mode else {}
        admitted = dict(tuple(configured.items())[:MAX_ACTIVE_SOURCES])
        now = time.monotonic()
        for source_id, child in tuple(self.children.items()):
            self._messages(child)
            exited = not child.process.is_alive()
            # Read the lease after the exit. A lease that is still valid proves that
            # an observed exit was not a response to losing admission.
            if not self.admission.is_set():
                self._fence_direct()
                return
            if (
                child.subscribed_since is not None
                and now - child.subscribed_since >= STABLE_SUBSCRIBED_SECONDS
            ):
                self.failures.pop(source_id, None)
                self.direct_flaps.pop(source_id, None)
            if (
                admitted.get(source_id) != child.revision
                or exited
                or now - child.heartbeat > HEARTBEAT_TIMEOUT
            ):
                self._retire(self.children, self.stopping, source_id)
                if admitted.get(source_id) != child.revision:
                    self.failures.pop(source_id, None)
                    self.direct_flaps.pop(source_id, None)
                    self.retry_at.pop(source_id, None)
                else:
                    self.failures[source_id] = min(6, self.failures.get(source_id, 0) + 1)
                    self.retry_at[source_id] = now + min(60, 2 ** self.failures[source_id])
                    if child.direct and child.verified_once:
                        self.direct_flaps[source_id] = self.direct_flaps.get(source_id, 0) + 1
                        if self.direct_flaps[source_id] >= 3:
                            self.retry_at[source_id] = now + 60
                            child.final_health = SourceHealth(
                                state="contended",
                                code="radio_connection_flapping",
                                note=(
                                    "Another client or gateway failure may cause "
                                    "repeated session closures; retrying after backoff."
                                ),
                                reconnects=self.failures[source_id],
                            )
        self._reap(report=self.admission.is_set())
        for source_id, revision in configured.items():
            if not self.admission.is_set():
                return
            if source_id not in admitted:
                self._report_waiting(
                    self.waiting,
                    source_id,
                    revision,
                    now,
                    SourceHealth(state="capacity_wait", note="Waiting for a source process slot."),
                )
                continue
            if (
                source_id not in self.children
                and source_id not in self.stopping
                and len(self.children) + len(self.stopping) < MAX_ACTIVE_SOURCES
                and now >= self.retry_at.get(source_id, 0)
            ):
                try:
                    self.children[source_id] = self._start(source_id, revision)
                except SourceError as error:
                    self.retry_at[source_id] = now + 5
                    if error.code == "source_lock_unavailable":
                        # A failed state does not expire into a missing heartbeat.
                        self._report_waiting(
                            self.blocked,
                            source_id,
                            revision,
                            now,
                            SourceHealth(
                                state="failed",
                                code=error.code,
                                note=(
                                    "Exclusive source or radio lock is unavailable; "
                                    "waiting to retry."
                                ),
                            ),
                        )
        for check_id, child in tuple(self.checks.items()):
            self._messages(child)
            if not child.process.is_alive() or now - child.heartbeat > 20:
                if child.check is not None:
                    self.repository.finish_check(child.check, self.owner, "check_failed")
                self._retire(self.checks, self.stopping_checks, check_id)
        self._reap(report=self.admission.is_set())
        self.waiting = {
            id: entry
            for id, entry in self.waiting.items()
            if id in configured and id not in admitted
        }
        self.blocked = {
            id: entry
            for id, entry in self.blocked.items()
            if id in admitted and id not in self.children
        }
        if not self.admission.is_set():
            return
        available = MAX_ACTIVE_CHECKS - len(self.checks) - len(self.stopping_checks)
        if available > 0:
            for check in self.repository.claim_checks(self.owner, available):
                try:
                    self.checks[check.id] = self._start(check.source_id, check.revision, check)
                except SourceError:
                    self.repository.finish_check(check, self.owner, "check_failed")
        self._flush_gaps()

    def _flush_gaps(self) -> None:
        if self.config.runtime_dir is None or not (self.config.runtime_dir / "spool").exists():
            return
        try:
            spool = ObservationSpool(
                self.config.runtime_dir / "spool", epoch=self.repository.epoch()
            )
            deadline = lease_now() + GAP_FLUSH_SECONDS
            for gap in spool.gaps():
                # The next renewal retires direct children if the lease ended here.
                if lease_now() >= deadline or not self.admission.is_set():
                    break
                try:
                    if self.repository.submit_gap(gap):
                        spool.acknowledge_gap(gap["gap_id"])
                except SourceError:
                    continue
        except SpoolError:
            return

    def _stop_all(self, *, report: bool) -> None:
        """Wait for every child. Only a supervisor that is itself exiting may block.

        Without ownership, no later pass can publish a final status, so none is kept.
        """
        for source_id in tuple(self.children):
            self._retire(self.children, self.stopping, source_id)
        for check_id in tuple(self.checks):
            self._retire(self.checks, self.stopping_checks, check_id)
        children = (*self.stopping.values(), *self.stopping_checks.values())
        deadline = time.monotonic() + SHUTDOWN_TIMEOUT
        for child in children:
            child.process.join(max(0, deadline - time.monotonic()))
        for child in children:
            if child.process.is_alive():
                child.process.kill()
        deadline = time.monotonic() + KILL_TIMEOUT
        for child in children:
            child.process.join(max(0, deadline - time.monotonic()))
            if not report:
                child.final_health = None
        self._reap(report=report)
        if self.stopping or self.stopping_checks:
            raise SourceError("source_exit_unconfirmed")

    def _lock_key(self, connection: DatabaseConnection) -> int:
        self.schema = connection.execute(text("SELECT current_schema()")).scalar_one()
        scope = connection.execute(text("SELECT current_database()")).scalar_one()
        digest = hashlib.sha256(f"hoptrellis.mqtt:{scope}:{self.schema}".encode()).digest()
        return int.from_bytes(digest[:8], "big", signed=True)

    def _acquire(self, connection: DatabaseConnection, key: int) -> bool:
        """Take the singleton lock, or return False while our own lost session holds it.

        PostgreSQL can keep a dropped client's session, and its lock, until the
        server notices. Waiting for exactly that session cannot create two owners.
        Any other holder is a competing supervisor, so this one must exit.
        """
        current = connection.execute(CURRENT_SESSION).one()
        connection.commit()
        session: tuple[int, datetime] = (current.pid, current.backend_start)
        # Remember it before asking. A lost reply can leave it holding the lock.
        self.lock_sessions.add(session)
        if connection.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}).scalar_one():
            connection.commit()
            self.lock_sessions = {session}
            self.backend_pid = session[0]
            self.acquired_before = True
            return True
        self.lock_sessions.discard(session)
        holder = connection.execute(LOCK_HOLDER, {"key": key}).one_or_none()
        connection.commit()
        if holder is not None and (holder.pid, holder.backend_start) not in self.lock_sessions:
            raise SourceError(
                "supervisor_ownership_lost"
                if self.acquired_before
                else "supervisor_already_running",
                409,
            )
        return False

    @staticmethod
    def _verify_ownership(connection: DatabaseConnection) -> None:
        """Prove that the lock session is alive and its schema is the expected one."""
        revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        connection.commit()
        if revision != SCHEMA_REVISION:
            raise RuntimeError("database schema is not ready")

    def run(self, stop: Event, *, poll_seconds: float = 1.0) -> None:
        if not 0 < poll_seconds <= 10:
            raise ValueError("invalid supervisor polling interval")
        self.acquired_before = False
        try:
            while not stop.is_set():
                connection = None
                key = 0
                owned = False
                try:
                    connection = self.database.engine.connect()
                    key = self._lock_key(connection)
                    owned = self._acquire(connection, key)
                    if owned:
                        self._verify_ownership(connection)
                        epoch = self.repository.epoch()
                        for source_id, child in tuple(self.children.items()):
                            if child.epoch != epoch:
                                self._retire(self.children, self.stopping, source_id)
                                self.retry_at.pop(source_id, None)
                                self.failures.pop(source_id, None)
                        while not stop.is_set():
                            # Never reuse a lost ownership session. Suspend every
                            # admission until a fresh lock has been acquired.
                            self._verify_ownership(connection)
                            if not self.admission.renew():
                                # A slow query succeeded after the lease ended. Its
                                # direct children stop themselves, without radio fault.
                                self._fence_direct()
                            self.reconcile()
                            stop.wait(min(poll_seconds, ADMISSION_LEASE_SECONDS / 3))
                        # During an orderly stop, let sources commit their final
                        # stopped health while this ownership session is still held.
                        self._stop_all(report=True)
                except SQLAlchemyError:
                    # Reconnect without waiting, so that passive sources can admit
                    # again as soon as ownership returns.
                    self._fence_direct(keep_serving=True)
                    for check_id in tuple(self.checks):
                        self._retire(self.checks, self.stopping_checks, check_id)
                finally:
                    # Admission must never outlast the session that proves ownership.
                    self.admission.clear()
                    if connection is not None:
                        try:
                            if not owned:
                                # A failed attempt can still have taken the lock, so
                                # its session must never return to the pool.
                                connection.invalidate()
                            elif not connection.invalidated:
                                connection.rollback()
                                connection.execute(
                                    text("SELECT pg_advisory_unlock(:key)"), {"key": key}
                                )
                                connection.commit()
                        except SQLAlchemyError:
                            connection.invalidate()
                        connection.close()
                if not stop.is_set():
                    # Existing passive sources retain their private locks and
                    # spool while ownership is unavailable. They cannot admit.
                    for source_id, child in tuple(self.children.items()):
                        self._messages(child, allow_database=False)
                        if (
                            not child.process.is_alive()
                            or time.monotonic() - child.heartbeat > HEARTBEAT_TIMEOUT
                        ):
                            self._retire(self.children, self.stopping, source_id)
                    self._reap(report=False)
                    stop.wait(min(1.0, poll_seconds))
        finally:
            self.admission.clear()
            self._stop_all(report=False)
