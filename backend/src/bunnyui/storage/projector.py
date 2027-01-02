"""A single fenced PostgreSQL projector commits state and event sequence together.

Each work item runs in its own savepoint, so one item with permanently invalid data is
quarantined while the rest of its batch commits. Partitions are created beforehand, in
separate transactions on the same lock-owning connection. Storage maintenance uses that
connection too, so it never runs beside a projection or outlives the lock.
"""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from types import TracebackType
from typing import Self
from uuid import UUID, uuid4

from bunnyui.domain.event_kinds import public_event_kind
from bunnyui.domain.observations import FixtureBatch, utc_now
from bunnyui.domain.retention import StorageStage
from bunnyui.storage.database import SCHEMA_REVISION, Database
from bunnyui.storage.ingest_tables import IngestionReceiptRow
from bunnyui.storage.ingestion import project_observation
from bunnyui.storage.ingestion_maintenance import detail_admission_floor
from bunnyui.storage.message_ingestion import MESSAGES_CHANGED, take_change
from bunnyui.storage.models import (
    CommittedWork,
    LinkProjection,
    NodeProjection,
    RuntimeState,
    SourceProjection,
    UIEvent,
)
from bunnyui.storage.node_names import remember_names
from bunnyui.storage.observations import decode_fixture
from bunnyui.storage.partition_maintenance import (
    MAX_DAYS_PER_CALL,
    PartitionHeadroom,
    create_partitions,
    partition_days,
    partition_headroom,
    partitionable,
    scheduled_days,
)
from bunnyui.storage.quarantine import (
    INVALID_PAYLOAD,
    MalformedWork,
    check_identifiers,
    observation_receipt_id,
    quarantine_reason,
    quarantine_work,
)
from bunnyui.storage.replay import install_replay
from bunnyui.storage.retention_tables import StoragePolicyRow, StorageTransitionRow
from bunnyui.storage.rule_notices import RULES_CHANGED
from bunnyui.storage.source_projection import (
    EventData,
    expire_checks,
    project_ingestion_drop,
    project_source_work,
)
from bunnyui.storage.virtual_node_tables import VirtualNodeRow
from bunnyui.storage.work_queue import queue_work
from sqlalchemy import (
    ColumnElement,
    Date,
    Select,
    cast,
    delete,
    func,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

PROJECTOR_LOCK = 478033288742
# Projection waits while a maintenance step waits, so the step gives up and tries later.
MAINTENANCE_LOCK_MILLISECONDS = 1000
STORAGE_HEALTH = "storage.health"
STORAGE_POLICY_CHANGED = "storage.policy.changed"
MAX_QUEUED_TRANSITIONS = 100


def _emit(session: Session, state: RuntimeState, kind: str, payload: EventData) -> None:
    state.sequence += 1
    public_kind = public_event_kind(kind)
    if public_kind == MESSAGES_CHANGED:
        state.messages_sequence += 1
    session.add(
        UIEvent(
            epoch=state.epoch,
            sequence=state.sequence,
            kind=public_kind,
            permission_scope="observe:read",
            occurred_at=utc_now(),
            payload=payload,
        )
    )


def queue_storage_transitions(session: Session) -> int:
    """Queue an event for each recorded change of storage stage that has none yet.

    The queue marker and work commit together. A worker that stopped after recording a
    change announces it later, while pruning finished work cannot requeue it. A result
    equal to MAX_QUEUED_TRANSITIONS means that more can remain.
    """
    transitions = session.scalars(
        select(StorageTransitionRow)
        .where(StorageTransitionRow.queued_at.is_(None))
        .order_by(StorageTransitionRow.occurred_at, StorageTransitionRow.id)
        .limit(MAX_QUEUED_TRANSITIONS)
    ).all()
    now = utc_now()
    for index, transition in enumerate(transitions):
        id = transition.id
        transition.queued_at = now
        queue_work(
            session,
            STORAGE_HEALTH,
            {"transition_id": str(id)},
            f"{STORAGE_HEALTH}:{id}",
            # Work is projected in creation order, which must be the order of the changes.
            created_at=now + timedelta(microseconds=index),
        )
    session.flush()
    return len(transitions)


def _project_storage_work(session: Session, work: CommittedWork) -> tuple[str, EventData] | None:
    """Announce a stored change of stage or policy. The event names only stored values."""
    if work.kind == STORAGE_HEALTH:
        id = work.payload["transition_id"]
        if not isinstance(id, str):
            raise MalformedWork(INVALID_PAYLOAD)
        transition = session.get(StorageTransitionRow, UUID(id))
        if transition is None:
            raise MalformedWork("storage_transition_unavailable")
        return work.kind, {
            "stage": StorageStage(transition.to_stage).value,
            "previous_stage": StorageStage(transition.from_stage).value,
            "policy_revision": transition.policy_revision,
        }
    if work.kind == STORAGE_POLICY_CHANGED:
        revision = work.payload["revision"]
        policy = session.get(StoragePolicyRow, 1)
        # JSON true is also a Python integer.
        if type(revision) is not int or policy is None or not 1 <= revision <= policy.revision:
            raise MalformedWork("invalid_storage_policy_work")
        queue_storage_transitions(session)
        return work.kind, {"revision": revision}
    return None


def _storable(available: frozenset[date], floor: datetime | None) -> ColumnElement[bool]:
    """Match work that needs no daily partition other than these.

    This is the database form of `_receive_days`. Work that is not an observation, an
    observation already projected, one that is too old for detail, and a day that no
    partition can store all match, so each one still reaches projection or quarantine.
    """
    day = cast(func.timezone("UTC", IngestionReceiptRow.received_at), Date)
    needs_day: list[ColumnElement[bool]] = [
        IngestionReceiptRow.id == CommittedWork.payload["receipt_id"].as_string(),
        IngestionReceiptRow.projected_at.is_(None),
        day < date.max,
        day.not_in(sorted(available)),
    ]
    if floor is not None:
        needs_day.append(IngestionReceiptRow.received_at >= floor)
    waiting = select(IngestionReceiptRow.id).where(*needs_day).exists()
    return or_(CommittedWork.kind != "mqtt.observation", ~waiting)


def _pending(limit: int) -> Select[CommittedWork]:
    return (
        select(CommittedWork)
        .where(CommittedWork.processed_at.is_(None))
        .order_by(CommittedWork.created_at, CommittedWork.id)
        .limit(limit)
    )


def _receive_days(session: Session, work: tuple[CommittedWork, ...]) -> frozenset[date]:
    """Name every UTC day that must have a partition before this work is projected.

    A record from before the admission floor is dropped, and its day can already be retired.
    Creating that day again would only bring back an empty, expired partition.
    """
    ids = {id for item in work if (id := observation_receipt_id(item)) is not None}
    if not ids:
        return frozenset()
    received = session.scalars(
        select(IngestionReceiptRow.received_at).where(
            IngestionReceiptRow.id.in_(ids), IngestionReceiptRow.projected_at.is_(None)
        )
    ).all()
    floor = detail_admission_floor(session)
    days = {at.astimezone(UTC).date() for at in received if floor is None or at >= floor}
    return frozenset(day for day in days if partitionable(day))


def _claim_storable(
    session: Session, limit: int, *, days_missing: bool
) -> tuple[CommittedWork, ...]:
    """Lock the oldest pending work that can be projected now.

    Later work must not wait behind records that have nowhere to go yet. One selection
    excludes every unavailable day, however many there are, so its result is empty only
    when no work can be projected. The usual selection does not pay for that check.
    """
    pending = _pending(limit).with_for_update(skip_locked=True)
    if not days_missing:
        work = tuple(session.scalars(pending))
        days = _receive_days(session, work)
        if not days or days <= partition_days(session):
            return work
        # Work for another missing day arrived after the days were prepared.
    storable = _storable(partition_days(session), detail_admission_floor(session))
    return tuple(session.scalars(pending.where(storable)))


def _decoded_fixture(work: CommittedWork) -> FixtureBatch:
    try:
        return decode_fixture(work.payload)
    except AttributeError as error:
        # The decoder reads nested objects, and found another JSON type in place of one.
        raise MalformedWork(INVALID_PAYLOAD) from error


class ProjectorBusy(RuntimeError):
    """Another connection owns the single projector role."""


class ProjectorLostLock(RuntimeError):
    """The lock-owning connection was lost; this instance cannot resume."""


class Projector:
    def __init__(self, database: Database) -> None:
        self._database = database
        self._connection: Connection | None = None
        self._pid: int | None = None
        self._failed = False

    def acquire(self) -> bool:
        if self._failed:
            raise ProjectorLostLock("projector must be recreated after connection loss")
        if self._connection is not None:
            raise RuntimeError("projector is already acquired")
        connection = self._database.engine.connect()
        try:
            acquired = bool(
                connection.execute(
                    text("SELECT pg_try_advisory_lock(:lock)"), {"lock": PROJECTOR_LOCK}
                ).scalar_one()
            )
            if not acquired:
                connection.close()
                return False
            self._pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
            connection.commit()
            self._connection = connection
            return True
        except SQLAlchemyError as exc:
            # Returning a pooled connection does not release session locks.
            # Discard the physical session if acquisition fails after locking.
            self._failed = True
            connection.invalidate()
            connection.close()
            raise ProjectorLostLock("projector lock acquisition failed") from exc

    def _owned_connection(self) -> Connection:
        connection = self._connection
        if connection is None or connection.closed or connection.invalidated or self._failed:
            raise ProjectorLostLock("projector has no live lock-owning connection")
        return connection

    def _verify_owner(self, connection: Connection) -> None:
        pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
        if pid != self._pid:
            raise ProjectorLostLock("projector connection identity changed")

    def _verify_ready(self, connection: Connection) -> None:
        self._verify_owner(connection)
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        if version != SCHEMA_REVISION:
            raise RuntimeError("database schema is not ready")

    def maintain_partitions(self) -> PartitionHeadroom:
        """Create the scheduled days ahead of any work, and report how many exist."""
        connection = self._owned_connection()
        today = utc_now().date()
        try:
            with connection.begin():
                self._verify_ready(connection)
            create_partitions(connection, scheduled_days(today))
            with connection.begin(), Session(bind=connection) as session:
                return partition_headroom(session, today)
        except SQLAlchemyError as exc:
            self._failed = True
            self.release()
            raise ProjectorLostLock("projector partition maintenance failed") from exc

    @contextmanager
    def transaction(self) -> Generator[Session]:
        """Open one maintenance transaction that only the current owner can commit."""
        connection = self._owned_connection()
        with connection.begin(), Session(bind=connection, expire_on_commit=False) as session:
            self._verify_ready(connection)
            session.execute(
                text("SELECT set_config('lock_timeout', :limit, true)"),
                {"limit": f"{MAINTENANCE_LOCK_MILLISECONDS}ms"},
            )
            yield session
            session.flush()

    def maintain_once[T](self, step: Callable[[], T]) -> T:
        """Run one maintenance step between batches. The step uses `transaction`.

        The step itself retries a lock or a timeout later. Any other database error ends
        this instance, because the connection that owns the role can no longer be trusted.
        """
        self._owned_connection()
        try:
            return step()
        except SQLAlchemyError as exc:
            self._failed = True
            self.release()
            raise ProjectorLostLock("projector storage maintenance failed") from exc

    def _prepare_days(self, connection: Connection, limit: int) -> bool:
        """Create missing days for the oldest work, and report whether any is still missing."""
        with connection.begin(), Session(bind=connection) as session:
            self._verify_ready(connection)
            needed = _receive_days(session, tuple(session.scalars(_pending(limit))))
            missing = needed - partition_days(session) if needed else needed
        if not missing:
            return False
        # Start with the newest days, so current records never wait for an old backlog.
        chosen = frozenset(sorted(missing, reverse=True)[:MAX_DAYS_PER_CALL])
        return not create_partitions(connection, chosen) or chosen != missing

    def run_once(self, limit: int = 100) -> int:
        """Project one batch, and return how many items it finished.

        Observations without a daily partition stay pending and are not counted.
        """
        if not 1 <= limit <= 1000:
            raise ValueError("work limit must be between 1 and 1000")
        connection = self._owned_connection()
        try:
            days_missing = self._prepare_days(connection, limit)
            with connection.begin(), Session(bind=connection, expire_on_commit=False) as session:
                self._verify_ready(connection)
                state = session.scalar(
                    select(RuntimeState).where(RuntimeState.id == 1).with_for_update()
                )
                if state is None:
                    raise RuntimeError("foundation state is missing")
                finished = 0
                observations = 0
                dropped = 0
                for item in _claim_storable(session, limit, days_missing=days_missing):
                    result = self._apply_or_quarantine(session, item)
                    item.processed_at = utc_now()
                    finished += 1
                    if result is None:
                        continue
                    kind, payload = result
                    if kind == "mqtt.observation":
                        observations += 1
                        dropped += int(payload.get("status") == "dropped")
                        continue
                    _emit(session, state, kind, payload)
                if observations:
                    # One committed batch invalidates the workspace once. Packet
                    # detail stays in supported queries instead of global events.
                    summary: EventData = {"observations": observations, "dropped": dropped}
                    _emit(session, state, "mqtt.observation", summary)
                if take_change(session):
                    _emit(session, state, MESSAGES_CHANGED, {})
                for payload in expire_checks(session):
                    _emit(session, state, "mqtt.source.check.expired", payload)
                self._prune(session, state)
                session.flush()
                return finished
        except SQLAlchemyError as exc:
            self._failed = True
            self.release()
            raise ProjectorLostLock("projector database transaction failed") from exc

    def _apply_or_quarantine(
        self, session: Session, work: CommittedWork
    ) -> tuple[str, EventData] | None:
        try:
            with session.begin_nested():
                check_identifiers(work)
                return self._apply(session, work)
        except Exception as error:
            reason = quarantine_reason(error)
            if reason is None:
                raise
        return quarantine_work(session, work, reason)

    @staticmethod
    def _apply(session: Session, work: CommittedWork) -> tuple[str, EventData]:
        if work.kind == "mqtt.observation":
            payload = project_observation(session, work.payload)
            if payload.get("status") == "dropped":
                project_ingestion_drop(session, str(payload["receipt_id"]), work.created_at)
            return work.kind, payload
        source_result = project_source_work(session, work)
        if source_result is not None:
            return source_result
        storage_result = _project_storage_work(session, work)
        if storage_result is not None:
            return storage_result
        if work.kind in {RULES_CHANGED, MESSAGES_CHANGED}:
            # Only an invalidation. Rules, runs, notices, and messages have their own
            # permissions.
            return work.kind, {}
        if work.kind == "node.watch":
            node = session.get(NodeProjection, work.payload["node_id"])
            if node is None or not isinstance(work.payload["watched"], bool):
                raise MalformedWork("invalid_watched_node_work")
            node.watched = work.payload["watched"]
            return "node.watched", {"node_id": node.id, "watched": node.watched}
        if work.kind != "fixture.load":
            raise MalformedWork("unknown_work_kind")
        batch = _decoded_fixture(work)
        state = session.get(RuntimeState, 1)
        if state is not None:
            state.fixture_mode = True
        for source in batch.sources:
            session.merge(
                SourceProjection(
                    id=source.id,
                    name=source.name,
                    protocol=source.protocol.value,
                    state=source.state,
                    capabilities=list(source.capabilities),
                )
            )
        session.flush()
        for node in batch.nodes:
            existing = session.get(NodeProjection, node.id)
            watched = existing.watched if existing is not None else node.watched
            session.merge(
                NodeProjection(
                    id=node.id,
                    name=node.name,
                    protocol=node.protocol.value,
                    network_id=node.network_id,
                    source_id=node.source_id,
                    watched=watched,
                )
            )
        session.flush()
        for node in batch.nodes:
            remember_names(session, node.id, work.created_at, node.name)
        for link in batch.links:
            session.merge(
                LinkProjection(
                    id=link.id,
                    transmitter=link.transmitter,
                    receiver=link.receiver,
                    reporter=link.reporter,
                    source_id=link.source_id,
                    evidence=link.evidence,
                    snr_db=link.snr_db,
                    observed_at=link.observed_at,
                )
            )
        session.flush()
        if batch.replay is not None:
            install_replay(session, batch.replay)
        return "fixture.loaded", {
            "nodes": len(batch.nodes),
            "sources": len(batch.sources),
            "links": len(batch.links),
        }

    @staticmethod
    def _prune(session: Session, state: RuntimeState) -> None:
        floor = max(state.retained_from, state.sequence - 100_000 + 1)
        cutoff = utc_now() - timedelta(hours=1)
        expired = session.scalars(
            select(UIEvent.sequence).where(
                UIEvent.epoch == state.epoch, UIEvent.occurred_at < cutoff
            )
        )
        floor = max(floor, max(expired, default=0) + 1)
        session.execute(
            delete(UIEvent).where(UIEvent.epoch == state.epoch, UIEvent.sequence < floor)
        )
        state.retained_from = floor

    def reset_epoch(self) -> None:
        connection = self._owned_connection()
        try:
            with connection.begin(), Session(bind=connection) as session:
                self._verify_owner(connection)
                state = session.scalar(
                    select(RuntimeState).where(RuntimeState.id == 1).with_for_update()
                )
                if state is None:
                    raise RuntimeError("foundation state is missing")
                state.epoch = uuid4()
                state.sequence = 0
                state.messages_sequence = 0
                state.retained_from = 1
                state.transmissions_paused = True
                # A restored copy must not bring back permission to change a radio.
                session.execute(update(VirtualNodeRow).values(administration_until=None))
                session.execute(delete(UIEvent))
                session.flush()
        except SQLAlchemyError as exc:
            self._failed = True
            self.release()
            raise ProjectorLostLock("projector restore transaction failed") from exc

    def release(self) -> None:
        connection, self._connection = self._connection, None
        if connection is None:
            return
        try:
            if not connection.closed and not connection.invalidated:
                connection.execute(
                    text("SELECT pg_advisory_unlock(:lock)"), {"lock": PROJECTOR_LOCK}
                )
                connection.commit()
        except SQLAlchemyError:
            connection.invalidate()
        finally:
            connection.close()

    def __enter__(self) -> Self:
        if not self.acquire():
            raise ProjectorBusy("another projector already owns the role")
        return self

    def __exit__(
        self,
        _type: type[BaseException] | None,
        _error: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self.release()
