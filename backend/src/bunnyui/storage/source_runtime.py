"""Fenced connector ownership and status submission, without visible writes."""

import hashlib
from dataclasses import asdict
from typing import Any
from uuid import uuid4

from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.observations import utc_now
from bunnyui.domain.runtime_sources import RuntimeChannel, RuntimeCheck, RuntimeSource
from bunnyui.domain.secrets import SealedSecret
from bunnyui.domain.sources import HEALTH_TIMES, MqttSettings, SourceError, SourceHealth
from bunnyui.storage.database import Database
from bunnyui.storage.models import CommittedWork, RuntimeState
from bunnyui.storage.rule_signals import expire_message_text
from bunnyui.storage.source_tables import (
    ChannelRow,
    SourceCheckRow,
    SourceConfigurationRow,
    SourceGenerationRow,
)
from bunnyui.storage.sources import queue_work
from sqlalchemy import Select, select, text
from sqlalchemy.orm import undefer

# These queries open sealed secrets, so only the connectors account can run them.
_SOURCE_SECRET = undefer(SourceConfigurationRow.secret_ciphertext)
CHANNEL_SECRET = undefer(ChannelRow.secret_ciphertext)


def _source(
    row: SourceConfigurationRow, channels: list[ChannelRow], epoch: str | None
) -> RuntimeSource:
    settings = dict(row.settings)
    if row.kind == "mqtt":
        settings["topics"] = tuple(settings["topics"])
        parsed: MqttSettings | DirectSettings | MeshCoreSettings = MqttSettings(**settings)
    elif row.kind == "direct":
        parsed = DirectSettings(**settings)
    elif row.kind == "meshcore":
        parsed = MeshCoreSettings(**settings)
    else:
        raise SourceError("unknown_source_kind")
    return RuntimeSource(
        row.id,
        row.revision,
        row.generation,
        row.client_id,
        parsed,
        SealedSecret(row.secret_key_id, row.secret_ciphertext)
        if row.secret_key_id is not None and row.secret_ciphertext is not None
        else None,
        tuple(runtime_channel(channel) for channel in channels),
        epoch,
    )


def _channels(network_id: str) -> Select[ChannelRow]:
    return select(ChannelRow).where(ChannelRow.network_id == network_id).options(CHANNEL_SECRET)


def runtime_channel(row: ChannelRow) -> RuntimeChannel:
    return RuntimeChannel(
        row.id, row.name, row.mode, SealedSecret(row.secret_key_id, row.secret_ciphertext)
    )


class SourceRuntimeRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def inventory(self) -> tuple[tuple[str, int], ...]:
        with self.database.session("REPEATABLE READ") as session:
            state = session.get(RuntimeState, 1)
            if state is not None and state.fixture_mode:
                return ()
            rows = session.scalars(
                select(SourceConfigurationRow).order_by(SourceConfigurationRow.id).limit(65)
            )
            sources = list(rows)
            if len(sources) > 64:
                raise SourceError("source_limit")
            return tuple((row.id, row.revision) for row in sources if row.settings["enabled"])

    def start_generation(self, source_id: str, revision: int) -> RuntimeSource:
        """Only call after the previous local process has demonstrably exited."""
        with self.database.session() as session:
            state = session.get(RuntimeState, 1)
            row = session.get(
                SourceConfigurationRow, source_id, with_for_update=True, options=[_SOURCE_SECRET]
            )
            if (
                row is None
                or row.revision != revision
                or not row.settings["enabled"]
                or (state is not None and state.fixture_mode)
            ):
                raise SourceError("source_superseded", 409)
            row.generation += 1
            session.add(
                SourceGenerationRow(
                    source_id=row.id,
                    generation=row.generation,
                    network_id=row.network_id,
                    revision=row.revision,
                    started_at=utc_now(),
                )
            )
            channels = list(session.scalars(_channels(row.network_id)))
            return _source(row, channels, str(state.epoch) if state is not None else None)

    def load(self, source_id: str, revision: int, generation: int | None = None) -> RuntimeSource:
        with self.database.session("REPEATABLE READ") as session:
            row = session.get(SourceConfigurationRow, source_id, options=[_SOURCE_SECRET])
            if row is None or row.revision != revision:
                raise SourceError("source_superseded", 409)
            if generation is not None and (
                row.generation != generation or not row.settings["enabled"]
            ):
                raise SourceError("source_superseded", 409)
            return _source(
                row,
                list(session.scalars(_channels(row.network_id))),
                str(state.epoch) if (state := session.get(RuntimeState, 1)) is not None else None,
            )

    def health(self, source: RuntimeSource, health: SourceHealth) -> bool:
        with self.database.session() as session:
            row = session.get(SourceConfigurationRow, source.id, with_for_update=True)
            state = session.get(RuntimeState, 1)
            if (
                row is None
                or row.revision != source.revision
                or row.generation != source.generation
                or not row.settings["enabled"]
                or (
                    source.epoch is not None and (state is None or str(state.epoch) != source.epoch)
                )
            ):
                return False
            now = utc_now()
            expire_message_text(session, now)
            data: dict[str, Any] = asdict(health)
            for name in HEALTH_TIMES:
                value = getattr(health, name)
                if value is not None:
                    data[name] = value.isoformat()
            queue_work(
                session,
                "mqtt.source.health",
                {
                    "source_id": source.id,
                    "revision": source.revision,
                    "generation": source.generation,
                    "health": data,
                    "occurred_at": now.isoformat(),
                },
                "mqtt.health:" + uuid4().hex,
            )
            return True

    def epoch(self) -> str:
        with self.database.session() as session:
            state = session.get(RuntimeState, 1)
            if state is None:
                raise SourceError("runtime_state_unavailable")
            return str(state.epoch)

    def submit_gap(self, payload: dict[str, Any]) -> bool:
        """Acknowledge a loss receipt only after its projection has committed."""
        key = "mqtt.gap:" + payload["gap_id"]
        with self.database.session() as session:
            lock = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big", signed=True)
            session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
            state = session.get(RuntimeState, 1)
            if state is None or payload["restore_epoch"] != str(state.epoch):
                raise SourceError("ingestion_restore_epoch", 409)
            # The gap remains meaningful when its source is disabled or revised.
            # A restore may remove the source configuration. The projector
            # decides how an unknown historical source is represented.
            work = session.scalar(select(CommittedWork).where(CommittedWork.idempotency_key == key))
            if work is not None:
                if work.payload != payload:
                    raise SourceError("gap_receipt_conflict", 409)
                return work.processed_at is not None
            queue_work(session, "mqtt.source.gap", payload, key)
            return False

    def claim_checks(self, owner: str, limit: int = 64) -> tuple[RuntimeCheck, ...]:
        if not 1 <= limit <= 64:
            raise ValueError("check claim limit must be between one and 64")
        with self.database.session() as session:
            rows = session.scalars(
                select(SourceCheckRow)
                .where(
                    SourceCheckRow.claimed_by.is_(None),
                    SourceCheckRow.expires_at > utc_now(),
                    SourceCheckRow.result["state"].astext == "queued",
                )
                .order_by(SourceCheckRow.created_at, SourceCheckRow.id)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
            checks: list[RuntimeCheck] = []
            for row in rows:
                source = session.get(SourceConfigurationRow, row.source_id)
                if source is None or source.kind != "mqtt" or source.revision != row.revision:
                    continue
                row.claimed_by = owner
                checks.append(RuntimeCheck(row.id, row.source_id, row.revision, row.expires_at))
            return tuple(checks)

    def finish_check(self, check: RuntimeCheck, owner: str, code: str | None) -> bool:
        if code not in {
            None,
            "connection_failed",
            "disconnected",
            "subscription_rejected",
            "callback_failed",
            "shutdown_timeout",
            "secret_unavailable",
            "check_timeout",
            "check_failed",
        }:
            raise SourceError("invalid_check_result")
        with self.database.session() as session:
            row = session.get(SourceCheckRow, check.id, with_for_update=True)
            source = session.get(SourceConfigurationRow, check.source_id)
            if (
                row is None
                or row.claimed_by != owner
                or row.result["state"] != "queued"
                or row.expires_at <= utc_now()
                or source is None
                or source.revision != check.revision
                or row.revision != check.revision
            ):
                return False
            if (
                session.scalar(
                    select(CommittedWork.id).where(
                        CommittedWork.idempotency_key == "mqtt.check:" + check.id
                    )
                )
                is not None
            ):
                return False
            queue_work(
                session,
                "mqtt.source.check.finished",
                {
                    "check_id": check.id,
                    "revision": check.revision,
                    "state": "succeeded" if code is None else "failed",
                    "code": code,
                },
                "mqtt.check:" + check.id,
            )
            return True
