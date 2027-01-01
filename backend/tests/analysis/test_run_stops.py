"""Stop every process at each step of a question, and continue with new ones on what is stored."""

from threading import Event
from typing import Any

import pytest
from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.analysis_runs import MICRO, Budgets, Run, RunState
from bunnyui.storage import analysis_runs as run_storage
from bunnyui.storage.model_requests import LOST_AFTER

from backend.tests.analysis.desk import Desk, past_october

pytestmark = pytest.mark.integration
COST = 1_000
# The provider can have received the request, and nobody stored what it answered.
UNKNOWN = {"after the claim", "after the reply"}
# How often the provider was called when the processes stopped.
POINTS = {
    "after the reservation": 0,
    "after the claim": 0,
    "after the reply": 1,
    "after the reply was stored": 1,
    "before the settlement": 1,
}
TIMES = {"midday": (15, 12, 0), "midnight": (15, 23, 59), "end of the month": (31, 23, 59)}


class Stopped(BaseException):
    """No code handles it, as with a process that ends."""


def stop(*_values: Any) -> None:
    raise Stopped


def ask_until(desk: Desk, point: str, monkeypatch: pytest.MonkeyPatch) -> Run:
    run = desk.start()
    if point == "after the claim":
        assert desk.requests.next_request() is not None
    elif point == "after the reply":
        with monkeypatch.context() as patch, pytest.raises(Stopped):
            patch.setattr(desk.requests, "record", stop)
            desk.sender.send_once(Event())
    elif point != "after the reservation":
        assert desk.sender.send_once(Event())
    if point == "before the settlement":
        with monkeypatch.context() as patch, pytest.raises(Stopped):
            patch.setattr(run_storage, "settle", stop)
            desk.questions.work()
    return run


@pytest.mark.parametrize("time", TIMES)
@pytest.mark.parametrize("canceled", [False, True], ids=["continued", "canceled"])
@pytest.mark.parametrize("point", POINTS)
def test_a_stop_neither_repeats_a_request_nor_loses_its_cost(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, point: str, canceled: bool, time: str
) -> None:
    day, hour, minute = TIMES[time]
    desk.clock.now = past_october(desk.clock.now, day=day, hour=hour, minute=minute)
    desk.limit(Budgets(MICRO, MICRO + MICRO // 2, MICRO + MICRO // 2))
    desk.finish(desk.start())
    # What was settled before belongs to its own day and month.
    today = COST if time == "midday" else 0
    month = COST if time != "end of the month" else 0

    def spending(of: Desk) -> tuple[int, int]:
        found = of.repository.standing().spending
        return found.day - today, found.month - month

    run = ask_until(desk, point, monkeypatch)
    calls = POINTS[point]
    assert len(desk.provider.seen) == 1 + calls

    # The lease of the runner has ended, and the day and the month can be new ones.
    desk.clock.forward(seconds=100)
    after = desk.restart()
    assert spending(after) == (MICRO, MICRO)
    with pytest.raises(AnalysisError, match="analysis_budget_exhausted"):
        after.start()

    if canceled:
        after.questions.cancel(after.owner, run.id)
    if point in UNKNOWN:
        assert after.requests.recover() == 0
        assert (after.spent(run.id), spending(after)) == (None, (MICRO, MICRO))
        after.clock.forward(seconds=LOST_AFTER.total_seconds())
        after.sender.upkeep()
    ended = after.finish(run)

    if point in UNKNOWN:
        cost = ended.turns[0].worst_case
        state, code = RunState.FAILED, "model_outcome_unknown"
    else:
        cost, state, code = COST, RunState.COMPLETED, None
        if point == "after the reservation":
            calls = 1
    if canceled:
        state, code = RunState.CANCELED, None
        if point == "after the reservation":
            cost, calls = 0, 0
    assert (ended.state, ended.code, ended.cost) == (state, code, cost)
    assert len(after.provider.seen) == 1 + calls
    assert (after.spent(run.id), spending(after)) == (cost, (cost, cost))

    # Other new processes find nothing to do.
    again = after.restart()
    again.sender.upkeep()
    assert again.finish(run) == ended
    assert (len(again.provider.seen), spending(again)) == (1 + calls, (cost, cost))
