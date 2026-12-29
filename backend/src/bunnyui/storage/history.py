"""Cursor-consistent summary reads and audited, retryable storage policy changes."""

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from bunnyui.domain.history import (
    SummaryBucket,
    SummaryMeasure,
    SummaryPage,
    SummaryRecord,
    SummaryValue,
)
from bunnyui.domain.observations import Cursor, utc_now
from bunnyui.domain.pages import (
    InvalidPageToken,
    PageRequest,
    PageToken,
    selection_fingerprint,
)
from bunnyui.domain.retention import (
    StorageConfiguration,
    StoragePolicy,
    StorageStatus,
    StorageUsage,
)
from bunnyui.domain.rollups import FAMILIES, ROLLUP_VERSION, RollupSelection
from bunnyui.domain.sources import SourceError
from bunnyui.domain.workspace import TimeRange
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.database import Database
from bunnyui.storage.disk_usage import (
    StoragePolicyConflict,
    read_growth,
    read_policy,
    read_storage_status,
    save_policy,
)
from bunnyui.storage.history_boundary import read_final_summary_range
from bunnyui.storage.identity_links import identity_marker, summary_scopes
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.request_keys import lookup_request, remember_request
from bunnyui.storage.retention_tables import MaintenanceStateRow, MaintenanceTaskRow
from bunnyui.storage.rollup_tables import RollupBucketRow
from bunnyui.storage.rollups import read_backlog, read_bucket_status, read_rollups
from bunnyui.storage.sources import release_request
from bunnyui.storage.sql_workspace import workspace_session
from bunnyui.storage.work_queue import queue_work
from sqlalchemy import func, select
from sqlalchemy.orm import Session


def _configuration(policy: StoragePolicy, revision: int) -> StorageConfiguration:
    return StorageConfiguration(revision, policy.limit_bytes, policy.minimum_free_bytes)


def _audit(session: Session, actor: str, action: str, target: str, result: str) -> None:
    session.add(
        AuditRow(
            id=str(uuid4()),
            occurred_at=utc_now(),
            actor_id=actor,
            action=action,
            target_id=target,
            result=result,
        )
    )


class PostgresHistoryRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    def storage_status(self) -> StorageStatus:
        with workspace_session(self._database) as session:
            status = read_storage_status(session)
            maintenance = session.get(MaintenanceStateRow, 1)
            last = session.scalar(select(func.max(MaintenanceTaskRow.progressed_at)))
            blocked = (
                session.scalar(
                    select(func.count())
                    .select_from(MaintenanceTaskRow)
                    .where(MaintenanceTaskRow.blocked_reason.is_not(None))
                )
                or 0
            )
            now = utc_now()
            backlog = read_backlog(session, now)
            growth = read_growth(session, now.date())
            usage = None
            if (
                status.checked_at is not None
                and status.database_bytes is not None
                and status.wal_bytes is not None
                and not {"database", "wal"}.intersection(status.unknown_probes)
            ):
                usage = StorageUsage(
                    status.checked_at.astimezone(UTC),
                    status.database_bytes,
                    status.wal_bytes,
                    None if "free_space" in status.unknown_probes else status.free_bytes,
                )
            floor = maintenance.detail_floor if maintenance is not None else None
            # The detail floor says nothing about summaries, so only their buckets count here.
            final = read_final_summary_range(session)
            return StorageStatus(
                _configuration(status.policy, status.policy_revision),
                status.pressure,
                usage,
                floor,
                final.until if final is not None else None,
                backlog.open_closed,
                last,
                "waiting" if blocked else "running" if last is not None else "not_started",
                "Summaries describe recorded observations. "
                "Missing or provisional buckets are not zero.",
                growth_bytes_per_day=growth.bytes_per_day,
                projected_days_remaining=growth.days_remaining,
                summary_final_since=final.since if final is not None else None,
            )

    def storage_policy(self) -> StorageConfiguration:
        with self._database.session() as session:
            return _configuration(*read_policy(session))

    def save_storage_policy(
        self, policy: StoragePolicy, revision: int, actor: str, request_key: str
    ) -> StorageConfiguration:
        key = "storage.policy:" + selection_fingerprint([actor, request_key])
        fingerprint = selection_fingerprint([revision, asdict(policy)])
        with self._database.session() as session:
            existing = lookup_request(
                session, key, fingerprint, expire=release_request, clock=utc_now
            )
            if existing is not None:
                return StorageConfiguration(**existing)
            try:
                updated = save_policy(session, policy, revision)
            except StoragePolicyConflict as error:
                raise SourceError("revision_conflict", 409) from error
            result = _configuration(policy, updated)
            queue_work(
                session, "storage.policy.changed", {"revision": updated}, key + ":projection"
            )
            _audit(session, actor, "storage.policy.update", "storage", "saved")
            remember_request(session, key, fingerprint, asdict(result), utc_now())
            return result

    def summaries(self, selection: RollupSelection, page: PageRequest) -> SummaryPage:
        period = TimeRange(selection.since, selection.until)
        fingerprint = selection_fingerprint(
            [selection.family, selection.grain, selection.scope, sorted(selection.filters)]
        )
        token = PageToken.decode(page.cursor) if page.cursor is not None else None
        with workspace_session(self._database) as session:
            state = session.get(RuntimeState, 1)
            if state is None:
                raise RuntimeError("runtime state is missing")
            cursor = Cursor(state.epoch, state.sequence)
            changed = (
                token.validate(
                    kind="rollups", current=cursor, filter_digest=fingerprint, period=period
                )
                if token
                else False
            )
            # The token layer does not know how many dimensions this selection has.
            if token and len(token.last_key) != len(selection.dimensions) + 1:
                raise InvalidPageToken("page key belongs to another summary")
            statuses = read_bucket_status(
                session, selection.grain, selection.since, selection.until
            )
            scopes = summary_scopes(session, selection.filters)
            marker = selection_fingerprint(
                [_summary_marker(session, selection), identity_marker(scopes)]
            )
            origin = (
                (token.data_marker or selection_fingerprint(["summary_revision", None]))
                if token
                else marker
            )
            changed = changed or origin != marker
            result = read_rollups(
                session, selection, limit=page.limit, after=token.last_key if token else None
            )
            next_cursor = (
                PageToken(
                    "rollups",
                    token.started_at if token else cursor,
                    fingerprint,
                    period,
                    result.after,
                    origin,
                ).encode()
                if result.after
                else None
            )
            definition = FAMILIES[selection.family]
            return SummaryPage(
                str(cursor),
                ROLLUP_VERSION,
                selection.family,
                selection.grain,
                selection.scope,
                period,
                selection.dimensions,
                tuple(
                    SummaryMeasure(m.name, m.combination, m.additive) for m in definition.measures
                ),
                tuple(
                    SummaryRecord(r.bucket_start, r.dimensions, _measures(r.measures))
                    for r in result.records
                ),
                tuple(
                    SummaryBucket(
                        b.start,
                        b.start + selection.grain.length,
                        b.state.value if b.state else "missing",
                        b.completeness.value if b.completeness else "unknown",
                        b.current,
                        b.computed_at,
                        b.finalized_at,
                        b.late_changes,
                    )
                    for b in statuses
                ),
                next_cursor,
                changed,
                "Daily distinct counts come from detail. "
                "Distinct counts cannot be added across buckets.",
                scopes,
            )

    def record_export(self, actor: str, kind: str, result: str) -> None:
        if (
            kind not in {"nodes", "traffic", "receptions", "links", "summary"}
            or result != "completed"
        ):
            raise ValueError("unsupported export audit")
        with self._database.session() as session:
            _audit(session, actor, "data.export", kind, result)


def _measures(values: dict[str, Any]) -> dict[str, SummaryValue]:
    return {
        name: tuple(cast(list[int], value))
        if isinstance(value, list)
        else cast(SummaryValue, value)
        for name, value in values.items()
    }


def _summary_marker(session: Session, selection: RollupSelection) -> str:
    """Track maintenance changes even when no new observation advanced the event cursor."""
    rows = session.execute(
        select(
            RollupBucketRow.bucket_start,
            RollupBucketRow.revision,
            RollupBucketRow.computed_revision,
            RollupBucketRow.state,
            RollupBucketRow.completeness,
            RollupBucketRow.computed_at,
            RollupBucketRow.finalized_at,
            RollupBucketRow.late_changes,
        )
        .where(
            RollupBucketRow.version == ROLLUP_VERSION,
            RollupBucketRow.grain == selection.grain.value,
            RollupBucketRow.bucket_start >= selection.since,
            RollupBucketRow.bucket_start < selection.until,
        )
        .order_by(RollupBucketRow.bucket_start)
        .limit(2400)
    )
    return selection_fingerprint(
        [
            [value.isoformat() if isinstance(value, datetime) else value for value in row]
            for row in rows
        ]
    )
