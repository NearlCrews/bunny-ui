"""The command of the installer starts one sign-in, and says what the page would say."""

import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event
from typing import override

import pytest
from bunnyui.domain.web_name import StoredWebName, WebNameError, WebNameReport
from bunnyui.runtime.qr_code import draw_qr_code
from bunnyui.runtime.web_name_command import join_tailnet
from bunnyui.services.web_name import WebNameService

NOW = datetime(2027, 1, 10, 12, tzinfo=UTC)
LINK = "https://login.tailscale.com/a/fictional1"
ASKING = WebNameReport("waiting_for_approval", fresh=True)
WAITING = replace(ASKING, sign_in_url=LINK)
READY = WebNameReport("ready", full_name="bunnyui.fictional.ts.net", account="owner@example.com")
STORED = StoredWebName(3, "bunnyui", observed_at=NOW)


class Tailnet(Event):
    """A name that gets the next report each time that the command waits."""

    def __init__(self, *reports: WebNameReport | None, stored: StoredWebName | None = None) -> None:
        super().__init__()
        self.stored, self.used, self.conflicts = stored, "", 0
        self.saved: list[tuple[int, str, bool, str]] = []
        self.reports: Iterator[WebNameReport | None] = iter(reports)
        self.seconds = 0.0

    @override
    def wait(self, timeout: float | None = None) -> bool:
        self.seconds += timeout or 0
        report = next(self.reports, None)
        if self.stored is not None and report is not None:
            self.stored = replace(self.stored, report=report)
        return False

    def web_name(self) -> StoredWebName | None:
        return self.stored

    def label_used(self, label: str) -> bool:
        return label == self.used

    def save(self, revision: int, label: str, sign_in: bool, actor: str, request_key: str) -> None:
        if label == self.used:
            raise WebNameError("web_name_used")
        if self.conflicts:
            self.conflicts -= 1
            raise WebNameError("revision_conflict")
        self.saved.append((revision, label, sign_in, actor))
        report = ASKING if sign_in else WebNameReport("connecting")
        self.stored = StoredWebName(revision + 1, label, report=report, observed_at=NOW)

    def remove(self, revision: int, actor: str, request_key: str) -> None:
        raise AssertionError("the command removes nothing")

    def join(self, name: str | None = None, available: bool = True) -> int:
        service = WebNameService(self, draw_qr_code, available=available, clock=lambda: NOW)
        return join_tailnet(service, name, ended=self, clock=lambda: self.seconds)


def test_one_press_leads_to_the_address(capsys: pytest.CaptureFixture[str]) -> None:
    tailnet = Tailnet(WAITING, WAITING, WebNameReport("no_https"), READY)
    assert tailnet.join() == 0
    assert tailnet.saved == [(0, "bunnyui", True, "local-installer")]
    printed = capsys.readouterr()
    assert printed.out == "https://bunnyui.fictional.ts.net\n"
    assert printed.err.count(LINK) == 1 and "Waiting for your approval." in printed.err
    assert "Turn on HTTPS certificates" in printed.err
    assert "Approved by owner@example.com." in printed.err and "scan" not in printed.err


def test_a_name_that_works_only_shows_its_address(capsys: pytest.CaptureFixture[str]) -> None:
    for name in (None, "bunnyui", " BunnyUI"):
        tailnet = Tailnet(stored=replace(STORED, report=READY))
        assert tailnet.join(name) == 0 and tailnet.saved == []
    assert capsys.readouterr().out == "https://bunnyui.fictional.ts.net\n" * 3


def test_another_name_keeps_the_sign_in(capsys: pytest.CaptureFixture[str]) -> None:
    pending = replace(READY, state="connecting", code="rename_failed")
    renamed = replace(READY, full_name="ridge.fictional.ts.net")
    tailnet = Tailnet(pending, renamed, stored=replace(STORED, report=READY))
    assert tailnet.join("ridge") == 0
    assert tailnet.saved == [(3, "ridge", False, "local-installer")]
    printed = capsys.readouterr()
    assert "could not change the name" in printed.err
    assert printed.out == "https://ridge.fictional.ts.net\n"


@pytest.mark.parametrize("code", ["expired", "removed", "late", None])
def test_an_ended_sign_in_starts_again_only_once(code: str | None) -> None:
    ended = WebNameReport("sign_in", code)
    tailnet = Tailnet(WAITING, ended, stored=replace(STORED, report=ended))
    assert tailnet.join("ridge") == 1
    assert tailnet.saved == [(3, "ridge", True, "local-installer")]


def test_a_restored_name_gets_its_press_after_a_rename() -> None:
    tailnet = Tailnet(WebNameReport("sign_in"), READY, stored=replace(STORED, observed_at=None))
    assert tailnet.join("ridge") == 0
    assert [(label, sign_in) for _, label, sign_in, _ in tailnet.saved] == [
        ("ridge", False),
        ("ridge", True),
    ]


def test_it_says_why_a_name_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    tailnet = Tailnet()
    tailnet.used = "roof"
    assert tailnet.join("roof") == 1 and "already uses this name" in capsys.readouterr().err
    assert tailnet.join("bunny.ui") == 1 and "1 to 40" in capsys.readouterr().err
    assert tailnet.join(available=False) == 1 and "without its" in capsys.readouterr().err
    assert tailnet.saved == []


def test_a_change_from_the_page_meanwhile_is_no_problem() -> None:
    tailnet = Tailnet(READY)
    tailnet.conflicts = 1
    assert tailnet.join() == 0


@pytest.mark.parametrize("name", [None, "ridge"])
@pytest.mark.parametrize("change", ["renamed", "removing", "removed"])
def test_a_waiting_command_leaves_a_change_from_the_page_alone(
    change: str, name: str | None, capsys: pytest.CaptureFixture[str]
) -> None:
    class Changed(Tailnet):
        @override
        def wait(self, timeout: float | None = None) -> bool:
            super().wait(timeout)
            assert self.stored is not None
            self.stored = {
                "renamed": replace(self.stored, revision=9, label="roof"),
                "removing": replace(self.stored, revision=9, removing=True),
                "removed": None,
            }[change]
            return False

    tailnet = Changed(WAITING)
    assert tailnet.join(name) == 3 and len(tailnet.saved) == 1 and tailnet.seconds == 1
    printed = capsys.readouterr()
    assert printed.out == "" and printed.err.count("Somebody changed or removed this name") == 1


def test_it_does_not_wait_forever(capsys: pytest.CaptureFixture[str]) -> None:
    tailnet = Tailnet(WAITING)
    assert tailnet.join() == 1 and tailnet.seconds == 1800
    assert "within 30 minutes" in capsys.readouterr().err

    # The publisher starts beside the command, so its silence counts only later.
    silent = replace(STORED, report=READY, observed_at=NOW - timedelta(minutes=5))
    tailnet = Tailnet(stored=silent)
    assert tailnet.join() == 1 and tailnet.seconds == 46
    assert "./deploy/compose.sh up" in capsys.readouterr().err


def test_it_stops_with_the_installer() -> None:
    tailnet = Tailnet(WAITING)
    gone = Event()
    gone.set()
    service = WebNameService(tailnet, draw_qr_code, available=True, clock=lambda: NOW)
    assert join_tailnet(service, None, ended=gone) == 1


def test_python_ends_cleanly_while_the_input_is_still_open() -> None:
    """The installer keeps the input open, and a fatal error would hide the address."""
    command = (
        "import time; from bunnyui.runtime.web_name_command import until_input_ends; "
        "ended = until_input_ends(); time.sleep(0.2); print(ended.is_set())"
    )
    with subprocess.Popen(
        [sys.executable, "-c", command],
        env={"PYTHONPATH": os.pathsep.join(sys.path)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as process:
        assert process.stdout is not None
        assert process.stdout.read() == b"False\n" and process.wait(20) == 0
