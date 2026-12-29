"""Downtime, restores, and clock changes never cause a burst of missed work."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.commands import CommandState
from bunnyui.domain.rule_views import StoredRule
from bunnyui.runtime.text_patterns import Re2Patterns
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.rule_engine import RuleEngine
from bunnyui.storage.rule_tables import RuleAttemptRow, RuleRow, RuleSignalRow

from backend.tests.rules.bench import ACTOR, RADIO_A, SENDER_ID, RuleBench
from backend.tests.rules.bench import bench as bench
from backend.tests.rules.support import message_rule, policy, request, scheduled

pytestmark = pytest.mark.integration


def tracer(seconds: int = 600, **changes: Any) -> dict[str, Any]:
    action = request("nodes", node_ids=[SENDER_ID], heard_within_seconds=604_800)
    return scheduled(
        trigger={"kind": "interval", "every_seconds": seconds}, actions=[action], **changes
    )


def notifier(seconds: int = 600) -> dict[str, Any]:
    return scheduled(
        name="Remind",
        trigger={"kind": "interval", "every_seconds": seconds},
        actions=[{"kind": "notify", "title": "Fictional reminder", "severity": "info"}],
    )


def next_run(bench: RuleBench, stored: StoredRule) -> Any:
    return bench.rules.rule(stored.summary.id).summary.next_run_at


def restart(bench: RuleBench) -> None:
    """Replace the engine, as a new worker process does."""
    bench.engine = RuleEngine(Re2Patterns().matches, bench.clock)


def test_an_interval_runs_once_for_each_occurrence(bench: RuleBench) -> None:
    stored = bench.enable(notifier(60))
    first = next_run(bench, stored)
    assert first == bench.clock.now + timedelta(seconds=60)
    bench.run_for(300, every=15)
    assert bench.outcomes(stored) == [("acted", None)] * 5
    assert next_run(bench, stored) == first + timedelta(seconds=300)


def test_long_downtime_records_one_missed_run_and_sends_nothing(bench: RuleBench) -> None:
    rules = [bench.enable(tracer(60)), bench.enable(tracer(900)), bench.enable(notifier(60))]
    bench.step()
    # Three days pass without a worker. Every rule missed many occurrences.
    bench.clock.advance(3 * 86_400 + 30)
    bench.report()
    restart(bench)
    while bench.step():
        pass
    for stored in rules:
        assert bench.outcomes(stored) == [("skipped", "skipped_offline")]
        assert next_run(bench, stored) > bench.clock.now
    assert not bench.queued()
    # Repeated restarts add nothing, and the schedule then continues at its own pace.
    for _ in range(3):
        restart(bench)
        bench.step()
    assert all(len(bench.runs(stored)) == 1 for stored in rules)
    bench.run_for(60, every=20)
    assert bench.outcomes(rules[2]) == [("skipped", "skipped_offline"), ("acted", None)]


def test_a_small_delay_still_runs(bench: RuleBench) -> None:
    stored = bench.enable(notifier(600))
    bench.clock.advance(640)
    bench.report()
    bench.step()
    assert bench.outcomes(stored) == [("acted", None)]


def test_a_restore_sends_nothing_old_and_keeps_transmissions_paused(bench: RuleBench) -> None:
    tracing, answering = bench.enable(tracer(60)), bench.enable()
    bench.clock.advance(61)
    bench.report()
    bench.step()
    assert bench.states() == [CommandState.QUEUED]
    bench.observe(RADIO_A)
    bench.project()
    assert bench.count(RuleSignalRow, RuleSignalRow.processed_at.is_(None)) == 1
    bench.clock.advance(7200)
    bench.restore()
    bench.report()
    restart(bench)
    while bench.step():
        pass
    assert bench.count(RuleSignalRow, RuleSignalRow.processed_at.is_(None)) == 0
    assert bench.stored_text() == 0
    assert bench.runs(answering) == ()
    # The schedule starts again from now, without even a missed run from the old time.
    assert bench.outcomes(tracing) == [("acted", None)]
    assert next_run(bench, tracing) == bench.clock.now + timedelta(seconds=60)
    # The waiting command belongs to the old epoch, so no session can send it.
    assert bench.claim() is None
    assert bench.states() in ([CommandState.REJECTED], [CommandState.EXPIRED])
    bench.run_for(60, every=20)
    assert bench.outcomes(tracing)[-1] == ("skipped", "transmissions_paused")


def test_a_restore_cancels_planned_retries(bench: RuleBench) -> None:
    stored = bench.enable(tracer(86_400, policy=policy(max_attempts=2, retry_delay_seconds=300)))

    def plan(session: Any) -> None:
        session.add(
            RuleAttemptRow(
                id="attempt-one",
                rule_id=stored.summary.id,
                position=0,
                action_index=0,
                kind="request",
                decision="send",
                at=bench.clock.now,
                network_id="network-one",
                retry_at=bench.clock.now,
            )
        )

    bench.edit(plan)
    bench.restore(paused=False)
    bench.step()
    assert bench.count(RuleAttemptRow, RuleAttemptRow.retry_at.is_not(None)) == 0
    assert not bench.queued()


def test_a_backward_clock_pauses_schedules_until_the_time_is_reached(bench: RuleBench) -> None:
    stored = bench.enable(notifier(600))
    bench.step()
    start = bench.clock.now
    bench.clock.advance(-3600)
    bench.report()
    bench.step()
    settings = bench.rules.settings()
    assert settings.clock_paused_at == bench.clock.now and settings.latest_seen_at == start
    titles = [item.kind for item in bench.rules.attention().items]
    assert "clock" in titles
    bench.run_for(1800, every=300)
    assert bench.runs(stored) == ()
    # The clock passes the stored time while the schedule is past due. Nothing is made up.
    bench.clock.now = start + timedelta(seconds=1300)
    bench.report()
    bench.step()
    assert bench.runs(stored) == ()
    assert next_run(bench, stored) == start + timedelta(seconds=1800)
    assert "clock" not in [item.kind for item in bench.rules.attention().items]


def test_messages_are_still_answered_while_the_clock_is_behind(bench: RuleBench) -> None:
    stored = bench.enable()
    bench.step()
    bench.clock.advance(-60)
    bench.observe(RADIO_A)
    bench.settle()
    assert bench.outcomes(stored) == [("acted", None)]


def test_the_owner_can_accept_the_new_time(bench: RuleBench) -> None:
    stored = bench.enable(notifier(600))
    bench.step()
    bench.clock.advance(-86_400)
    bench.report()
    bench.step()
    bench.configure(accept_clock=True)
    assert bench.rules.settings().clock_paused_at is None
    assert next_run(bench, stored) == bench.clock.now + timedelta(seconds=600)
    bench.run_for(600)
    assert bench.outcomes(stored) == [("acted", None)]


def test_resuming_a_rule_does_not_run_what_it_missed(bench: RuleBench) -> None:
    stored = bench.enable(notifier(60))
    id = stored.summary.id
    paused = bench.rules.pause(id, stored.summary.revision, ACTOR, str(uuid4()))
    assert paused.summary.next_run_at is None
    bench.run_for(600)
    assert bench.runs(stored) == ()
    bench.rules.resume(id, paused.summary.revision, ACTOR, str(uuid4()), checked=True)
    bench.step()
    assert bench.runs(stored) == ()
    assert next_run(bench, stored) == bench.clock.now + timedelta(seconds=60)


def test_pausing_a_rule_drops_messages_that_arrived_meanwhile(bench: RuleBench) -> None:
    stored = bench.enable(message_rule())
    bench.observe(RADIO_A)
    bench.project()
    paused = bench.rules.pause(stored.summary.id, stored.summary.revision, ACTOR, str(uuid4()))
    bench.settle()
    bench.rules.resume(
        stored.summary.id, paused.summary.revision, ACTOR, str(uuid4()), checked=True
    )
    bench.settle()
    assert bench.runs(stored) == () and bench.stored_text() == 0


def test_a_step_that_fails_leaves_no_partial_run(
    bench: RuleBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = bench.enable(tracer(60))
    bench.clock.advance(61)
    bench.report()
    due = next_run(bench, stored)

    def crash(_session: Any) -> None:
        raise SystemExit("the worker stopped")

    with monkeypatch.context() as patch:
        # The announcement comes last, after the run and its command were written.
        patch.setattr("bunnyui.storage.rule_engine.announce", crash)
        with pytest.raises(SystemExit):
            bench.step()
    assert bench.runs(stored) == () and not bench.queued()
    assert bench.count(RuleAttemptRow) == 0 and next_run(bench, stored) == due
    bench.step()
    assert bench.outcomes(stored) == [("acted", None)]
    assert bench.count(CommandRow) == 1


def test_one_broken_rule_does_not_stop_the_others(
    bench: RuleBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken, working = bench.enable(tracer(60)), bench.enable(notifier(60))
    from bunnyui.storage import rule_runs

    original = rule_runs.gather_world

    def fail(*args: Any, rule_id: str | None, **values: Any) -> Any:
        if rule_id == broken.summary.id:
            raise RuntimeError("fictional failure")
        return original(*args, rule_id=rule_id, **values)

    monkeypatch.setattr(rule_runs, "gather_world", fail)
    bench.run_for(70, every=35)
    assert bench.outcomes(broken) == [("failed", "rule_evaluation_failed")]
    assert bench.outcomes(working) == [("acted", None)]
    items = bench.rules.attention().items
    assert [item.rule_id for item in items if item.kind == "rule_failed"] == [broken.summary.id]
    # The next successful evaluation closes the notice.
    monkeypatch.setattr(rule_runs, "gather_world", original)
    bench.run_for(60)
    assert not [item for item in bench.rules.attention().items if item.kind == "rule_failed"]


def test_an_unreadable_version_is_reported_once(bench: RuleBench) -> None:
    from bunnyui.storage.rule_tables import RuleVersionRow

    broken, working = bench.enable(notifier(60)), bench.enable(notifier(60))

    def damage(session: Any) -> None:
        row = session.get(RuleVersionRow, (broken.summary.id, 1))
        row.definition = {**row.definition, "version": 99}

    bench.edit(damage)
    bench.run_for(60, every=20)
    assert bench.outcomes(working) == [("acted", None)]
    with bench.session() as session:
        assert session.get(RuleRow, broken.summary.id).status == "enabled"
    notices = [item for item in bench.rules.attention().items if item.kind == "rule_failed"]
    assert len(notices) == 1 and notices[0].count == 1


def awaiting_retry(bench: RuleBench, count: int = 3) -> StoredRule:
    """Send requests to several nodes, and let each end without an answer."""
    bench.introduce(*(0x0B000010 + index for index in range(count - 1)))
    action = request("heard", operation="request_node_info", heard_within_seconds=604_800)
    stored = bench.enable(
        scheduled(
            scope={"network_id": "network-one", "source_ids": [RADIO_A]},
            trigger={"kind": "interval", "every_seconds": 604_800},
            actions=[action],
            policy=policy(max_targets=count, max_attempts=2, retry_delay_seconds=3600),
        )
    )
    now = bench.clock.now
    # The first occurrence, without waiting a week for it.
    bench.edit(lambda session: setattr(session.get(RuleRow, stored.summary.id), "next_run_at", now))
    bench.step()
    assert bench.states() == [CommandState.QUEUED] * count
    return stored


def unanswered(bench: RuleBench, *, watching: bool) -> None:
    """Dispatch every waiting command, and end its response period."""
    while (command := bench.claim()) is not None:
        bench.end_period(command)
        if watching:
            bench.step()


def test_retries_that_fell_due_during_downtime_are_not_sent(bench: RuleBench) -> None:
    stored = awaiting_retry(bench)
    unanswered(bench, watching=True)
    (run,) = bench.runs(stored)
    assert all(attempt.retry_at is not None for attempt in run.attempts)
    bench.clock.advance(86_400)
    bench.report()
    restart(bench)
    while bench.step():
        pass
    assert bench.count(CommandRow) == 3 and CommandState.QUEUED not in bench.states()
    assert bench.count(RuleAttemptRow, RuleAttemptRow.retry_at.is_not(None)) == 0
    (run,) = bench.runs(stored)
    second = [(item.decision, item.reason) for item in run.attempts if item.number == 2]
    assert second == [("skip", "skipped_offline")] * 3


def test_a_result_that_arrived_during_downtime_plans_no_retry(bench: RuleBench) -> None:
    stored = awaiting_retry(bench)
    # The sources keep working, and store each result, while the worker is stopped.
    unanswered(bench, watching=False)
    bench.clock.advance(7200)
    bench.report()
    restart(bench)
    while bench.step():
        pass
    bench.run_for(7200, every=60)
    (run,) = bench.runs(stored)
    first = [item for item in run.attempts if item.number == 1]
    assert [item.outcome for item in first] == ["no_response"] * 3
    assert all(item.retry_at is None for item in run.attempts)
    assert {item.reason for item in run.attempts if item.number == 2} == {"skipped_offline"}
    assert bench.count(CommandRow) == 3
