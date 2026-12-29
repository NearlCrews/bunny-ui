"""The process that holds the key: what it opens, when it checks, and whom it cannot delay."""

import asyncio
import base64
import socket
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import pytest
from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.analysis_runs import (
    Budgets,
    KeyState,
    KeyStatus,
    ModelError,
    Reply,
    RunState,
    TurnState,
)
from bunnyui.ports.analysis import ModelRequest, SealedProviderKey
from bunnyui.runtime import model_sender, openrouter
from bunnyui.runtime.analysis_worker import AnalysisWorker
from bunnyui.runtime.model_sender import ModelSender
from bunnyui.runtime.openrouter import OpenRouter
from bunnyui.security.secrets import HpkeSecretOpener, MappingPrivateKeys
from bunnyui.storage.database import Database
from bunnyui.storage.model_requests import PostgresModelRequests
from bunnyui.storage.models import RuntimeState
from bunnyui_fixture.model import ScriptedModel
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2, portnums_pb2
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from backend.tests.analysis.desk import KEY, USABLE, Desk, answered, open_desk
from backend.tests.analysis.test_mesh_facts import at
from backend.tests.direct.fake_gateway import PEER, FakeGateway
from backend.tests.direct.test_runtime import SOURCE as RADIO
from backend.tests.direct.test_runtime import collector, eventually, live_count, running, seed

pytestmark = pytest.mark.integration


def wait_for(condition: Callable[[], bool], seconds: float = 15.0) -> None:
    deadline = monotonic() + seconds
    while not condition():
        assert monotonic() < deadline, "nothing happened in time"
        sleep(0.02)


def state(desk: Desk) -> KeyState:
    return desk.repository.standing().settings.key.state


def test_the_key_exists_only_in_its_sealed_form(
    desk: Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    desk.provider.replies = [RuntimeError(KEY)]
    desk.finish(desk.start())
    assert desk.provider.keys == [KEY]
    encoded = base64.b64encode(KEY.encode()).decode()
    with desk.database.session() as session:
        tables = session.scalars(
            text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
        ).all()
        for table in tables:
            for row in session.scalars(text(f'SELECT to_jsonb(t)::text FROM "{table}" t')):
                assert KEY not in row and encoded not in row, table
                assert KEY.encode().hex() not in row, table
    # No export contains it either.
    for kind in ("nodes", "traffic", "links", "summary"):
        window = {"since": at(0).isoformat(), "until": at(24).isoformat()}
        response = desk.harness.client.get(f"/api/v1/exports/{kind}", params=window)
        assert response.status_code == 200, response.text
        assert KEY not in response.text and encoded not in response.text
    written = capsys.readouterr()
    assert KEY not in written.out + written.err
    assert "RuntimeError" in written.err


def test_a_new_key_is_checked_once_and_then_every_six_hours(desk: Desk) -> None:
    revision = desk.repository.standing().settings.revision
    desk.settings.store_key(desk.owner, KEY, revision, str(uuid4()))
    assert state(desk) is KeyState.UNCHECKED
    sender = desk.sender

    def status(found: KeyState) -> KeyStatus:
        return KeyStatus(found, checked_at=desk.clock())

    desk.provider.status = status(KeyState.UNREACHABLE)
    sender.upkeep()
    assert state(desk) is KeyState.UNREACHABLE
    desk.provider.status = status(KeyState.USABLE)
    sender.upkeep()
    assert state(desk) is KeyState.UNREACHABLE
    desk.clock.forward(minutes=1)
    desk.provider.status = status(KeyState.USABLE)
    sender.upkeep()
    assert state(desk) is KeyState.USABLE
    checks = len(desk.provider.keys)
    desk.clock.forward(hours=5)
    sender.upkeep()
    assert len(desk.provider.keys) == checks
    # An outage does not discard a key that worked before.
    desk.clock.forward(hours=2)
    desk.provider.status = status(KeyState.UNREACHABLE)
    sender.upkeep()
    assert (state(desk), len(desk.provider.keys)) == (KeyState.USABLE, checks + 1)


def test_a_key_that_the_provider_refuses_stops_the_next_question(desk: Desk) -> None:
    desk.provider.replies = [ModelError("provider_key_refused", charged=False)]
    desk.provider.status = KeyStatus(KeyState.REFUSED)
    ended = desk.finish(desk.start())
    assert (ended.state, ended.code) == (RunState.FAILED, "provider_key_refused")
    assert state(desk) is KeyState.REFUSED


def test_a_key_that_cannot_be_opened_sends_nothing(desk: Desk) -> None:
    run = desk.start()
    closed = ModelSender(
        desk.requests,
        lambda: HpkeSecretOpener(MappingPrivateKeys({})),
        desk.provider.open,
        ScriptedModel(),
        desk.clock,
    )
    assert closed.send_once(Event())
    ended = desk.run(run.id)
    assert (ended.code, ended.cost, desk.provider.seen) == ("provider_key_unusable", 0, [])


def test_a_result_for_an_older_key_changes_nothing(desk: Desk) -> None:
    before = desk.requests.sealed_key().revision
    revision = desk.repository.standing().settings.revision
    desk.settings.store_key(desk.owner, KEY, revision, str(uuid4()))
    desk.requests.report_key(before, USABLE)
    assert state(desk) is KeyState.UNCHECKED


def store_key(desk: Desk, key: str) -> None:
    revision = desk.repository.standing().settings.revision
    desk.settings.store_key(desk.owner, key, revision, str(uuid4()))


def change_model(desk: Desk, _run: str, _caller: str) -> None:
    settings = desk.repository.standing().settings
    desk.settings.save(
        desk.owner, settings.revision, True, "openai/gpt-6.2-sol", Budgets(), str(uuid4())
    )


CHANGES: dict[str, tuple[Callable[[Desk, str, str], object], RunState, str | None]] = {
    "model changed": (change_model, RunState.FAILED, "analysis_settings_changed"),
    "canceled": (
        lambda desk, run, _caller: desk.questions.cancel(desk.owner, run),
        RunState.CANCELED,
        None,
    ),
    "turned off": (
        lambda desk, _run, _caller: desk.limit(Budgets(), enabled=False),
        RunState.FAILED,
        "analysis_disabled",
    ),
    "new key": (
        lambda desk, _run, _caller: store_key(desk, KEY),
        RunState.FAILED,
        "provider_key_unusable",
    ),
    "deleted key": (
        lambda desk, _run, _caller: desk.settings.delete_key(
            desk.owner, desk.repository.standing().settings.revision, str(uuid4())
        ),
        RunState.FAILED,
        "provider_not_configured",
    ),
    "revoked access": (
        lambda desk, _run, caller: desk.auth.revoke_credential(desk.owner, caller),
        RunState.FAILED,
        "analysis_access_changed",
    ),
    "too late": (
        lambda desk, _run, _caller: desk.clock.forward(minutes=6),
        RunState.INCOMPLETE,
        "analysis_timed_out",
    ),
}


class Between:
    """Change something after a request was taken, and directly before its first attempt."""

    def __init__(self, requests: PostgresModelRequests, change: Callable[[], object]) -> None:
        self._requests, self._change = requests, change

    def next_request(self) -> ModelRequest | None:
        taken = self._requests.next_request()
        self._change()
        return taken

    def __getattr__(self, name: str) -> object:
        return getattr(self._requests, name)


@pytest.mark.parametrize("attempt", [1, 2])
@pytest.mark.parametrize("name", CHANGES)
def test_a_change_directly_before_an_attempt_stops_it(desk: Desk, name: str, attempt: int) -> None:
    change, expected, code = CHANGES[name]
    caller = desk.owner
    if name == "revoked access":
        caller = desk.caller("observe:read", "analysis:use", "analysis:cloud")
    run = desk.start(by=caller)

    def apply() -> None:
        change(desk, run.id, caller.id)

    if attempt == 1:
        requests = Between(desk.requests, apply)
    else:
        requests = desk.requests
        busy = ModelError("model_rate_limited", charged=False, retry=True, after=0)
        desk.provider.replies = [lambda _: apply() or busy, answered()]
    sender = ModelSender(
        requests,  # pyright: ignore[reportArgumentType]
        lambda: desk.opener,
        desk.provider.open,
        ScriptedModel(),
        desk.clock,
    )
    assert sender.send_once(Event())
    assert len(desk.provider.seen) == attempt - 1
    owner = "owner" if caller.kind == "session" else f"credential:{caller.id}"
    ended = desk.repository.run(owner, run.id)[1]
    assert (ended.state, ended.code, ended.cost) == (expected, code, 0)
    [turn] = ended.turns
    # Only a request that reached the provider counts as sent.
    assert (turn.state, turn.sent_at is not None) == (TurnState.FAILED, attempt == 2)
    assert desk.spent(run.id) == 0


def test_a_second_attempt_uses_the_present_key(desk: Desk) -> None:
    other = KEY[:-4] + "0000"

    def replace_key(_: object) -> ModelError:
        store_key(desk, other)
        desk.requests.report_key(desk.requests.sealed_key().revision, USABLE)
        return ModelError("model_rate_limited", charged=False, retry=True, after=0)

    desk.provider.replies = [replace_key, answered()]
    assert desk.finish(desk.start()).state is RunState.COMPLETED
    assert desk.provider.keys == [KEY, other]


@pytest.mark.parametrize("phase", ["claim", "permit"])
def test_shutdown_before_provider_send_records_a_known_unsent_request(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    stop = Event()
    run = desk.start()
    if phase == "claim":
        claim = desk.requests.next_request

        def stop_after_claim() -> ModelRequest | None:
            request = claim()
            stop.set()
            return request

        monkeypatch.setattr(desk.requests, "next_request", stop_after_claim)
    else:
        permit = desk.requests.permit

        def stop_after_permit(request: ModelRequest) -> SealedProviderKey:
            key = permit(request)
            stop.set()
            return key

        monkeypatch.setattr(desk.requests, "permit", stop_after_permit)
    assert desk.sender.send_once(stop)
    assert desk.provider.seen == []
    ended = desk.run(run.id)
    [turn] = ended.turns
    assert (ended.state, ended.code, ended.cost) == (RunState.FAILED, "model_sender_stopped", 0)
    assert turn.sent_at is None


class Away(PostgresModelRequests):
    """A database that is away when a result arrives."""

    failures, tries = 0, 0
    failed: Callable[[], object] = staticmethod(lambda: None)

    def record(self, request: ModelRequest, result: Reply | ModelError) -> None:
        self.tries += 1
        if self.tries <= self.failures:
            self.failed()
            raise OperationalError("fictional", None, Exception("fictional"))
        super().record(request, result)


def test_a_known_result_waits_for_the_database(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_sender, "RECORD_PAUSE", 0.01)
    away = Away(desk.database, desk.clock)
    desk.requests, away.failures = away, 3
    run = desk.start()
    assert desk.sender.send_once(Event())
    assert (away.tries, len(desk.provider.seen)) == (4, 1)
    assert desk.run(run.id).state is RunState.WORKING
    assert desk.finish(run).cost == 1_000


@pytest.mark.parametrize("stopped", [False, True])
def test_the_wait_for_the_database_ends(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, stopped: bool
) -> None:
    monkeypatch.setattr(model_sender, "RECORD_PAUSE", 30 if stopped else 0.01)
    if not stopped:
        monkeypatch.setattr(model_sender, "RECORD_SECONDS", 0.2)
    stop = Event()
    away = Away(desk.database, desk.clock)
    desk.requests, away.failures = away, 1_000_000
    if stopped:
        away.failed = stop.set
    desk.start()
    started = monotonic()
    with pytest.raises(OperationalError):
        desk.sender.send_once(stop)
    # A stop ends the wait of 30 seconds, and allows one more try.
    assert away.tries == 2 if stopped else away.tries > 2
    assert monotonic() - started < 25
    assert len(desk.provider.seen) == 1


def test_the_authored_replay_never_opens_a_stored_key(desk: Desk) -> None:
    with desk.database.session() as session:
        session.get_one(RuntimeState, 1).fixture_mode = True
    store_key(desk, KEY)

    def opener() -> HpkeSecretOpener:
        raise AssertionError("the replay needs no key")

    sender = ModelSender(desk.requests, opener, None, ScriptedModel(), desk.clock)
    run = desk.start()
    sender.upkeep()
    assert sender.send_once(Event())
    assert desk.run(run.id).state is RunState.WORKING
    assert state(desk) is KeyState.UNCHECKED


@pytest.mark.parametrize(
    ("reports", "expected"),
    [
        ([(1, KeyState.REFUSED), (0, KeyState.USABLE)], KeyState.REFUSED),
        ([(1, KeyState.REFUSED), (1, KeyState.USABLE)], KeyState.REFUSED),
        ([(1, KeyState.USABLE), (1, KeyState.REFUSED)], KeyState.REFUSED),
        ([(1, KeyState.REFUSED), (2, KeyState.USABLE)], KeyState.USABLE),
        ([(1, KeyState.USABLE), (0, KeyState.EXHAUSTED)], KeyState.USABLE),
    ],
)
def test_an_older_check_of_a_key_changes_nothing(
    desk: Desk, reports: list[tuple[int, KeyState]], expected: KeyState
) -> None:
    revision, now = desk.requests.sealed_key().revision, desk.clock()
    for minutes, found in reports:
        checked = now + timedelta(minutes=minutes)
        desk.requests.report_key(revision, KeyStatus(found, checked_at=checked))
    assert state(desk) is expected


def test_a_key_that_expires_between_two_checks_sends_nothing(desk: Desk) -> None:
    status = KeyStatus(KeyState.USABLE, expires_at=desk.clock() + timedelta(minutes=2))
    desk.requests.report_key(desk.requests.sealed_key().revision, status)
    run, preview = desk.start(), desk.preview()
    desk.clock.forward(minutes=2)
    shown = desk.harness.client.get("/api/v1/analysis/provider").json()
    assert shown["settings"]["key"]["state"] == "refused"
    with pytest.raises(AnalysisError, match="provider_key_unusable"):
        desk.questions.start(desk.owner, preview.id)
    assert not desk.sender.send_once(Event())
    ended = desk.run(run.id)
    assert (ended.state, ended.code) == (RunState.FAILED, "provider_key_unusable")
    assert (ended.cost, desk.provider.seen) == (0, [])


def test_a_step_that_hangs_does_not_keep_the_app_alive(desk: Desk) -> None:
    entered, release, stop = Event(), Event(), Event()

    class Hanging:
        def expire(self) -> int:
            return 0

        def work(self) -> bool:
            entered.set()
            return release.wait(30)

    worker = AnalysisWorker(Hanging())  # pyright: ignore[reportArgumentType]
    worker.start(stop)
    assert entered.wait(10)
    stop.set()
    worker.join(0.2)
    # The step still hangs, so the join did not wait for its end.
    thread = worker._thread  # pyright: ignore[reportPrivateUsage]
    assert thread is not None and thread.is_alive() and thread.daemon
    release.set()
    thread.join(10)


def test_two_silent_requests_delay_neither_a_person_nor_a_stop(desk: Desk) -> None:
    """Both senders wait for a silent host. Everything else continues, also the shutdown.

    Whatever waited for a request would return only after that request had ended. So each check
    is that the requests are still silent, and not how long something took.
    """
    desk.provider.answers.clear()
    first, second = desk.start(), desk.start()
    stop, sender, worker = Event(), desk.sender, AnalysisWorker(desk.questions)
    sender.start(stop)
    worker.start(stop)
    try:
        wait_for(lambda: desk.provider.silent == 2)
        window = {"since": at(0).isoformat(), "until": at(24).isoformat()}
        assert desk.harness.read("/analysis/snapshot", **window)["facts"]
        assert desk.preview().state is RunState.DRAFT
        assert desk.questions.cancel(desk.owner, first.id)[1].state is RunState.CANCELED
        assert desk.provider.silent == 2
        desk.provider.answers.set()
        wait_for(lambda: desk.run(second.id).state is RunState.COMPLETED)
        assert desk.run(first.id).state is RunState.CANCELED

        desk.provider.answers.clear()
        desk.start()
        wait_for(lambda: desk.provider.silent == 1)
        stop.set()
        sender.join(0.5)
        worker.join()
        assert desk.provider.silent == 1
    finally:
        stop.set()
        desk.provider.answers.set()
        sender.join()
        worker.join()


def test_a_silent_host_does_not_delay_the_collection(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One process collects from a radio while each of its requests to the model host hangs."""
    host = socket.create_server(("127.0.0.1", 0))
    monkeypatch.setattr(openrouter, "API", f"http://127.0.0.1:{host.getsockname()[1]}/api/v1")

    async def check(desk: Desk) -> float:
        async with FakeGateway() as gateway:
            repository = seed(database, gateway.port)
            generation = repository.start_generation(RADIO, 2)
            worker = collector(database, generation, tmp_path / "spool")
            async with running(worker):
                await eventually(lambda: live_count(database) == 2)
                lags: list[float] = []
                for number in range(20):
                    started = monotonic()
                    name = mesh_pb2.User(id=f"!{PEER:08x}", long_name=f"Fictional {number}")
                    await gateway.send(
                        gateway.live_packet(
                            portnums_pb2.NODEINFO_APP, name.SerializeToString(), 5000 + number
                        )
                    )
                    await eventually(lambda found=3 + number: live_count(database) == found)
                    lags.append(monotonic() - started)
                states = {desk.run(run.id).state for run in runs}
                assert states == {RunState.ASKING}
                return max(lags)

    with open_desk(database) as desk:
        desk.configure()
        runs = [desk.start(), desk.start()]
        stop = Event()
        sender = ModelSender(
            desk.requests, lambda: desk.opener, OpenRouter, ScriptedModel(), desk.clock
        )
        sender.start(stop)
        try:
            wait_for(lambda: all(desk.run(run.id).state is RunState.ASKING for run in runs))
            lag = asyncio.run(check(desk))
            print(f"highest collection lag: {lag:.3f} s")
            assert lag < 1
        finally:
            stop.set()
            host.close()
            sender.join(0.1)


def test_the_threads_finish_a_question_without_help(desk: Desk) -> None:
    desk.provider.replies = [answered()]
    run = desk.start()
    stop, sender, worker = Event(), desk.sender, AnalysisWorker(desk.questions)
    sender.start(stop)
    worker.start(stop)
    try:
        wait_for(lambda: desk.run(run.id).state is RunState.COMPLETED)
    finally:
        stop.set()
        sender.join()
        worker.join()


def test_no_code_outside_of_the_adapter_names_the_provider_host() -> None:
    root = Path(__file__).parents[2] / "src"
    found = [path.name for path in root.rglob("*.py") if "openrouter.ai/api" in path.read_text()]
    assert found == ["openrouter.py"]
