"""Send prepared summary requests from the connector role in the fictional fixture."""

from bunnyui.domain.analysis_runs import KeyState, ModelError, Reply, SpendingPurpose, TurnState
from bunnyui.domain.rule_schedule import clock_stepped_back
from bunnyui.domain.summaries import SummaryState
from bunnyui.ports.analysis import ModelRequest, SealedProviderKey
from bunnyui.storage.analysis_spending import read_settings, read_spending
from bunnyui.storage.analysis_tables import AnalysisSettingsRow, AnalysisSpendRow
from bunnyui.storage.model_requests import LOST_AFTER, PostgresModelRequests, storable_reply
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.rule_tables import RuleRuntimeRow
from bunnyui.storage.summary_tables import SummaryRequestRow, SummaryRunRow, SummarySettingsRow
from bunnyui.storage.weather import storage_limited
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session


def _move(session: Session, id: str, state: SummaryState, code: str | None = None) -> None:
    session.execute(
        update(SummaryRunRow).where(SummaryRunRow.id == id).values(state=state, code=code)
    )


def _state(session: Session, id: str) -> str | None:
    return session.scalar(
        select(SummaryRunRow.state).where(SummaryRunRow.id == id).with_for_update()
    )


class PostgresSummaryRequests(PostgresModelRequests):
    def next_request(self) -> ModelRequest | None:
        with self._database.session() as session:
            if not session.get_one(RuntimeState, 1).fixture_mode:
                return None
            now = self._clock()
            found = session.execute(
                select(SummaryRunRow.id, SummaryRequestRow.number)
                .join(SummaryRequestRow, SummaryRequestRow.run_id == SummaryRunRow.id)
                .where(
                    SummaryRunRow.state == SummaryState.QUEUED,
                    SummaryRunRow.deadline_at > now,
                    SummaryRunRow.expires_at > now,
                    or_(SummaryRunRow.access_until.is_(None), SummaryRunRow.access_until > now),
                    SummaryRequestRow.state == TurnState.READY,
                )
                .order_by(SummaryRunRow.created_at, SummaryRequestRow.number)
                .limit(1)
                .with_for_update(of=SummaryRunRow.__table__, skip_locked=True)
            ).one_or_none()
            if found is None:
                return None
            id, number = found
            request = session.get_one(SummaryRequestRow, (id, number), with_for_update=True)
            if request.state != TurnState.READY:
                return None
            request.state, request.sent_at = TurnState.SENT, now
            _move(session, id, SummaryState.ASKING)
            return ModelRequest(id, number, request.payload, True)

    def permit(self, request: ModelRequest) -> SealedProviderKey:
        with self._database.session("REPEATABLE READ") as session:
            now = self._clock()
            if not request.fixture_mode or not session.get_one(RuntimeState, 1).fixture_mode:
                raise ModelError("summary_fixture_required", charged=False, sent=False)
            # Access, sharing, and text changes cancel the affected requests in the
            # transaction that makes the change. Check that state before each attempt.
            permitted = session.scalar(
                select(SummaryRunRow.model)
                .join(SummaryRequestRow, SummaryRequestRow.run_id == SummaryRunRow.id)
                .join(AnalysisSpendRow, AnalysisSpendRow.run_id == SummaryRunRow.id)
                .where(
                    SummaryRunRow.id == request.run_id,
                    SummaryRunRow.state == SummaryState.ASKING,
                    SummaryRunRow.deadline_at > now,
                    SummaryRunRow.expires_at > now,
                    or_(SummaryRunRow.access_until.is_(None), SummaryRunRow.access_until > now),
                    SummaryRequestRow.number == request.number,
                    SummaryRequestRow.state == TurnState.SENT,
                    SummaryRequestRow.payload == request.payload,
                    AnalysisSpendRow.purpose == SpendingPurpose.SUMMARY,
                    AnalysisSpendRow.settled_at.is_(None),
                    AnalysisSpendRow.reserved >= SummaryRequestRow.worst_case,
                )
            )
            if permitted is None:
                raise ModelError("summary_request_stopped", charged=False, sent=False)
            settings = read_settings(session.get(AnalysisSettingsRow, 1))
            if settings.model != permitted:
                raise ModelError("analysis_settings_changed", charged=False, sent=False)
            if storage_limited(session):
                raise ModelError("storage_limited", charged=False, sent=False)
            clock = session.get_one(RuleRuntimeRow, 1)
            if clock.clock_paused_at is not None or clock_stepped_back(now, clock.seen_at):
                raise ModelError("summary_clock_paused", charged=False, sent=False)
            limit = session.get_one(SummarySettingsRow, 1).month_limit
            if read_spending(session, now, SpendingPurpose.SUMMARY).month > limit:
                raise ModelError("summary_budget_exhausted", charged=False, sent=False)
            return SealedProviderKey(0, KeyState.MISSING)

    def record(self, request: ModelRequest, result: Reply | ModelError) -> None:
        with self._database.session() as session:
            if _state(session, request.run_id) != SummaryState.ASKING:
                return
            turn = session.get(
                SummaryRequestRow, (request.run_id, request.number), with_for_update=True
            )
            if turn is None or turn.state != TurnState.SENT:
                return
            if isinstance(result, ModelError):
                turn.state, turn.code = TurnState.FAILED, result.code
                turn.cost = turn.worst_case if result.charged else 0
                if not result.sent:
                    turn.sent_at = None
                _move(session, request.run_id, SummaryState.WORKING, result.code)
                return
            turn.state, turn.reply = TurnState.ANSWERED, storable_reply(result.message)
            turn.cost = turn.worst_case if result.cost is None else result.cost
            another = session.scalar(
                select(SummaryRequestRow.number)
                .where(
                    SummaryRequestRow.run_id == request.run_id,
                    SummaryRequestRow.state == TurnState.READY,
                    SummaryRequestRow.number != request.number,
                )
                .limit(1)
            )
            _move(
                session,
                request.run_id,
                SummaryState.WORKING if another is None else SummaryState.QUEUED,
            )

    def recover(self) -> int:
        with self._database.session() as session:
            lost = session.execute(
                select(SummaryRunRow.id, SummaryRequestRow.number)
                .join(SummaryRequestRow, SummaryRequestRow.run_id == SummaryRunRow.id)
                .where(
                    SummaryRunRow.state == SummaryState.ASKING,
                    SummaryRequestRow.state == TurnState.SENT,
                    SummaryRequestRow.sent_at <= self._clock() - LOST_AFTER,
                )
                .with_for_update(of=SummaryRunRow.__table__, skip_locked=True)
            ).all()
            recovered = 0
            for id, number in lost:
                request = session.get_one(SummaryRequestRow, (id, number), with_for_update=True)
                if request.state != TurnState.SENT:
                    continue
                request.state, request.cost = TurnState.FAILED, request.worst_case
                request.code = "model_outcome_unknown"
                _move(session, id, SummaryState.WORKING, request.code)
                recovered += 1
            return recovered
