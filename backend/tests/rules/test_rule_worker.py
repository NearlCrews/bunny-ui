"""The worker's turns for the rule engine: locks, failures, and changes made at the same time."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.commands import CommandState
from bunnyui.runtime import rule_worker
from bunnyui.runtime.rule_worker import FAILURE_SECONDS, STEP_SECONDS, RuleWorker
from bunnyui.storage.projector import ProjectorLostLock
from bunnyui.storage.rule_tables import RuleRow, RuleRuntimeRow
from sqlalchemy import select, text

from backend.tests.rules.bench import ACTOR, RuleBench
from backend.tests.rules.bench import bench as bench

pytestmark = pytest.mark.integration


class Seconds:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def worker_for(bench: RuleBench) -> tuple[RuleWorker, Seconds]:
    seconds = Seconds()
    return RuleWorker(clock=seconds, wall_clock=bench.clock), seconds


def ready_message(bench: RuleBench) -> None:
    bench.observe()
    bench.project()
    bench.clock.advance(4)
    bench.report()


def test_a_worker_takes_steps_until_no_input_waits(bench: RuleBench) -> None:
    stored = bench.enable()
    ready_message(bench)
    worker, seconds = worker_for(bench)
    for _ in range(4):
        worker.run_if_due(bench.projector)
        seconds.now += STEP_SECONDS
    assert bench.stored_text() == 0
    assert [outcome for outcome, _ in bench.outcomes(stored)] == ["acted"]


def test_a_locked_rule_waits_for_the_next_turn(bench: RuleBench) -> None:
    stored = bench.enable()
    ready_message(bench)
    worker, seconds = worker_for(bench)
    with bench.database.session() as other:
        other.execute(select(RuleRuntimeRow).with_for_update()).all()
        worker.run_if_due(bench.projector)
        assert bench.runs(stored) == ()
    # The turn ends without a run, and the projector keeps its role.
    worker.run_if_due(bench.projector)
    assert bench.runs(stored) == ()
    seconds.now += STEP_SECONDS
    worker.run_if_due(bench.projector)
    assert len(bench.runs(stored)) == 1


def test_an_engine_failure_backs_off_and_never_stops_the_projector(
    bench: RuleBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[float] = []
    worker, seconds = worker_for(bench)

    def fail(self: object, session: object) -> bool:
        calls.append(seconds.now)
        raise RuntimeError("fictional engine failure")

    monkeypatch.setattr(rule_worker.RuleEngine, "step", fail)
    for second in range(int(FAILURE_SECONDS) + 1):
        seconds.now = float(second)
        worker.run_if_due(bench.projector)
    assert calls == [0, FAILURE_SECONDS]
    bench.introduce(0x0B000077)
    assert bench.projector.run_once() == 0


def test_a_lost_connection_ends_the_role(bench: RuleBench) -> None:
    worker, _ = worker_for(bench)
    pid = bench.projector._pid  # pyright: ignore[reportPrivateUsage]
    bench.scalar(text("SELECT pg_terminate_backend(:pid)").bindparams(pid=pid))
    with pytest.raises(ProjectorLostLock):
        worker.run_if_due(bench.projector)


@pytest.mark.parametrize("change", ["disable", "pause", "pause_all"])
def test_a_change_during_a_step_leaves_no_command_waiting(bench: RuleBench, change: str) -> None:
    """The change waits for the step, sees the command that it queued, and cancels it."""
    stored = bench.enable()
    ready_message(bench)
    evaluated, finish = Event(), Event()

    def step() -> None:
        with bench.projector.transaction() as session:
            bench.engine.step(session)
            session.flush()
            evaluated.set()
            assert finish.wait(10)

    actions: dict[str, Callable[..., Any]] = {
        "disable": bench.rules.disable,
        "pause": bench.rules.pause,
    }
    with ThreadPoolExecutor(2) as pool:
        stepping = pool.submit(step)
        assert evaluated.wait(10)
        if change == "pause_all":
            changing = pool.submit(lambda: bench.configure(automation_paused=True))
        else:
            revision = stored.summary.revision
            changing = pool.submit(
                actions[change], stored.summary.id, revision, ACTOR, str(uuid4())
            )
        finish.set()
        stepping.result(10)
        changing.result(10)
    assert bench.states() == [CommandState.CANCELED]
    assert bench.claim() is None
    with bench.database.session() as session:
        row = session.get(RuleRow, stored.summary.id)
        assert row is not None and row.status == {"disable": "disabled", "pause": "paused"}.get(
            change, "enabled"
        )
