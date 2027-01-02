"""The button: what may start an update, and what the page learns about it."""

import socket
from collections.abc import Callable, Iterator
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Thread
from uuid import uuid4

import pytest
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.updates import UpdateError, UpdateProblem, UpdateRun
from bunnyui.runtime.updater_link import (
    LONGEST_RUN,
    MAX_STATUS_BYTES,
    MAX_TEXT,
    STOPPED,
    HostUpdater,
)

from .support import (
    ADMIN,
    NOW,
    ORIGIN,
    FakeUpdater,
    Repository,
    Source,
    client,
    listed,
    principal,
    service,
)

BOOT = "11111111-2222-3333-4444-555555555555"
STARTED = NOW - timedelta(minutes=5)


KEY = str(uuid4())


def test_a_start_asks_again_and_is_recorded_first() -> None:
    source, updater = Source(listed("0.1.8")), FakeUpdater()
    target = service(source, updater=updater)
    assert target.state(ADMIN) is not None
    state = target.start(ADMIN, "0.1.8", KEY)
    assert source.asked == 2 and updater.starts == 1
    assert state.run is not None and state.run.state == "running"
    repository = target._repository  # pyright: ignore[reportPrivateUsage]
    assert isinstance(repository, Repository) and repository.started == ["0.1.8"]
    with pytest.raises(UpdateError, match="update_running"):
        target.start(ADMIN, "0.1.8", KEY)
    assert updater.starts == 1


@pytest.mark.parametrize(
    "now_listed", [listed(), listed("0.1.7"), listed("0.1.8", "0.1.9"), listed("0.1.6")]
)
def test_only_the_release_on_the_page_can_start(now_listed: tuple[object, ...]) -> None:
    source, updater = Source(listed("0.1.8")), FakeUpdater()
    target = service(source, updater=updater)
    target.state(ADMIN)
    source.found = now_listed  # type: ignore[assignment]
    with pytest.raises(UpdateError, match="update_changed"):
        target.start(ADMIN, "0.1.8", KEY)
    assert updater.starts == 0


def test_nothing_starts_without_an_answer_from_github() -> None:
    source, updater = Source(listed("0.1.8")), FakeUpdater()
    target = service(source, updater=updater)
    target.state(ADMIN)
    source.error = UpdateProblem.UNREACHABLE
    with pytest.raises(UpdateError, match="update_check_failed"):
        target.start(ADMIN, "0.1.8", KEY)
    assert updater.starts == 0


def test_nothing_starts_or_is_asked_while_the_check_is_off() -> None:
    source, updater = Source(listed("0.1.8")), FakeUpdater()
    target = service(source, updater=updater)
    target.save(ADMIN, 0, False, None, KEY)
    with pytest.raises(UpdateError, match="update_changed"):
        target.start(ADMIN, "0.1.8", KEY)
    assert source.asked == 0 and updater.starts == 0


def test_only_the_browser_of_an_administrator_can_start_it() -> None:
    source, updater = Source(listed("0.1.8")), FakeUpdater()
    target = service(source, updater=updater)
    api_key = Principal("two", "credential", "program", frozenset({"admin"}))
    for caller, code in (
        (principal("observe:read"), "permission_denied"),
        (api_key, "browser_session_required"),
    ):
        with pytest.raises(AuthError, match=code):
            target.start(caller, "0.1.8", KEY)
    for without in (service(source), service(None, updater=updater)):
        with pytest.raises(UpdateError, match="update_button_off"):
            without.start(ADMIN, "0.1.8", KEY)
    web = client(ADMIN, target)

    def press(origin: str, body: dict[str, str]) -> int:
        headers = {"Origin": origin, "Idempotency-Key": str(uuid4())}
        return web.post("/api/v1/updates/start", json=body, headers=headers).status_code

    assert press("https://other.invalid", {"version": "0.1.8"}) == 403
    # No option, source, or command can come with it.
    assert press(ORIGIN, {"version": "0.1.8", "command": "x"}) == 422
    assert source.asked == 0 and updater.starts == 0
    assert press(ORIGIN, {"version": "0.1.8"}) == 202
    assert updater.starts == 1


# The socket of the helper, and the file with the result.


@pytest.fixture
def host(tmp_path: Path) -> Iterator[tuple[HostUpdater, Callable[..., list[bytes]]]]:
    boot = tmp_path / "boot_id"
    boot.write_text(BOOT + "\n")
    listeners: list[socket.socket] = []

    def answer(*parts: bytes) -> list[bytes]:
        """Say the first part, and the others after one message from the app."""
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(str(tmp_path / "socket"))
        listener.listen()
        listeners.append(listener)
        received: list[bytes] = []

        def serve() -> None:
            with suppress(OSError):
                connection, _ = listener.accept()
                with connection:
                    connection.sendall(parts[0])
                    received.append(connection.recv(100))
                    for part in parts[1:]:
                        connection.sendall(part)

        Thread(target=serve, daemon=True).start()
        return received

    yield HostUpdater(tmp_path, lambda: NOW, boot), answer
    for listener in listeners:
        listener.close()


def test_the_helper_gets_one_word(host: tuple[HostUpdater, Callable[..., list[bytes]]]) -> None:
    updater, answer = host
    received = answer(b"ready\n", b"started\n")
    updater.start()
    assert received == [b"update\n"]


@pytest.mark.parametrize(
    ("parts", "code", "asked"),
    [
        ((b"ready\n", b"busy\n"), "update_running", True),
        ((b"ready\n", b"wait\n"), "update_wait", True),
        ((b"ready\n",), "update_button_silent", True),
        ((b"ready\n", b"\xff\xfe\n"), "update_button_silent", True),
        ((b"ready\n", b"x" * 100), "update_button_silent", True),
        ((b"", b""), "update_button_silent", False),
        ((b"something else\n",), "update_button_silent", False),
    ],
)
def test_any_other_answer_is_a_refusal(
    host: tuple[HostUpdater, Callable[..., list[bytes]]],
    parts: tuple[bytes, ...],
    code: str,
    asked: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("bunnyui.runtime.updater_link._SECONDS", 0.3)
    updater, answer = host
    received = answer(*parts)
    with pytest.raises(UpdateError, match=code):
        updater.start()
    assert (b"update\n" in received) is asked


def test_without_a_helper_nothing_starts(tmp_path: Path) -> None:
    updater = HostUpdater(tmp_path)
    with pytest.raises(UpdateError, match="update_button_silent"):
        updater.start()
    (tmp_path / "socket").write_text("not a socket")
    with pytest.raises(UpdateError, match="update_button_silent"):
        updater.start()
    assert updater.run() is None


def status(directory: Path, **values: object) -> None:
    started = int(STARTED.timestamp())
    lines = {"state": "failed", "started": started, "written": started, "boot": BOOT, **values}
    (directory / "status").write_text("".join(f"{k}={v}\n" for k, v in lines.items()))


def test_the_page_learns_how_an_update_ended(
    host: tuple[HostUpdater, Callable[..., list[bytes]]], tmp_path: Path
) -> None:
    updater, _ = host
    status(tmp_path, state="running")
    assert updater.run() == UpdateRun("running", STARTED, None, None, False)
    status(tmp_path, reason="It did not start.", back="cd /x && A=b ./deploy/compose.sh up")
    assert updater.run() == UpdateRun(
        "failed", STARTED, "It did not start.", "cd /x && A=b ./deploy/compose.sh up", False
    )
    status(tmp_path, reason="It did not work.", returned="true")
    assert updater.run() == UpdateRun("failed", STARTED, "It did not work.", None, True)
    status(tmp_path, reason="It did not work.", returned="false")
    assert updater.run() == UpdateRun("failed", STARTED, "It did not work.", None, False)


def test_an_update_that_nobody_ended_counts_as_failed(
    host: tuple[HostUpdater, Callable[..., list[bytes]]], tmp_path: Path
) -> None:
    updater, _ = host
    status(tmp_path, state="running", boot="another")
    run = updater.run()
    assert run is not None and (run.state, run.reason) == ("failed", STOPPED)
    old = int((NOW - LONGEST_RUN).timestamp())
    status(tmp_path, state="running", started=old, written=old)
    run = updater.run()
    assert run is not None and run.state == "failed"
    # The power was off for a long time, and the update goes on now.
    status(tmp_path, state="running", started=old)
    run = updater.run()
    assert run is not None and run.state == "running" and run.started_at == NOW - LONGEST_RUN
    # A damaged time must not stop the page, and must not run for ever.
    status(tmp_path, state="running", written=int(datetime(9999, 12, 31, tzinfo=UTC).timestamp()))
    run = updater.run()
    assert run is not None and run.state == "failed"
    status(tmp_path, state="running")
    unknown = HostUpdater(tmp_path, lambda: NOW, tmp_path / "missing").run()
    assert unknown is not None and unknown.state == "failed"


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"state=running\n",
        b"no equals sign",
        b"state=other\nstarted=1\nwritten=1\nboot=x\n",
        b"state=failed\nstarted=soon\nwritten=1\nboot=x\n",
        b"state=failed\nstarted=1\nwritten=" + b"9" * 30 + b"\nboot=x\n",
        b"state=failed\nstarted=1\nwritten=1\nboot=x\nreason=" + b"x" * MAX_STATUS_BYTES,
    ],
)
def test_a_damaged_result_shows_nothing(tmp_path: Path, content: bytes) -> None:
    (tmp_path / "status").write_bytes(content)
    assert HostUpdater(tmp_path).run() is None


def test_a_strange_reason_is_left_out(tmp_path: Path) -> None:
    updater = HostUpdater(tmp_path)
    for reason in ("a\x1b[31mb", "x" * (MAX_TEXT + 1)):
        status(tmp_path, reason=reason, back=reason)
        assert updater.run() == UpdateRun("failed", STARTED, None, None, False)
    status(tmp_path, reason="x" * MAX_TEXT)
    assert updater.run() == UpdateRun("failed", STARTED, "x" * MAX_TEXT, None, False)
