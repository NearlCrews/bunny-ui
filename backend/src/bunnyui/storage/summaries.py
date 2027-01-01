"""Claim summary periods in the app and account for their requests durably."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid7

from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.analysis_codec import from_json, to_json
from bunnyui.domain.analysis_runs import (
    MAX_PAYLOAD_BYTES,
    OWNER,
    REQUEST_TIME,
    ProviderSettings,
    SpendingPurpose,
    TurnState,
    provider_blocked,
)
from bunnyui.domain.auth import AuthError
from bunnyui.domain.messages import TextState
from bunnyui.domain.observations import utc_now
from bunnyui.domain.outbound import OutboundRefused
from bunnyui.domain.rule_schedule import check_due, clock_stepped_back, next_occurrence
from bunnyui.domain.summaries import (
    ACTIVE_SUMMARIES,
    CONVERSATION_SUMMARIES,
    MAX_PERIOD,
    MAX_REQUESTS,
    SOURCE_RECOVERY,
    SUMMARY_HISTORY,
    PreparedSummary,
    SummaryDefinition,
    SummaryKind,
    SummaryPeriod,
    SummaryRun,
    SummarySchedule,
    SummaryState,
    SummaryWork,
    first_period,
    summary_scopes,
)
from bunnyui.domain.summary_payload import text_version
from bunnyui.storage.analysis_spending import read_settings, read_spending, settle_cost
from bunnyui.storage.analysis_tables import AnalysisSettingsRow, AnalysisSpendRow
from bunnyui.storage.auth import access_until
from bunnyui.storage.auth_tables import CredentialRow, OwnerRow
from bunnyui.storage.database import Database
from bunnyui.storage.message_tables import MessageRetentionRow, MessageRow, MessageTextRow
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.rule_tables import RuleRuntimeRow
from bunnyui.storage.summary_conversations import check_conversation_replies
from bunnyui.storage.summary_endings import (
    close_summary,
    disable_summary,
    stop_schedule_runs,
    stop_summary,
)
from bunnyui.storage.summary_sharing import permitted_message_ids, sharing_ready
from bunnyui.storage.summary_tables import (
    SummaryMessageRow,
    SummaryRequestRow,
    SummaryRunRow,
    SummaryScheduleRow,
    SummarySettingsRow,
)
from bunnyui.storage.weather import storage_limited
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

PREPARATION_TIME = timedelta(minutes=2)
SUMMARY_RUN_TIME = MAX_REQUESTS * (2 * REQUEST_TIME + timedelta(seconds=90))


def _summary_access(
    session: Session, owner: str, kind: SummaryKind, now: datetime, *, sending: bool = True
) -> datetime | None:
    if owner == OWNER:
        if session.get(OwnerRow, 1, with_for_update={"read": True}) is None:
            raise AuthError("permission_denied", 403)
        return None
    if not owner.startswith("credential:"):
        raise AuthError("permission_denied", 403)
    until = access_until(session, owner, now)
    credential = session.get_one(CredentialRow, owner.removeprefix("credential:"))
    if not summary_scopes(kind, sending=sending).issubset(credential.scopes):
        raise AuthError("permission_denied", 403)
    return until


def _schedule(row: SummaryScheduleRow) -> SummarySchedule:
    return SummarySchedule(
        row.id,
        row.owner,
        row.revision,
        from_json(SummaryDefinition, row.definition),
        row.next_at,
        row.reached_at,
        dict(row.sequences),
        row.stopped_because,
        row.failures,
    )


def _history(row: SummaryRunRow, now: datetime) -> SummaryRun:
    expired = row.expires_at <= now and (row.state in ACTIVE_SUMMARIES or row.result is not None)
    return SummaryRun(
        row.id,
        row.schedule_id,
        row.since,
        row.until,
        SummaryState.EXPIRED if expired else SummaryState(row.state),
        "summary_expired" if expired else row.code,
        row.covered,
        row.not_stored,
        row.too_many,
        row.unsafe,
        row.created_at,
        row.finished_at,
    )


def _stand_by(session: Session, now: datetime, settings: ProviderSettings) -> str | None:
    if storage_limited(session):
        return "storage_limited"
    return provider_blocked(
        settings, now, fixture_mode=session.get_one(RuntimeState, 1).fixture_mode
    )


def _reach(schedule: SummaryScheduleRow, run: SummaryRunRow) -> None:
    schedule.reached_at = run.until
    schedule.sequences = dict(run.sequences)


def _reach_sent(
    session: Session, schedule: SummaryScheduleRow, run: SummaryRunRow, numbers: list[int]
) -> None:
    if not numbers:
        run.covered = 0
        return
    if schedule.definition["kind"] == SummaryKind.HEALTH:
        _reach(schedule, run)
        return
    conversations = session.execute(
        select(MessageRow.conversation_id, func.count())
        .join(SummaryMessageRow, SummaryMessageRow.message_id == MessageRow.id)
        .where(SummaryMessageRow.run_id == run.id, SummaryMessageRow.request_number.in_(numbers))
        .group_by(MessageRow.conversation_id)
    ).all()
    run.covered = sum(count for _, count in conversations)
    run.sequences = schedule.sequences = {
        **schedule.sequences,
        **{id: run.sequences[id] for id, _ in conversations if id in run.sequences},
    }


class PostgresSummaries:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock
        self._ready_at = self._now() + SOURCE_RECOVERY

    def _now(self) -> datetime:
        return self._clock().astimezone(UTC)

    def create(self, owner: str, definition: SummaryDefinition) -> SummarySchedule:
        with self._database.session() as session:
            _summary_access(session, owner, definition.kind, self._now())
            row = SummaryScheduleRow(
                id=str(uuid7()),
                owner=owner,
                revision=1,
                definition=to_json(definition),
                sequences={},
                failures=0,
            )
            session.add(row)
            return _schedule(row)

    def set_enabled(self, id: str, owner: str, revision: int, enabled: bool) -> SummarySchedule:
        with self._database.session() as session:
            now = self._now()
            row = session.get(SummaryScheduleRow, id)
            if row is None or row.owner != owner:
                raise AnalysisError("summary_not_found", 404)
            definition = from_json(SummaryDefinition, row.definition)
            _summary_access(session, owner, definition.kind, now)
            session.get_one(SummarySettingsRow, 1, with_for_update=True)
            session.refresh(row, with_for_update=True)
            if row.revision != revision:
                raise AnalysisError("summary_changed", 409)
            if enabled and row.next_at is None:
                if not sharing_ready(session, definition):
                    raise AnalysisError("summary_sharing_off", 409)
                last = session.scalar(
                    select(SummaryRunRow.scheduled_at)
                    .where(SummaryRunRow.schedule_id == id)
                    .order_by(SummaryRunRow.scheduled_at.desc())
                    .limit(1)
                )
                next_at = next_occurrence(definition.trigger, max(now, last or now), previous=None)
                row.next_at = next_at
                row.reached_at = row.reached_at or first_period(definition.trigger, next_at)
                row.revision += 1
                row.stopped_because = None
                row.failures = 0
            if not enabled and row.next_at is not None:
                disable_summary(row)
                stop_schedule_runs(session, row.id, now, "summary_disabled")
            return _schedule(row)

    def claim_due(self, kinds: tuple[SummaryKind, ...] = tuple(SummaryKind)) -> SummaryWork | None:
        """Advance one cursor and store its period before returning work to the app."""
        with self._database.session() as session:
            now = self._now()
            clock = session.get_one(RuleRuntimeRow, 1)
            if clock.clock_paused_at is not None or clock_stepped_back(now, clock.seen_at):
                return None
            row = session.scalar(
                select(SummaryScheduleRow)
                .where(
                    SummaryScheduleRow.next_at <= now,
                    SummaryScheduleRow.definition["kind"].astext.in_(kinds),
                )
                .order_by(SummaryScheduleRow.next_at, SummaryScheduleRow.id)
                .limit(1)
            )
            if row is None or row.next_at is None:
                return None
            scheduled_at = row.next_at
            definition = from_json(SummaryDefinition, row.definition)
            due = check_due(definition.trigger, scheduled_at, now)
            if due is None or (due.missed and now < self._ready_at):
                return None
            try:
                access = _summary_access(session, row.owner, definition.kind, now)
            except AuthError:
                session.refresh(row, with_for_update=True)
                if row.next_at == scheduled_at:
                    disable_summary(row, "summary_access_changed")
                    stop_schedule_runs(session, row.id, now, "summary_access_changed")
                return None
            # One run may reserve work at a time, even with multiple app processes.
            session.get_one(SummarySettingsRow, 1, with_for_update=True)
            if (
                session.scalar(
                    select(SummaryRunRow.id)
                    .where(SummaryRunRow.state.in_(ACTIVE_SUMMARIES))
                    .limit(1)
                )
                is not None
            ):
                return None
            revision = row.revision
            session.refresh(row, with_for_update=True)
            if row.next_at != scheduled_at or row.revision != revision:
                return None
            if not sharing_ready(session, definition):
                disable_summary(row, "summary_sharing_off")
                return None
            deleted = session.scalar(
                select(SummaryRunRow)
                .where(
                    SummaryRunRow.schedule_id == row.id,
                    SummaryRunRow.state == SummaryState.DELETED,
                    SummaryRunRow.until > (row.reached_at or datetime.min.replace(tzinfo=UTC)),
                )
                .order_by(SummaryRunRow.until.desc())
                .limit(1)
            )
            if deleted is not None:
                _reach(row, deleted)
            cutoff = now if due.missed else scheduled_at
            since = max(
                row.reached_at or first_period(definition.trigger, scheduled_at),
                cutoff - MAX_PERIOD,
            )
            settings = read_settings(session.get(AnalysisSettingsRow, 1))
            run = SummaryRunRow(
                id=str(uuid7()),
                schedule_id=row.id,
                schedule_revision=row.revision,
                scheduled_at=scheduled_at,
                since=since,
                until=cutoff,
                state=SummaryState.PREPARING,
                model=settings.model,
                access_until=access,
                deadline_at=now + PREPARATION_TIME,
                covered=0,
                not_stored=0,
                too_many=0,
                unsafe=0,
                sequences=dict(row.sequences),
                created_at=now,
                expires_at=now + SUMMARY_HISTORY,
            )
            row.next_at = due.next_at
            session.add(run)
            if reason := _stand_by(session, now, settings):
                close_summary(run, SummaryState.WAITING, reason, now)
                return None
            return SummaryWork(
                run.id, _schedule(row), SummaryPeriod(since, cutoff, dict(row.sequences)), run.model
            )

    def prepare(self, work: SummaryWork, prepared: PreparedSummary) -> None:
        """Commit the exact payloads together with their reservation."""
        if len(prepared.requests) > MAX_REQUESTS or any(
            not 0 < len(item.payload.encode("utf-8")) <= MAX_PAYLOAD_BYTES
            or item.worst_case <= 0
            or len(item.messages) != len(item.text_versions)
            or (work.schedule.definition.kind is not SummaryKind.HEALTH and not item.messages)
            for item in prepared.requests
        ):
            raise AnalysisError("invalid_summary_payload")
        with self._database.session() as session:
            now = self._now()
            try:
                access = _summary_access(
                    session, work.schedule.owner, work.schedule.definition.kind, now
                )
            except AuthError:
                row = session.get(SummaryScheduleRow, work.schedule.id, with_for_update=True)
                if row is not None and row.revision == work.schedule.revision:
                    disable_summary(row, "summary_access_changed")
                    stop_schedule_runs(session, row.id, now, "summary_access_changed")
                return
            message_ids = {id for item in prepared.requests for id in item.messages}
            retention = (
                session.get_one(MessageRetentionRow, 1, with_for_update={"read": True})
                if message_ids
                else None
            )
            contents = self._message_rows(session, message_ids)
            messages = tuple(message for message, _ in contents)
            limits = session.get_one(SummarySettingsRow, 1, with_for_update=True)
            row = session.get(SummaryScheduleRow, work.schedule.id, with_for_update=True)
            run = session.get(SummaryRunRow, work.run_id, with_for_update=True)
            if (
                row is None
                or run is None
                or run.state != SummaryState.PREPARING
                or run.schedule_id != row.id
                or row.owner != work.schedule.owner
                or run.schedule_revision != row.revision
                or row.revision != work.schedule.revision
                or row.next_at is None
                or run.deadline_at <= now
            ):
                return
            settings = read_settings(session.get(AnalysisSettingsRow, 1))
            if reason := _stand_by(session, now, settings):
                close_summary(run, SummaryState.WAITING, reason, now)
                return
            if run.model != settings.model:
                close_summary(run, SummaryState.WAITING, "analysis_settings_changed", now)
                return
            if len(messages) != len(message_ids):
                close_summary(run, SummaryState.DELETED, "summary_messages_deleted", now)
                _reach(row, run)
                return
            versions = {message.id: text_version(body) for message, body in contents}
            if any(
                versions[id] != version
                for request in prepared.requests
                for id, version in zip(request.messages, request.text_versions, strict=True)
            ):
                close_summary(run, SummaryState.WAITING, "summary_text_changed", now)
                return
            if permitted_message_ids(session, work.schedule.definition, message_ids) != message_ids:
                disable_summary(row, "summary_sharing_off")
                close_summary(run, SummaryState.STOPPED, "summary_sharing_off", now)
                return
            if messages and retention is not None:
                oldest = min(item.at for item in messages)
                if oldest <= retention.cutoff(now):
                    close_summary(run, SummaryState.EXPIRED, "summary_expired", now)
                    return
                run.expires_at = min(run.expires_at, oldest + timedelta(days=retention.days))
            if prepared.expires_at is not None:
                run.expires_at = min(run.expires_at, prepared.expires_at)
            if run.expires_at <= now:
                close_summary(run, SummaryState.EXPIRED, "summary_expired", now)
                return
            run.covered = len(message_ids)
            run.not_stored, run.too_many, run.unsafe = (
                prepared.not_stored,
                prepared.too_many,
                prepared.unsafe,
            )
            if prepared.sequences is not None:
                run.sequences = dict(prepared.sequences)
            if not prepared.requests:
                omitted = bool(run.not_stored or run.too_many or run.unsafe)
                if omitted:
                    close_summary(run, SummaryState.INCOMPLETE, "summary_all_omitted", now)
                else:
                    close_summary(run, SummaryState.EMPTY, None, now)
                _reach(row, run)
                row.failures = 0
                return
            cost = sum(item.worst_case for item in prepared.requests)
            if (
                read_spending(session, now, SpendingPurpose.SUMMARY).month + cost
                > limits.month_limit
            ):
                close_summary(run, SummaryState.WAITING, "summary_budget_exhausted", now)
                return
            session.add(
                AnalysisSpendRow(
                    run_id=run.id,
                    purpose=SpendingPurpose.SUMMARY,
                    started_at=now,
                    model=run.model,
                    reserved=cost,
                )
            )
            session.add_all(
                [
                    SummaryRequestRow(
                        run_id=run.id,
                        number=index,
                        state=TurnState.READY,
                        payload=item.payload,
                        worst_case=item.worst_case,
                    )
                    for index, item in enumerate(prepared.requests, start=1)
                ]
            )
            session.flush()
            session.add_all(
                SummaryMessageRow(
                    run_id=run.id, request_number=number, position=position, message_id=message_id
                )
                for number, request in enumerate(prepared.requests, start=1)
                for position, message_id in enumerate(request.messages, start=1)
            )
            run.state = SummaryState.QUEUED
            run.access_until = access
            run.deadline_at = now + SUMMARY_RUN_TIME

    def finish(self, id: str, result: dict[str, Any] | None, *, code: str | None = None) -> None:
        """Save checked content, or a failure code, after the last request has ended."""
        with self._database.session() as session:
            now = self._now()
            run = session.get(SummaryRunRow, id)
            if run is None:
                return
            row = session.get_one(SummaryScheduleRow, run.schedule_id, with_for_update=True)
            session.refresh(run, with_for_update=True)
            if run.state != SummaryState.WORKING:
                return
            turns = self._requests(session, id)
            cost = sum(turn.cost or 0 for turn in turns)
            settle_cost(session, id, cost, now)
            code = run.code or code
            if now >= run.expires_at:
                _reach_sent(session, row, run, [turn.number for turn in turns if turn.sent_at])
                close_summary(run, SummaryState.EXPIRED, "summary_expired", now)
                for turn in turns:
                    session.delete(turn)
                return
            if (
                result is not None
                and code is None
                and all(turn.state == TurnState.ANSWERED for turn in turns)
            ):
                close_summary(run, SummaryState.COMPLETED, None, now)
                run.result = result
                _reach(row, run)
                row.failures = 0
                return
            waiting = code in _WAITING
            state = SummaryState.WAITING if waiting else SummaryState.FAILED
            if result is not None:
                run.result = result
                state = SummaryState.INCOMPLETE
            close_summary(run, state, code or "invalid_summary_reply", now)
            _reach_sent(session, row, run, [turn.number for turn in turns if turn.sent_at])
            for turn in turns:
                if turn.sent_at is None:
                    session.delete(turn)
            if not waiting:
                row.failures += 1
                if row.failures >= 3:
                    disable_summary(row, "summary_repeated_failures")

    def finish_conversations(self, id: str) -> None:
        try:
            checked, code = check_conversation_replies(self._database, id)
        except AnalysisError as error:
            self.finish(id, None, code=error.code)
        except OutboundRefused:
            self.finish(id, None, code="invalid_summary_reply")
        else:
            self.finish(id, checked, code=code)

    def finish_next_conversation(self) -> bool:
        """Find a reply that awaits the app's checks."""
        with self._database.session() as session:
            id = session.scalar(
                select(SummaryRunRow.id)
                .join(SummaryScheduleRow, SummaryScheduleRow.id == SummaryRunRow.schedule_id)
                .where(
                    SummaryRunRow.state == SummaryState.WORKING,
                    SummaryScheduleRow.definition["kind"].astext.in_(CONVERSATION_SUMMARIES),
                )
                .order_by(SummaryRunRow.created_at, SummaryRunRow.id)
                .limit(1)
            )
        if id is None:
            return False
        self.finish_conversations(id)
        return True

    def expire_interrupted_work(self) -> int:
        """Release the sender slot when a claim stalls or its access expires."""
        with self._database.session() as session:
            now = self._now()
            candidates = session.execute(
                select(SummaryRunRow.id, SummaryRunRow.schedule_id)
                .where(
                    SummaryRunRow.state.in_(ACTIVE_SUMMARIES),
                    or_(
                        SummaryRunRow.deadline_at <= now,
                        SummaryRunRow.expires_at <= now,
                        SummaryRunRow.access_until <= now,
                    ),
                )
                .order_by(SummaryRunRow.schedule_id, SummaryRunRow.id)
            ).all()
            count = 0
            for id, schedule_id in candidates:
                schedule = session.get(SummaryScheduleRow, schedule_id, with_for_update=True)
                run = session.get(SummaryRunRow, id, with_for_update=True)
                if schedule is None or run is None or run.state not in ACTIVE_SUMMARIES:
                    continue
                if run.access_until is not None and run.access_until <= now:
                    disable_summary(schedule, "summary_access_changed")
                    stop_summary(session, run, SummaryState.STOPPED, "summary_access_changed", now)
                    count += 1
                    continue
                if run.expires_at <= now:
                    sent = [turn.number for turn in self._requests(session, run.id) if turn.sent_at]
                    _reach_sent(session, schedule, run, sent)
                    stop_summary(session, run, SummaryState.EXPIRED, "summary_expired", now)
                    count += 1
                    continue
                # Preparation can extend the deadline while the sweep waits for the row lock.
                if run.deadline_at > now:
                    continue
                requests = self._requests(session, run.id)
                sent = [turn.number for turn in requests if turn.sent_at]
                if schedule.definition["kind"] in CONVERSATION_SUMMARIES and any(
                    turn.state == TurnState.ANSWERED for turn in requests
                ):
                    if run.state != SummaryState.WORKING:
                        for turn in requests:
                            if turn.state == TurnState.SENT:
                                turn.state, turn.cost = TurnState.FAILED, turn.worst_case
                                turn.code = "model_outcome_unknown"
                        run.state, run.code = SummaryState.WORKING, "summary_timed_out"
                        count += 1
                    continue
                state = SummaryState.FAILED if sent else SummaryState.WAITING
                _reach_sent(session, schedule, run, sent)
                stop_summary(session, run, state, "summary_timed_out", now)
                if sent:
                    schedule.failures += 1
                    if schedule.failures >= 3:
                        disable_summary(schedule, "summary_repeated_failures")
                count += 1
            return count

    def history(self, id: str, owner: str, limit: int = 30) -> tuple[SummaryRun, ...]:
        with self._database.session() as session:
            row = session.get(SummaryScheduleRow, id)
            if row is None or row.owner != owner:
                raise AnalysisError("summary_not_found", 404)
            definition = from_json(SummaryDefinition, row.definition)
            now = self._now()
            _summary_access(session, owner, definition.kind, now, sending=False)
            return tuple(
                _history(run, now)
                for run in session.scalars(
                    select(SummaryRunRow)
                    .where(SummaryRunRow.schedule_id == id)
                    .order_by(SummaryRunRow.created_at.desc(), SummaryRunRow.id.desc())
                    .limit(limit)
                )
            )

    @staticmethod
    def _message_rows(session: Session, ids: set[str]) -> tuple[tuple[MessageRow, str], ...]:
        if not ids:
            return ()
        return tuple(
            (row, body)
            for row, body in session.execute(
                select(MessageRow, MessageTextRow.body)
                .join(MessageTextRow, MessageTextRow.message_id == MessageRow.id)
                .where(MessageRow.id.in_(ids), MessageRow.text_state == TextState.STORED)
                .order_by(MessageRow.id)
                .with_for_update(of=MessageRow.__table__, read=True)
            )
        )

    @staticmethod
    def _requests(session: Session, id: str) -> list[SummaryRequestRow]:
        return list(
            session.scalars(
                select(SummaryRequestRow)
                .where(SummaryRequestRow.run_id == id)
                .order_by(SummaryRequestRow.number)
            )
        )


_WAITING = {
    "analysis_disabled",
    "provider_not_configured",
    "provider_key_unusable",
    "analysis_settings_changed",
    "model_database_unavailable",
    "model_sender_stopped",
    "storage_limited",
    "summary_budget_exhausted",
    "summary_clock_paused",
}
