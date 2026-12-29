"""A repeated step survives every error, and says once when the database stays away."""

import json
from threading import Event

import pytest
from bunnyui.runtime import background
from bunnyui.runtime.background import DEGRADED_AFTER, repeat
from sqlalchemy.exc import OperationalError


def run(monkeypatch: pytest.MonkeyPatch, outcomes: list[Exception | bool]) -> None:
    """Run one step for each outcome, without the pauses, and then stop."""
    monkeypatch.setattr(background, "RETRY_SECONDS", 0.0)
    stop, left = Event(), list(outcomes)

    def step() -> bool:
        outcome = left.pop(0)
        if not left:
            stop.set()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    repeat(stop, step, 0.0, "fictional_step_failed")
    assert left == []


def reports(captured: pytest.CaptureFixture[str]) -> list[dict[str, str]]:
    return [json.loads(line) for line in captured.readouterr().err.splitlines()]


def test_a_database_that_stays_away_is_reported_once_and_so_is_its_return(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lost = OperationalError("SELECT 'private question'", {}, Exception("private question"))
    away: list[Exception | bool] = [lost] * (DEGRADED_AFTER + 3)
    run(monkeypatch, [*away, False, True, *away, True])
    states = [
        {"event": "fictional_step_failed", "state": state} for state in ("degraded", "recovered")
    ]
    assert reports(capsys) == states * 2


def test_a_short_interruption_is_silent_and_another_error_is_named(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lost = OperationalError("SELECT 1", {}, Exception())
    short: list[Exception | bool] = [lost] * (DEGRADED_AFTER - 1)
    run(monkeypatch, [*short, False, *short, True, ValueError("private question"), True])
    assert reports(capsys) == [{"event": "fictional_step_failed", "error": "ValueError"}]
