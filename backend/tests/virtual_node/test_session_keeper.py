"""The thread that starts and stops the session service must outlive every failure."""

from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any

import pytest
from bunnyui.domain.virtual_nodes import VirtualNodeError
from bunnyui.runtime import virtual_node_process
from bunnyui.runtime.virtual_node_process import VirtualNodeKeeper


class Runtime:
    def __init__(self) -> None:
        self.reports: list[object] = []
        self.ports: list[object] = []

    def report_ports(self, reports: object, _at: object) -> None:
        self.ports.append(reports)

    def plan(self) -> object:
        return SimpleNamespace(nodes=("one",))

    def report(self, statuses: object, _at: object) -> None:
        self.reports.append(statuses)


class Child:
    """A process that this test ends when it wants to."""

    def __init__(self) -> None:
        self.alive = True

    def start(self) -> None:
        pass

    def is_alive(self) -> bool:
        return self.alive

    def terminate(self) -> None:
        self.alive = False

    def join(self, _timeout: float) -> None:
        pass

    def close(self) -> None:
        pass


def keeper(monkeypatch: pytest.MonkeyPatch, start: Any) -> tuple[VirtualNodeKeeper, Runtime]:
    def context(_method: str) -> object:
        return SimpleNamespace(Process=start)

    monkeypatch.setattr(
        virtual_node_process, "multiprocessing", SimpleNamespace(get_context=context)
    )
    config: Any = SimpleNamespace(fixture_mode=False, runtime_dir=Path("/nonexistent"))
    database: Any = SimpleNamespace(
        engine=SimpleNamespace(url=None), current_schema=lambda: "owned"
    )
    subject = VirtualNodeKeeper(config, database, lambda: True)
    runtime: Any = Runtime()
    monkeypatch.setattr(subject, "_runtime", runtime)
    monkeypatch.setattr(subject, "_names", runtime)
    return subject, runtime


@pytest.mark.parametrize("error", [OSError("no memory"), VirtualNodeError("fictional")])
def test_a_failed_start_is_tried_again(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    attempts, started, stop = 0, Event(), Event()

    def start(**_: object) -> Child:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise error
        started.set()
        return Child()

    subject, _ = keeper(monkeypatch, start)
    monkeypatch.setattr(virtual_node_process, "PLAN_SECONDS", 0.01)
    monkeypatch.setattr(virtual_node_process, "MAX_RESTART_SECONDS", 0.05)
    subject.start(stop)
    try:
        assert started.wait(5) and attempts == 2
    finally:
        stop.set()
        subject.join()


def test_a_service_that_ended_suddenly_leaves_no_address(monkeypatch: pytest.MonkeyPatch) -> None:
    children: list[Child] = []

    def start(**_: object) -> Child:
        children.append(Child())
        return children[-1]

    subject, runtime = keeper(monkeypatch, start)
    subject.reconcile(wanted=True)
    subject.reconcile(wanted=True)
    assert runtime.reports == [{}] and len(children) == 1
    children[0].alive = False
    subject.reconcile(wanted=True)
    # The restart waits, but the addresses of the lost sessions do not.
    assert runtime.reports == runtime.ports == [{}, {}] and len(children) == 1
    subject.reconcile(wanted=False)
    assert runtime.reports == [{}, {}]
