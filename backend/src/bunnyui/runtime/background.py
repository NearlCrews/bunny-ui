"""Repeat one step in a thread beside a process's main work."""

import json
import sys
from collections.abc import Callable
from threading import Event

from sqlalchemy.exc import SQLAlchemyError

RETRY_SECONDS = 5.0
# A restart of the database takes a moment, and is no reason for an alarm.
DEGRADED_AFTER = 3


def report(event: str, error: Exception) -> None:
    """Name only the kind of an error. Its text could contain a question or a name."""
    print(json.dumps({"event": event, "error": type(error).__name__}), file=sys.stderr)


def repeat(stop: Event, step: Callable[[], bool], pause: float, failure: str) -> None:
    """Run again at once while a step finds work, and pause otherwise. An error never ends it.

    A database that keeps failing is reported once, and so is its return.
    """
    wait, failures = 0.0, 0
    while not stop.wait(wait):
        try:
            wait = 0.0 if step() else pause
        except SQLAlchemyError:
            # The step was rolled back, so a later one starts from the same state.
            wait, failures = RETRY_SECONDS, failures + 1
            if failures == DEGRADED_AFTER:
                _state(failure, "degraded")
        except Exception as error:
            report(failure, error)
            wait = RETRY_SECONDS
        else:
            if failures >= DEGRADED_AFTER:
                _state(failure, "recovered")
            failures = 0


def _state(event: str, state: str) -> None:
    print(json.dumps({"event": event, "state": state}), file=sys.stderr)
