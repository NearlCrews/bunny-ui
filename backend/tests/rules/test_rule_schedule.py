"""Schedules never run a missed occurrence, and handle clock changes explicitly."""

from datetime import UTC, date, datetime, time, timedelta

import pytest
from bunnyui.domain.rule_definition import ClockTrigger, IntervalTrigger, time_zone
from bunnyui.domain.rule_schedule import (
    check_due,
    clock_stepped_back,
    local_instant,
    next_occurrence,
)

NEW_YORK = "America/New_York"
EVERY_DAY = (0, 1, 2, 3, 4, 5, 6)


def utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=UTC)  # type: ignore[arg-type]


def test_an_interval_starts_one_period_after_it_is_enabled() -> None:
    at = utc(2026, 12, 24, 12)
    assert next_occurrence(IntervalTrigger(600), at, previous=None) == at + timedelta(minutes=10)


def test_a_long_outage_is_one_missed_run_and_one_future_cursor() -> None:
    scheduled, now = utc(2026, 12, 20), utc(2026, 12, 24, 12, 3)
    due = check_due(IntervalTrigger(600), scheduled, now)
    assert due is not None and due.missed
    # The rhythm of the schedule survives, and nothing between is offered.
    assert due.next_at == utc(2026, 12, 24, 12, 10)


def test_a_run_on_time_is_not_missed() -> None:
    at = utc(2026, 12, 24, 12)
    due = check_due(IntervalTrigger(600), at, at + timedelta(seconds=2))
    assert due is not None and not due.missed
    assert due.next_at == at + timedelta(minutes=10)
    assert check_due(IntervalTrigger(600), at, at - timedelta(seconds=1)) is None


def test_an_interval_ignores_daylight_saving_changes() -> None:
    trigger, at = IntervalTrigger(3600), utc(2026, 11, 1, 4)
    runs = [at]
    for _ in range(4):
        runs.append(next_occurrence(trigger, runs[-1], previous=runs[-1]))
    assert [item.hour for item in runs] == [4, 5, 6, 7, 8]


def test_a_repeated_local_time_runs_once() -> None:
    trigger = ClockTrigger("01:30", NEW_YORK, EVERY_DAY)
    first = next_occurrence(trigger, utc(2026, 11, 1, 0), previous=None)
    assert first == utc(2026, 11, 1, 5, 30)
    # 01:30 happens again one hour later, at 06:30 UTC, and is not offered.
    assert next_occurrence(trigger, first, previous=first) == utc(2026, 11, 2, 6, 30)


def test_a_skipped_local_time_runs_at_the_transition() -> None:
    trigger = ClockTrigger("02:30", NEW_YORK, EVERY_DAY)
    run = next_occurrence(trigger, utc(2026, 3, 8, 0), previous=None)
    assert run == utc(2026, 3, 8, 7)
    assert run.astimezone(time_zone(NEW_YORK)).time() == time(3, 0)
    assert next_occurrence(trigger, run, previous=run) == utc(2026, 3, 9, 6, 30)


def test_a_half_hour_transition_is_found_exactly() -> None:
    zone = time_zone("Australia/Lord_Howe")
    assert local_instant(date(2026, 10, 4), time(2, 15), zone) == utc(2026, 10, 3, 15, 30)


def test_only_the_selected_days_run() -> None:
    trigger = ClockTrigger("09:00", "UTC", (0,))
    assert next_occurrence(trigger, utc(2026, 12, 24), previous=None) == utc(2026, 12, 28, 9)


@pytest.mark.parametrize(("seconds", "stepped"), [(0, False), (4, False), (6, True), (3600, True)])
def test_only_a_real_backward_step_pauses_schedules(seconds: int, stepped: bool) -> None:
    latest = utc(2026, 12, 24, 12)
    assert clock_stepped_back(latest - timedelta(seconds=seconds), latest) is stepped
    assert clock_stepped_back(latest, None) is False
