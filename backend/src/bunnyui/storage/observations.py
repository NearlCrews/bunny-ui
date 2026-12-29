"""PostgreSQL implementation of observation query and durable submission ports."""

import hashlib
import json
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from bunnyui.domain.event_kinds import public_event_kind
from bunnyui.domain.observations import (
    Cursor,
    Event,
    EventBatch,
    FixtureBatch,
    IdempotencyConflict,
    Link,
    Node,
    NodeNotFound,
    Protocol,
    Snapshot,
    Source,
    WorkReceipt,
    utc_now,
)
from bunnyui.domain.workspace import Workspace, WorkspaceQuery
from bunnyui.storage.database import Database
from bunnyui.storage.models import CommittedWork, NodeProjection, RuntimeState, UIEvent
from bunnyui.storage.replay import decode_replay
from bunnyui.storage.snapshot import read_snapshot
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert


def encode_fixture(batch: FixtureBatch) -> dict[str, Any]:
    payload = json.loads(json.dumps(asdict(batch), default=lambda value: value.isoformat()))
    for source in payload["sources"]:
        if source["network_id"] is None:
            del source["network_id"]
    if payload["replay"] is not None:
        for link in payload["replay"]["links"]:
            # A permanent fixture key compares this payload with one that an earlier
            # release stored. An unset field added since then must stay absent.
            if link["report_interval_seconds"] is None:
                del link["report_interval_seconds"]
    return payload


def decode_fixture(payload: dict[str, Any]) -> FixtureBatch:
    sources = tuple(
        Source(
            id=row["id"],
            name=row["name"],
            protocol=Protocol(row["protocol"]),
            state=row["state"],
            capabilities=tuple(row["capabilities"]),
            network_id=row.get("network_id"),
        )
        for row in payload["sources"]
    )
    nodes = tuple(
        Node(
            id=row["id"],
            name=row["name"],
            protocol=Protocol(row["protocol"]),
            network_id=row["network_id"],
            source_id=row["source_id"],
            watched=row["watched"],
        )
        for row in payload["nodes"]
    )
    links = tuple(
        Link(
            id=row["id"],
            transmitter=row["transmitter"],
            receiver=row["receiver"],
            reporter=row["reporter"],
            source_id=row["source_id"],
            evidence=row["evidence"],
            snr_db=row["snr_db"],
            observed_at=datetime.fromisoformat(row["observed_at"]),
        )
        for row in payload["links"]
    )
    return FixtureBatch(
        nodes, sources, links, decode_replay(payload["replay"]) if payload.get("replay") else None
    )


class PostgresObservationRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    def read_workspace(self, query: WorkspaceQuery) -> Workspace:
        from bunnyui.storage.workspace import read_workspace

        return read_workspace(self._database, query)

    def read_snapshot(self) -> Snapshot:
        return read_snapshot(self._database, utc_now)

    def _append(
        self, kind: str, payload: dict[str, Any], idempotency_key: str, node_id: str | None = None
    ) -> WorkReceipt:
        if not 1 <= len(idempotency_key) <= 200:
            raise ValueError("invalid idempotency key")
        work_id = uuid4()
        with self._database.session() as session:
            if node_id is not None and session.get(NodeProjection, node_id) is None:
                raise NodeNotFound("node is unavailable")
            if kind == "node.watch":
                # Serialize renewal by the API's actor-scoped request key. A
                # session lock is not needed after this submission commits.
                lock_key = hashlib.sha256(f"node.watch:{idempotency_key}".encode()).digest()
                lock_id = int.from_bytes(lock_key[:8], "big", signed=True)
                session.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": lock_id})
                existing = session.scalar(
                    select(CommittedWork)
                    .where(CommittedWork.idempotency_key == idempotency_key)
                    .with_for_update()
                )
                if (
                    existing is not None
                    and existing.kind == "node.watch"
                    and existing.processed_at is not None
                    and existing.created_at <= utc_now() - timedelta(hours=24)
                ):
                    # Keep the original work and receipt facts. Only release its
                    # deduplication slot; pending work never releases that slot.
                    existing.idempotency_key = f"expired:{existing.id}"
                    session.flush()
            inserted = session.execute(
                insert(CommittedWork)
                .values(
                    id=work_id,
                    idempotency_key=idempotency_key,
                    kind=kind,
                    payload=payload,
                    created_at=utc_now(),
                    processed_at=None,
                )
                .on_conflict_do_nothing(index_elements=[CommittedWork.idempotency_key])
                .returning(CommittedWork.id)
            ).scalar_one_or_none()
            if inserted is not None:
                return WorkReceipt(str(inserted))
            existing = session.scalar(
                select(CommittedWork).where(CommittedWork.idempotency_key == idempotency_key)
            )
            if existing is None:
                raise RuntimeError("idempotency resolution failed")
            if existing.kind != kind or existing.payload != payload:
                raise IdempotencyConflict("idempotency key already belongs to another mutation")
            return WorkReceipt(str(existing.id), duplicate=True)

    def append_watch(self, node_id: str, watched: bool, idempotency_key: str) -> WorkReceipt:
        return self._append(
            "node.watch", {"node_id": node_id, "watched": watched}, idempotency_key, node_id
        )

    def submit_fixture(self, batch: FixtureBatch, idempotency_key: str) -> WorkReceipt:
        return self._append("fixture.load", encode_fixture(batch), idempotency_key)

    def read_events(self, cursor: str, scopes: frozenset[str], limit: int = 500) -> EventBatch:
        parsed = Cursor.parse(cursor)
        if not 1 <= limit <= 500:
            raise ValueError("event limit must be between 1 and 500")
        with self._database.session("REPEATABLE READ") as session:
            state = session.get(RuntimeState, 1)
            if state is None:
                raise RuntimeError("foundation state is missing")
            current = str(Cursor(state.epoch, state.sequence))
            if parsed.epoch != state.epoch:
                return EventBatch(current, (), True, "epoch_changed")
            if parsed.sequence < state.retained_from - 1:
                return EventBatch(current, (), True, "cursor_expired")
            if parsed.sequence > state.sequence:
                return EventBatch(current, (), True, "cursor_ahead")
            rows = tuple(
                session.scalars(
                    select(UIEvent)
                    .where(
                        UIEvent.epoch == state.epoch,
                        UIEvent.sequence > parsed.sequence,
                        UIEvent.sequence <= state.sequence,
                    )
                    .order_by(UIEvent.sequence)
                    .limit(limit)
                )
            )
            events = tuple(
                Event(
                    str(Cursor(row.epoch, row.sequence)),
                    # A retained event from an earlier release still has its old name.
                    public_event_kind(row.kind),
                    row.permission_scope,
                    row.occurred_at,
                    dict(row.payload),
                )
                for row in rows
                if row.permission_scope in scopes
            )
            advanced = rows[-1].sequence if rows else parsed.sequence
            return EventBatch(str(Cursor(state.epoch, advanced)), events)
