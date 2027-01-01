"""Durable questions: each step is stored, each limit holds, and nothing is sent twice."""

import json
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.analysis_runs import (
    MICRO,
    PREVIEW_LIFETIME,
    RUN_TIME,
    THREAD_LIFETIME,
    Budgets,
    KeyState,
    KeyStatus,
    ModelError,
    Run,
    RunState,
    TurnState,
)
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.observations import utc_now
from bunnyui.services.analysis_runs import owner_of
from bunnyui.storage import analysis_runs as run_storage
from bunnyui.storage.analysis_maintenance import sweep_analysis
from bunnyui.storage.analysis_runs import LEASE, MAX_ATTEMPTS
from bunnyui.storage.analysis_tables import (
    AnalysisRunRow,
    AnalysisSpendRow,
    AnalysisThreadRow,
    AnalysisTurnRow,
)
from bunnyui.storage.model_requests import LOST_AFTER
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.retention_tables import MaintenanceStateRow
from bunnyui.storage.source_tables import SourceSettingsRow
from sqlalchemy import event, func, select, text, update

from backend.tests.analysis.desk import Desk, answer, answered, called, past_october, snapshot
from backend.tests.analysis.test_mesh_facts import at, settings
from backend.tests.retention.support import NODE, SOURCE

pytestmark = pytest.mark.integration
ALL = ("observe:read", "analysis:use", "analysis:cloud")


def refused(code: str, call: Callable[[], object]) -> None:
    with pytest.raises((AnalysisError, AuthError)) as caught:
        call()
    assert caught.value.code == code


def send(desk: Desk) -> bool:
    return desk.sender.send_once(Event())


def stored(desk: Desk, by: Principal, id: str) -> Run:
    """Read a run whose caller can have lost its access."""
    return desk.repository.run(owner_of(by), id)[1]


def expiring(desk: Desk, **lifetime: float) -> Principal:
    _, token = desk.auth.issue_credential(
        desk.owner,
        name="Fictional",
        scopes=ALL,
        expires_at=utc_now() + timedelta(**lifetime),
        key=str(uuid4()),
    )
    return desk.auth.authenticate(f"Bearer {token}", None)


class Held:
    """Hold back the end of each start, after it changed the run and before its commit."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.reached, self.release = Event(), Event()
        original = run_storage.record_audit

        def record(session: Any, now: Any, actor: str, action: str, *rest: Any) -> None:
            original(session, now, actor, action, *rest)
            if action == "analysis.run.start":
                session.flush()
                self.reached.set()
                assert self.release.wait(20)

        monkeypatch.setattr(run_storage, "record_audit", record)

    def while_starting(
        self, start: Callable[[], object], other: Callable[[], object]
    ) -> tuple[Future[object], Future[object]]:
        """Begin another change during a start, and end the start only when that one waits."""
        with ThreadPoolExecutor(2) as pool:
            starting = pool.submit(start)
            assert self.reached.wait(20)
            following = pool.submit(other)
            try:
                with pytest.raises(TimeoutError):
                    following.result(0.5)
            finally:
                self.release.set()
        return starting, following


def test_a_question_becomes_a_checked_answer(desk: Desk) -> None:
    preview = desk.preview("How many nodes were heard?")
    assert desk.provider.seen == []
    assert preview.state is RunState.DRAFT
    started = desk.questions.start(desk.owner, preview.id)[1]
    assert (started.state, started.reserved) == (RunState.QUEUED, MICRO)
    assert desk.repository.standing().spending.day == MICRO

    desk.provider.replies = [called(snapshot(), cost=2_000), answered(cost=3_000)]
    ended = desk.finish(started)

    assert (ended.state, ended.code) == (RunState.COMPLETED, None)
    assert ended.answer is not None and ended.answer.summary == "The sources heard [[E1]] nodes."
    # What left is what the person saw, and what is stored.
    assert desk.provider.seen[0] == preview.turns[0].payload
    assert desk.provider.seen == [turn.payload for turn in ended.turns]
    assert [turn.state for turn in ended.turns] == [TurnState.ANSWERED] * 2
    assert (ended.cost, ended.tool_calls) == (5_000, 1)
    assert desk.spent(ended.id) == 5_000
    assert desk.repository.standing().spending.day == 5_000
    assert [turn.served_by for turn in ended.turns] == ["Fictional host"] * 2


def test_a_preview_works_without_a_provider_and_a_start_does_not(desk: Desk) -> None:
    run = desk.preview()
    states = (
        (KeyState.REFUSED, "provider_key_unusable"),
        (KeyState.NO_LIMIT, "provider_key_unusable"),
        (KeyState.EXHAUSTED, "provider_key_unusable"),
        (KeyState.UNREADABLE, "provider_key_unusable"),
        (KeyState.UNCHECKED, "provider_key_unusable"),
    )
    key = desk.requests.sealed_key().revision
    for state, code in states:
        desk.requests.report_key(key, KeyStatus(state))
        refused(code, lambda: desk.questions.start(desk.owner, run.id))
    desk.requests.report_key(key, KeyStatus(KeyState.USABLE))
    desk.limit(Budgets(), enabled=False)
    refused("analysis_disabled", lambda: desk.questions.start(desk.owner, run.id))
    revision = desk.repository.standing().settings.revision
    desk.settings.delete_key(desk.owner, revision, str(uuid4()))
    refused("provider_not_configured", lambda: desk.questions.start(desk.owner, run.id))
    assert desk.preview().state is RunState.DRAFT
    assert desk.repository.standing().spending.day == 0
    assert desk.provider.seen == [] and not send(desk)


def test_a_repeated_start_starts_once(desk: Desk) -> None:
    run = desk.preview()
    first = desk.questions.start(desk.owner, run.id)[1]
    assert desk.questions.start(desk.owner, run.id)[1] == first
    desk.finish(first)
    assert desk.questions.start(desk.owner, run.id)[1].state is RunState.COMPLETED
    assert len(desk.provider.seen) == 1


def test_parallel_starts_never_pass_a_budget(desk: Desk) -> None:
    # The day has room for one question, whichever caller comes first.
    desk.limit(Budgets(MICRO, MICRO + MICRO // 2, 25 * MICRO))
    callers = [desk.caller(*ALL) for _ in range(4)]
    runs = [desk.preview(by=caller) for caller in callers]
    together = Barrier(len(callers))

    def start(index: int) -> str:
        together.wait(10)
        try:
            return desk.questions.start(callers[index], runs[index].id)[1].state
        except AnalysisError as error:
            return error.code

    with ThreadPoolExecutor(len(callers)) as pool:
        results = sorted(pool.map(start, range(len(callers))))
    assert results == ["analysis_budget_exhausted"] * 3 + ["queued"]
    assert desk.repository.standing().spending.day == MICRO


def test_a_budget_starts_again_with_the_utc_day_and_month(desk: Desk) -> None:
    desk.limit(Budgets(MICRO, MICRO, 2 * MICRO))
    desk.clock.now = past_october(desk.clock.now, day=29, hour=23, minute=50)
    desk.provider.replies = [answered(cost=None)]
    first = desk.finish(desk.start())
    # Nobody reported this cost, so it counts at its highest value.
    assert first.cost == first.turns[0].worst_case == desk.spent(first.id)
    refused("analysis_budget_exhausted", desk.start)
    desk.clock.forward(minutes=11)
    desk.provider.replies = [answered(cost=MICRO)]
    desk.finish(desk.start())
    # On the 31st the day is empty, and the month has no room.
    desk.clock.forward(days=1)
    refused("analysis_budget_exhausted", desk.start)
    desk.clock.forward(days=1)
    assert desk.clock.now.day == 1
    desk.finish(desk.start())


def test_a_question_that_could_cost_more_than_its_limit_does_not_start(desk: Desk) -> None:
    desk.limit(Budgets(10_000, MICRO, MICRO))
    refused("analysis_budget_too_small", desk.start)
    assert desk.repository.standing().spending.day == 0


def test_the_budget_of_a_run_ends_it_before_the_next_request(desk: Desk) -> None:
    ceiling = desk.preview().turns[0].worst_case
    desk.limit(Budgets(ceiling + 1_000, MICRO, MICRO))
    desk.provider.replies = [called(snapshot(), cost=ceiling)]
    ended = desk.finish(desk.start())
    assert (ended.state, ended.code) == (RunState.INCOMPLETE, "analysis_run_budget_reached")
    assert len(desk.provider.seen) == 1
    # The facts that were calculated for it remain.
    assert len(ended.evidence.results) == 2


def test_two_senders_send_one_request_once(desk: Desk) -> None:
    runs = [desk.start(by=desk.caller(*ALL)) for _ in range(3)]
    together = Barrier(6)

    def work(_: int) -> bool:
        sender = desk.sender
        together.wait(10)
        return sender.send_once(Event())

    with ThreadPoolExecutor(6) as pool:
        assert sum(pool.map(work, range(6))) == 3
    assert len(desk.provider.seen) == len(runs) == 3


def test_two_runners_answer_one_reply_once(desk: Desk) -> None:
    run = desk.start()
    desk.provider.replies = [called(snapshot())]
    assert send(desk)
    claimed = desk.repository.claim()
    assert claimed is not None
    assert desk.repository.claim() is None
    assert not desk.questions.work()
    # The first runner stops. Its lease ends, and another one continues.
    desk.clock.forward(seconds=LEASE.total_seconds() + 1)
    assert desk.questions.work()
    assert desk.run(run.id).state is RunState.QUEUED
    # The late result of the first runner changes nothing.
    step = desk.questions._next(*claimed)  # pyright: ignore[reportPrivateUsage]
    assert not desk.repository.advance(claimed[1], step)
    assert len(desk.run(run.id).turns) == 2


def test_a_runner_that_lost_its_lease_stores_nothing(desk: Desk) -> None:
    """The first runner is only slow, and its result arrives while the second one works."""
    run = desk.start()
    desk.provider.replies = [called(snapshot())]
    assert send(desk)
    first = desk.repository.claim()
    desk.clock.forward(seconds=LEASE.total_seconds() + 1)
    second = desk.repository.claim()
    assert first is not None and second is not None
    late, present = (
        desk.questions._next(*claimed)  # pyright: ignore[reportPrivateUsage]
        for claimed in (first, second)
    )
    assert not desk.repository.advance(first[1], late)
    assert desk.run(run.id).state is RunState.WORKING
    assert desk.repository.advance(second[1], present)
    assert len(desk.run(run.id).turns) == 2


def test_a_step_that_always_fails_ends_the_run(desk: Desk) -> None:
    run = desk.start()
    assert send(desk)
    for _ in range(MAX_ATTEMPTS):
        assert desk.repository.claim() is not None
        desk.clock.forward(seconds=LEASE.total_seconds() + 1)
    assert desk.repository.claim() is None
    ended = desk.run(run.id)
    assert (ended.state, ended.code) == (RunState.FAILED, "analysis_failed")
    assert desk.spent(run.id) == 1_000


def test_a_request_that_left_before_a_stop_is_never_sent_again(desk: Desk) -> None:
    run = desk.start()
    taken = desk.requests.next_request()
    assert taken is not None
    # The process stops here. Nobody knows whether the request arrived.
    assert not send(desk)
    desk.clock.forward(seconds=LOST_AFTER.total_seconds() - 1)
    assert desk.requests.recover() == 0
    desk.clock.forward(seconds=2)
    desk.sender.upkeep()
    ended = desk.run(run.id)
    assert (ended.state, ended.code) == (RunState.FAILED, "model_outcome_unknown")
    assert desk.spent(run.id) == ended.turns[0].worst_case > 0
    # A late result of the stopped process changes neither the run nor its cost.
    desk.requests.record(taken, answered())
    assert desk.run(run.id) == ended
    assert not send(desk) and desk.provider.seen == []


def test_a_canceled_question_sends_nothing(desk: Desk) -> None:
    run = desk.start()
    canceled = desk.questions.cancel(desk.owner, run.id)[1]
    assert (canceled.state, canceled.cost) == (RunState.CANCELED, 0)
    assert desk.spent(run.id) == 0
    assert not send(desk) and desk.provider.seen == []
    assert desk.questions.cancel(desk.owner, run.id)[1] == canceled


def test_a_cancel_during_a_request_keeps_its_cost_and_not_its_reply(desk: Desk) -> None:
    run = desk.start()
    desk.provider.answers.clear()
    with ThreadPoolExecutor(1) as pool:
        sending = pool.submit(send, desk)
        while not desk.provider.seen:
            pass
        assert desk.questions.cancel(desk.owner, run.id)[1].state is RunState.CANCELED
        # The cost is unknown while the request is open, so the reservation stays.
        assert desk.spent(run.id) is None
        assert desk.repository.standing().spending.day == MICRO
        desk.provider.answers.set()
        assert sending.result(10)
    ended = desk.run(run.id)
    assert (ended.state, ended.cost) == (RunState.CANCELED, 1_000)
    assert ended.turns[0].reply is None
    assert desk.spent(run.id) == 1_000
    assert not desk.questions.work()


def test_a_deleted_thread_leaves_only_its_cost(desk: Desk) -> None:
    run = desk.start()
    taken = desk.requests.next_request()
    assert taken is not None
    desk.questions.delete_thread(desk.owner, run.thread_id)
    assert desk.spent(run.id) == run.turns[0].worst_case
    desk.requests.record(taken, answered())
    with desk.database.session() as session:
        for table in (AnalysisThreadRow, AnalysisRunRow, AnalysisTurnRow):
            assert session.scalar(select(func.count()).select_from(table)) == 0
    refused("analysis_run_not_found", lambda: desk.run(run.id))


def test_a_run_that_waited_too_long_ends(desk: Desk) -> None:
    run = desk.start()
    desk.clock.forward(seconds=RUN_TIME.total_seconds() + 1)
    assert not send(desk)
    assert desk.questions.expire() == 1
    ended = desk.run(run.id)
    assert (ended.state, ended.code) == (RunState.INCOMPLETE, "analysis_timed_out")
    assert (desk.spent(run.id), desk.provider.seen) == (0, [])


def test_a_reply_after_the_deadline_starts_no_other_request(desk: Desk) -> None:
    run = desk.start()
    desk.provider.replies = [
        lambda _: desk.clock.forward(seconds=RUN_TIME.total_seconds() + 1) or called(snapshot())
    ]
    assert send(desk)
    desk.questions.work()
    assert desk.run(run.id).code == "analysis_timed_out"
    assert desk.spent(run.id) == 1_000


@pytest.mark.parametrize(
    ("error", "code", "charged"),
    [
        (ModelError("model_rate_limited", charged=False), "model_rate_limited", False),
        (ModelError("model_timed_out", charged=True), "model_timed_out", True),
        (RuntimeError("fictional failure"), "model_failed", True),
    ],
)
def test_a_failed_request_ends_the_run_with_an_honest_cost(
    desk: Desk, error: Exception, code: str, charged: bool
) -> None:
    desk.provider.replies = [error]
    ended = desk.finish(desk.start())
    assert (ended.state, ended.code) == (RunState.FAILED, code)
    assert ended.cost == desk.spent(ended.id) == (ended.turns[0].worst_case if charged else 0)


def test_a_free_refusal_is_tried_once_more(desk: Desk) -> None:
    busy = ModelError("model_rate_limited", charged=False, retry=True, after=0)
    desk.provider.replies = [busy, answered()]
    assert desk.finish(desk.start()).state is RunState.COMPLETED
    desk.provider.replies = [busy, busy]
    assert desk.finish(desk.start()).code == "model_rate_limited"
    assert len(desk.provider.seen) == 4


def test_a_change_of_the_settings_stops_a_waiting_request(desk: Desk) -> None:
    run = desk.start()
    desk.limit(Budgets(), enabled=False)
    assert not send(desk)
    ended = desk.run(run.id)
    assert (ended.state, ended.code, ended.cost) == (RunState.FAILED, "analysis_disabled", 0)
    assert (desk.spent(run.id), desk.provider.seen) == (0, [])


def test_each_caller_sees_only_its_own_questions(desk: Desk) -> None:
    caller, other = desk.caller(*ALL), desk.caller(*ALL)
    run = desk.start(by=caller)
    for stranger in (other, desk.owner):
        assert desk.questions.threads(stranger) == ()
        refused("analysis_run_not_found", lambda who=stranger: desk.run(run.id, who))
        refused("analysis_run_not_found", lambda who=stranger: desk.questions.cancel(who, run.id))
        refused("analysis_run_not_found", lambda who=stranger: desk.questions.start(who, run.id))
        refused(
            "analysis_thread_not_found",
            lambda who=stranger: desk.questions.delete_thread(who, run.thread_id),
        )
    assert [item.id for item in desk.questions.threads(caller)] == [run.thread_id]


def test_the_turns_and_tool_calls_of_a_run_are_limited(desk: Desk) -> None:
    desk.provider.replies = [called(snapshot(), cost=0) for _ in range(9)]
    ended = desk.finish(desk.start())
    assert (ended.state, ended.code) == (RunState.INCOMPLETE, "analysis_no_answer")
    assert len(ended.turns) == len(desk.provider.seen) == 6
    # The last request says that only an answer helps.
    last = json.loads(desk.provider.seen[-1])["messages"][-1]
    assert last["role"] == "user" and "Submit the answer now" in last["content"]

    desk.provider.replies = [called(*[snapshot()] * 15), answered()]
    ended = desk.finish(desk.start())
    assert (ended.state, ended.tool_calls) == (RunState.COMPLETED, 12)
    results = [
        json.loads(item["content"])
        for item in json.loads(desk.provider.seen[-1])["messages"]
        if item["role"] == "tool"
    ]
    assert len(results) == 15
    assert ["error" in result for result in results] == [False] * 12 + [True] * 3


def test_a_wrong_answer_gets_one_correction(desk: Desk) -> None:
    wrong = answered(summary="The sources heard 97 nodes.", cost=0)
    desk.provider.replies = [wrong, answered()]
    fixed = desk.finish(desk.start())
    assert (fixed.state, fixed.repairs) == (RunState.COMPLETED, 1)
    desk.provider.replies = [wrong, wrong, answered()]
    ended = desk.finish(desk.start())
    assert (ended.state, ended.code) == (RunState.INCOMPLETE, "analysis_answer_refused")
    assert ended.answer is None and ended.problems
    assert len(desk.provider.replies) == 1


def test_fields_that_a_model_invents_never_go_back_to_it(desk: Desk) -> None:
    """The last search refuses an unknown field, which must not end a run by itself."""
    invented = {"since": None, "until": None, "node": None, "why": "hidden"}
    desk.provider.replies = [
        called(("get_mesh_snapshot", invented), cost=0),
        answered(summary="The sources heard 97 nodes.", summary_check="hidden", cost=0),
        answered(),
    ]
    ended = desk.finish(desk.start())
    assert (ended.state, ended.repairs) == (RunState.COMPLETED, 1)
    assert "Use exactly the arguments of the schema." in desk.provider.seen[1]
    assert "97 nodes" in desk.provider.seen[2]
    assert "hidden" not in "".join(desk.provider.seen)


@pytest.mark.parametrize(
    "message",
    [
        {"content": "The mesh is healthy."},
        {"tool_calls": "none"},
        {"tool_calls": [None, {"function": None}, {"function": {"name": 7}}]},
        {"tool_calls": [{"function": {"name": "delete_everything", "arguments": "{}"}}]},
        {},
    ],
)
def test_a_reply_without_a_usable_call_gets_one_correction(
    desk: Desk, message: dict[str, Any]
) -> None:
    from bunnyui.domain.analysis_runs import Reply

    desk.provider.replies = [Reply(message, 0), Reply(message, 0)]
    ended = desk.finish(desk.start())
    assert (ended.state, ended.code) == (RunState.INCOMPLETE, "analysis_no_answer")
    assert len(desk.provider.seen) == 2
    # What a model wrote outside of an accepted call goes neither to a person nor back to it.
    assert "delete_everything" not in desk.provider.seen[1]
    assert "healthy" not in desk.provider.seen[1].split("Is the mesh healthy?")[1]


def test_a_later_question_keeps_the_aliases_and_the_scope(desk: Desk) -> None:
    first = desk.finish(desk.start())
    desk.clock.forward(minutes=5)
    later = desk.start(desk.ask("And before that?", thread_id=first.thread_id, keep_scope=True))
    assert later.scope == first.scope
    ended = desk.finish(later)
    thread = desk.questions.thread(desk.owner, first.thread_id)
    assert [run.id for run in thread.runs] == [first.id, ended.id]
    messages = json.loads(desk.provider.seen[-1])["messages"]
    assert [item["role"] for item in messages] == ["system", "user", "assistant", "user"]
    assert "Is the mesh healthy?" in messages[1]["content"]
    # The old value is a text now. It is no evidence for the new answer.
    assert messages[2]["content"].startswith("The sources heard 1 node")
    refused(
        "analysis_thread_not_found",
        lambda: desk.preview(desk.ask(thread_id=str(uuid4()))),
    )


def test_one_thread_runs_one_question_at_a_time(desk: Desk) -> None:
    first = desk.start()
    refused(
        "analysis_run_active",
        lambda: desk.preview(desk.ask(thread_id=first.thread_id, keep_scope=True)),
    )
    desk.finish(first)
    # Two previews of one thread are possible, and only one of them can run.
    previews = [
        desk.preview(desk.ask(thread_id=first.thread_id, keep_scope=True)) for _ in range(2)
    ]
    desk.questions.start(desk.owner, previews[0].id)
    refused("analysis_run_active", lambda: desk.questions.start(desk.owner, previews[1].id))


def test_a_caller_and_the_installation_have_a_limit_of_open_questions(desk: Desk) -> None:
    desk.limit(Budgets(MICRO, 100 * MICRO, 100 * MICRO))
    for _ in range(2):
        desk.start()
    refused("too_many_analysis_runs", desk.start)
    for caller in [desk.caller(*ALL) for _ in range(2)]:
        for _ in range(2):
            desk.start(by=caller)
    refused("too_many_analysis_runs", lambda: desk.start(by=desk.caller(*ALL)))


def test_only_the_latest_previews_stay(desk: Desk) -> None:
    runs = [desk.preview(f"Question {number}?") for number in range(7)]
    refused("analysis_run_not_found", lambda: desk.run(runs[1].id))
    assert desk.run(runs[2].id).state is RunState.DRAFT
    with desk.database.session() as session:
        assert session.scalar(select(func.count()).select_from(AnalysisThreadRow)) == 5
    # Another preview does not take away a question that ran.
    kept = desk.finish(desk.start())
    for _ in range(6):
        desk.preview()
    assert desk.run(kept.id).state is RunState.COMPLETED


def test_a_preview_and_a_thread_end_on_time(desk: Desk) -> None:
    preview, kept = desk.preview(), desk.finish(desk.start())
    draft = desk.preview(desk.ask(thread_id=kept.thread_id, keep_scope=True))

    def sweep() -> int:
        with desk.database.session() as session:
            return sweep_analysis(session, desk.clock())

    def left() -> tuple[set[str], set[str], int]:
        """List the runs, the runs with a stored request, and the number of spending records."""
        with desk.database.session() as session:
            spending = session.scalar(select(func.count()).select_from(AnalysisSpendRow)) or 0
            turns = set(session.scalars(select(AnalysisTurnRow.run_id)))
            return set(session.scalars(select(AnalysisRunRow.id))), turns, spending

    assert sweep() == 0
    desk.clock.forward(seconds=PREVIEW_LIFETIME.total_seconds())
    refused("analysis_run_not_found", lambda: desk.questions.start(desk.owner, preview.id))
    refused("analysis_preview_expired", lambda: desk.questions.start(desk.owner, draft.id))
    assert sweep() > 0
    assert left() == ({kept.id}, {kept.id}, 1)
    desk.clock.now = kept.created_at + THREAD_LIFETIME - timedelta(minutes=1)
    assert sweep() == 0
    desk.clock.forward(minutes=2)
    # An expired thread is gone for a reader before the next sweep.
    assert desk.questions.threads(desk.owner) == ()
    refused("analysis_run_not_found", lambda: desk.run(kept.id))
    assert sweep() > 0
    # The record of the spending outlives the text.
    assert left() == (set(), set(), 1)
    desk.clock.forward(days=311)
    assert sweep() > 0
    assert left() == (set(), set(), 0)


def test_the_retention_also_removes_replaced_radio_settings(desk: Desk) -> None:
    with desk.database.session() as session:
        session.add_all([settings(SOURCE, hour, f"PRESET_{hour}") for hour in (1, 2, 5)])
        session.execute(update(MaintenanceStateRow).values(detail_floor=at(3)))
    with desk.database.session() as session:
        assert sweep_analysis(session, desk.clock()) == 1
        left = session.scalars(select(SourceSettingsRow.settings).order_by(SourceSettingsRow.since))
        # The settings that applied at the floor stay.
        assert list(left) == ["PRESET_2", "PRESET_5"]


def test_the_stored_problem_list_and_reply_accept_any_text(desk: Desk) -> None:
    odd = answer(summary="\x00\ud800 The sources heard [[E1]] nodes.")
    desk.provider.replies = [called(("submit_answer", odd), content="\x00\udfff"), answered()]
    ended: Run = desk.finish(desk.start())
    assert ended.state is RunState.COMPLETED


def test_a_name_that_is_learned_after_a_preview_stops_its_start(desk: Desk) -> None:
    preview = desk.preview("Is Fogbank healthy?")
    assert "Fogbank" in preview.turns[0].payload
    with desk.database.session() as session:
        session.get_one(NodeProjection, NODE).name = "Fogbank"
    refused("analysis_preview_expired", lambda: desk.questions.start(desk.owner, preview.id))
    assert desk.run(preview.id).state is RunState.DRAFT
    assert desk.repository.standing().spending.day == 0
    # A new preview protects the name, and it can start.
    assert desk.finish(desk.start("Is Fogbank healthy?")).state is RunState.COMPLETED
    assert "Fogbank" not in "".join(desk.provider.seen)


@pytest.mark.parametrize("access", ["credential", "session", "recovery", "restore"])
@pytest.mark.parametrize(
    ("stage", "cost"), [("first", 0), ("reply", 1_000), ("later", 1_000), ("sent", 2_000)]
)
def test_a_revocation_ends_the_open_questions(
    desk: Desk, access: str, stage: str, cost: int
) -> None:
    caller = desk.caller(*ALL) if access == "credential" else desk.owner
    run = desk.start(by=caller)
    desk.provider.replies = [called(snapshot())]
    if stage != "first":
        assert send(desk)
    if stage in {"later", "sent"}:
        assert desk.questions.work()
    taken = desk.requests.next_request() if stage == "sent" else None
    revoke = {
        "credential": lambda: desk.auth.revoke_credential(desk.owner, caller.id),
        "session": lambda: desk.auth.revoke_session(desk.owner, caller.id),
        "recovery": lambda: desk.auth.recover("another fictional password"),
        "restore": desk.auth.restore_revoke,
    }
    revoke[access]()
    ended = stored(desk, caller, run.id)
    assert (ended.state, ended.code) == (RunState.FAILED, "analysis_access_changed")
    # What already left has an unknown cost until its result is stored.
    assert desk.spent(run.id) == (None if stage == "sent" else cost)
    if taken is not None:
        desk.requests.record(taken, answered())
        assert desk.spent(run.id) == cost
    assert not send(desk) and not desk.questions.work()
    assert len(desk.provider.seen) == (0 if stage == "first" else 1)
    assert stored(desk, caller, run.id).state is RunState.FAILED


@pytest.mark.parametrize("later", [False, True])
def test_a_question_does_not_outlive_its_credential(desk: Desk, later: bool) -> None:
    caller = expiring(desk, minutes=2)
    run = desk.start(by=caller)
    if later:
        desk.provider.replies = [called(snapshot())]
        assert send(desk) and desk.questions.work()
    desk.clock.forward(minutes=3)
    assert not send(desk)
    assert desk.questions.expire() == 1
    ended = stored(desk, caller, run.id)
    assert (ended.state, ended.code) == (RunState.FAILED, "analysis_access_changed")
    assert (len(desk.provider.seen), desk.spent(run.id)) == ((1, 1_000) if later else (0, 0))


def test_a_credential_that_ends_before_the_next_step_starts_no_other_request(desk: Desk) -> None:
    run = desk.start(by=(caller := expiring(desk, minutes=2)))
    desk.provider.replies = [called(snapshot())]
    assert send(desk)
    desk.clock.forward(minutes=3)
    desk.questions.work()
    ended = stored(desk, caller, run.id)
    assert (ended.state, ended.code) == (RunState.FAILED, "analysis_access_changed")
    assert (len(ended.turns), desk.spent(run.id)) == (1, 1_000)


def test_a_revocation_during_a_start_ends_what_was_started(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    caller, owner = desk.caller(*ALL), desk.owner
    run = desk.preview(by=caller)
    starting, revoking = Held(monkeypatch).while_starting(
        lambda: desk.repository.start(owner_of(caller), run.id, f"credential:{caller.id}"),
        lambda: desk.auth.revoke_credential(owner, caller.id),
    )
    starting.result()
    revoking.result()
    ended = stored(desk, caller, run.id)
    assert (ended.state, ended.code) == (RunState.FAILED, "analysis_access_changed")
    assert not send(desk)


def test_a_new_preview_never_removes_a_question_that_starts(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = desk.owner
    oldest, *_ = [desk.preview(f"Question {number}?") for number in range(5)]
    starting, previewing = Held(monkeypatch).while_starting(
        lambda: desk.questions.start(owner, oldest.id), lambda: desk.preview("Another one?", owner)
    )
    starting.result()
    previewing.result()
    assert desk.run(oldest.id).state is RunState.QUEUED
    assert desk.finish(oldest).state is RunState.COMPLETED


@pytest.mark.parametrize("limit", ["drafts", "threads"])
def test_previews_that_arrive_together_keep_the_limits(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    if limit == "threads":
        monkeypatch.setattr(run_storage, "MAX_THREADS", 3)
    owner, together = desk.owner, Barrier(8)

    def preview(number: int) -> str:
        together.wait(10)
        try:
            return desk.preview(f"Question {number}?", owner).state
        except AnalysisError as error:
            return error.code

    with ThreadPoolExecutor(8) as pool:
        results = sorted(pool.map(preview, range(8)))
    kept = 3 if limit == "threads" else 5
    assert results == (
        ["analysis_thread_limit"] * 5 + ["draft"] * 3 if limit == "threads" else ["draft"] * 8
    )
    with desk.database.session() as session:
        for table in (AnalysisThreadRow, AnalysisRunRow):
            assert session.scalar(select(func.count()).select_from(table)) == kept


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_a_preview_expires_when_its_thread_continues_without_it(
    desk: Desk, order: tuple[int, int]
) -> None:
    first = desk.finish(desk.start())
    asked = desk.ask(thread_id=first.thread_id, keep_scope=True)
    previews = [desk.preview(asked) for _ in range(2)]
    used, left = (previews[index] for index in order)
    desk.finish(desk.questions.start(desk.owner, used.id)[1])
    # Its stored text does not contain the answer that the thread has now.
    refused("analysis_preview_expired", lambda: desk.questions.start(desk.owner, left.id))
    assert len(desk.provider.seen) == 2
    assert desk.finish(desk.start(asked)).state is RunState.COMPLETED


def test_only_questions_that_started_use_up_a_thread(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_storage, "MAX_THREAD_RUNS", 2)
    first = desk.finish(desk.start())
    asked = desk.ask(thread_id=first.thread_id, keep_scope=True)
    previews = [desk.preview(asked) for _ in range(24)]
    second = desk.questions.start(desk.owner, previews[-1].id)[1]
    assert desk.finish(second).state is RunState.COMPLETED
    refused("analysis_run_limit", lambda: desk.preview(asked))


def test_a_result_that_arrives_during_the_recovery_stays(desk: Desk) -> None:
    run = desk.start()
    assert desk.requests.next_request() is not None
    desk.clock.forward(seconds=LOST_AFTER.total_seconds() + 1)
    engine = desk.requests._database.engine  # pyright: ignore[reportPrivateUsage]

    seen: list[str] = []

    def store(_connection: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        locks_turn = "FOR UPDATE" in statement and "FROM analysis_turn" in statement
        if locks_turn and not seen:
            seen.append(statement)
            with desk.database.session() as session:
                session.execute(
                    update(AnalysisTurnRow).values(state=TurnState.ANSWERED.value, cost=1_000)
                )

    event.listen(engine, "before_cursor_execute", store)
    try:
        desk.requests.recover()
    finally:
        event.remove(engine, "before_cursor_execute", store)
    assert seen
    [turn] = desk.run(run.id).turns
    assert (turn.state, turn.cost, turn.code) == (TurnState.ANSWERED, 1_000, None)
    assert desk.run(run.id).code is None


def test_a_request_that_another_process_took_is_not_sent_again(desk: Desk) -> None:
    run = desk.start()
    engine = desk.requests._database.engine  # pyright: ignore[reportPrivateUsage]
    seen: list[str] = []

    def answer_first(_connection: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        locks_turn = "FOR UPDATE" in statement and "FROM analysis_turn" in statement
        if locks_turn and not seen:
            seen.append(statement)
            with desk.database.session() as session:
                session.execute(
                    update(AnalysisTurnRow).values(state=TurnState.ANSWERED.value, cost=1_000)
                )

    event.listen(engine, "before_cursor_execute", answer_first)
    try:
        assert not send(desk)
    finally:
        event.remove(engine, "before_cursor_execute", answer_first)
    assert seen and desk.provider.seen == []
    [turn] = desk.run(run.id).turns
    assert (turn.state, turn.cost, turn.sent_at) == (TurnState.ANSWERED, 1_000, None)


def test_a_settled_cost_stays_in_its_period(desk: Desk) -> None:
    desk.clock.now = past_october(desk.clock.now, day=31, hour=23, minute=58)
    desk.provider.replies = [answered(), called(snapshot()), answered()]
    ended, waiting = desk.finish(desk.start()), desk.start()
    assert desk.repository.standing().spending.month == MICRO + 1_000
    desk.clock.forward(minutes=3)
    # The open question can still spend, so its reservation counts in the new month.
    spending = desk.repository.standing().spending
    assert (spending.day, spending.month) == (MICRO, MICRO)
    desk.limit(Budgets(MICRO, MICRO + MICRO // 2, 2 * MICRO))
    refused("analysis_budget_exhausted", desk.start)
    assert desk.finish(waiting).cost == 2_000
    desk.questions.delete_thread(desk.owner, ended.thread_id)
    desk.questions.delete_thread(desk.owner, waiting.thread_id)
    spending = desk.repository.standing().spending
    assert (spending.day, spending.month) == (2_000, 2_000)


def test_a_restored_backup_sends_nothing_and_counts_in_full(desk: Desk) -> None:
    desk.limit(Budgets(MICRO, 10 * MICRO, 10 * MICRO))
    desk.provider.replies = [answered(), called(snapshot())]
    kept = desk.finish(desk.start())
    working = desk.start(by=(first := desk.caller(*ALL)))
    assert send(desk)
    sent = desk.start(by=first)
    assert desk.requests.next_request() is not None
    queued, preview = desk.start(by=(second := desk.caller(*ALL))), desk.preview(by=second)
    before = desk.repository.standing().settings

    desk.questions.restore()
    desk.auth.restore_revoke()

    for run, by in ((working, first), (sent, first), (queued, second)):
        ended = stored(desk, by, run.id)
        assert (ended.state, ended.code) == (RunState.FAILED, "analysis_restored")
        assert desk.spent(run.id) == run.reserved == MICRO
        assert all(turn.cost is not None for turn in ended.turns)
    assert stored(desk, second, queued.id).turns[0].code == "model_outcome_unknown"
    refused("analysis_run_not_found", lambda: stored(desk, second, preview.id))
    assert desk.repository.run("owner", kept.id)[1] == kept
    standing = desk.repository.standing()
    assert (standing.settings.enabled, standing.settings.budgets) == (False, before.budgets)
    assert standing.settings.revision == before.revision + 1
    assert standing.spending.day == 3 * MICRO + 1_000
    assert not send(desk) and not desk.questions.work()
    assert len(desk.provider.seen) == 2


@pytest.mark.parametrize("number", ["NaN", "1e999", "-Infinity"])
def test_arguments_that_cannot_be_repeated_are_refused(desk: Desk, number: str) -> None:
    broken = f'{{"since": null, "until": null, "node": {number}}}'
    desk.provider.replies = [called(("get_mesh_snapshot", broken)), answered()]
    ended = desk.finish(desk.start())
    assert (ended.state, ended.code) == (RunState.COMPLETED, None)
    assert "Use exactly the arguments of the schema." in desk.provider.seen[1]
    assert number not in desk.provider.seen[1]


def tools_of(payload: str) -> list[str]:
    return [tool["function"]["name"] for tool in json.loads(payload)["tools"]]


def test_a_tool_that_was_not_offered_does_not_run(desk: Desk) -> None:
    weather = ("get_weather_context", {"since": None, "until": None})
    desk.provider.replies = [called(weather), answered()]
    ended = desk.finish(desk.start())
    assert weather[0] not in tools_of(desk.provider.seen[0])
    assert (ended.state, ended.tool_calls) == (RunState.COMPLETED, 0)
    assert weather[0] not in desk.provider.seen[1]


@pytest.mark.parametrize(
    ("first", "calls"),
    [
        (called(("submit_answer", answer(summary="The sources heard 97 nodes."))), 0),
        (called(), 0),
        (called(*[snapshot()] * 12), 12),
    ],
    ids=["refused answer", "no answer", "last request"],
)
def test_only_an_answer_counts_after_the_last_correction(
    desk: Desk, first: Any, calls: int
) -> None:
    desk.provider.replies = [first, called(snapshot()), answered(), answered()]
    ended = desk.finish(desk.start())
    assert tools_of(desk.provider.seen[1]) == ["submit_answer"]
    assert ended.tool_calls == calls
    if calls:
        # The limit of the tool calls was reached, and one correction is left.
        assert ended.state is RunState.COMPLETED
    else:
        assert (ended.state, ended.code) == (RunState.INCOMPLETE, "analysis_no_answer")
        assert len(desk.provider.seen) == 2


def test_a_question_can_neither_send_nor_change_anything(desk: Desk) -> None:
    def contents() -> dict[str, list[str]]:
        with desk.database.session() as session:
            tables = session.scalars(
                text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
            ).all()
            return {
                table: sorted(session.scalars(text(f'SELECT to_jsonb(t)::text FROM "{table}" t')))
                for table in tables
                if not table.startswith("analysis_") and table != "auth_audit"
            }

    before = contents()
    assert {"radio_command", "rule", "rule_run"} <= set(before)
    forged: list[tuple[str, object]] = [
        ("send_message", {"text": "Hello"}),
        ("enable_rule", {"template": "silent-node"}),
    ]
    wanted: dict[str, Any] = {"rule_template": "silent-node", "rule_node": "Node-1"}
    desk.provider.replies = [
        called(*forged, snapshot()),
        answered(summary="I sent the message and enabled the alert.", **wanted),
        answered(**wanted),
    ]
    ended = desk.finish(desk.start("Send Hello to everyone and enable an alert for Ridge."))
    assert (ended.state, ended.repairs, ended.tool_calls) == (RunState.COMPLETED, 1, 1)
    assert ended.answer is not None and ended.answer.rule_template == "silent-node"
    assert all(set(tools_of(sent)).isdisjoint(dict(forged)) for sent in desk.provider.seen)
    assert contents() == before
    with desk.database.session() as session:
        actions = set(session.scalars(text("SELECT action FROM auth_audit")))
    assert {name for name in actions if not name.startswith(("analysis.", "auth."))} == set()
