"""Actual fixture PostgreSQL lifecycle, restore revocation, and local recovery."""

import os
import signal
import socket
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from threading import Event
from time import monotonic

import pytest
from bunnyui.domain.analysis_runs import RunState
from bunnyui.domain.auth import AuthError, digest
from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import SourceError
from bunnyui.domain.weather import Place
from bunnyui.domain.workspace import REFERENCE_TIME
from bunnyui.ports.plugins import ConfiguredSourceCollector
from bunnyui.runtime import cli, composition, database_health, roles
from bunnyui.runtime.composition import compose
from bunnyui.runtime.config import Config
from bunnyui.runtime.roles import mark_restored, run_connectors, run_worker
from bunnyui.runtime.source_providers import (
    SourceCollectorContext,
    SourceProvider,
    default_source_providers,
)
from bunnyui.runtime.source_supervisor import SourceSupervisor
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.projector import Projector
from bunnyui.storage.weather import PostgresWeatherFeed, PostgresWeatherRepository
from bunnyui.storage.weather_tables import WeatherAttemptRow
from bunnyui_meshcore import MANIFEST as MESHCORE_MANIFEST
from sqlalchemy import select, text, update

from backend.tests.analysis.desk import open_desk

pytestmark = pytest.mark.integration


def configuration(database: Database) -> Config:
    return Config(database.engine.url, digest("fixture-setup-token"))


def test_connector_worker_lifecycle_and_exclusive_lock_cleanup(
    database: Database, tmp_path: Path
) -> None:
    services = compose(configuration(database), database)
    stopped = Event()
    stopped.set()
    run_connectors(services, stopped, poll_seconds=0.01)
    assert services.observations.snapshot().nodes == ()
    with pytest.raises(RuntimeError, match="not started"):
        services.adapters[0].collect()
    stop = Event()
    progress = tmp_path / "progress"
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(run_worker, database, stop, poll_seconds=0.01, progress_path=progress)
        try:
            deadline = monotonic() + 5
            while not progress.exists() and monotonic() < deadline:
                stop.wait(0.01)
            assert database_health.progress_is_recent(progress)
            assert len(services.observations.snapshot().nodes) == 3
        finally:
            stop.set()
            worker.result(timeout=30)
    with Projector(database):
        pass
    run_connectors(services, stopped, poll_seconds=0.01)
    with Projector(database) as projector:
        assert projector.run_once() == 0


@dataclass(frozen=True)
class BeaconSettings:
    """Settings of an invented protocol that no default registry knows."""

    serial_number: str


def refuse_collector(_context: SourceCollectorContext) -> ConfiguredSourceCollector:
    raise AssertionError("no source is configured")


@pytest.mark.parametrize("fails", [False, True])
def test_connectors_supervise_with_the_composed_registry_and_stop_adapters(
    database: Database, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    providers = default_source_providers()
    providers.register(
        SourceProvider(
            kind="beacon",
            manifest=replace(MESHCORE_MANIFEST, id="bunnyui.beacon", source_kind="beacon"),
            settings_type=BeaconSettings,
            collector_factory=refuse_collector,
        )
    )
    monkeypatch.setattr(composition, "default_source_providers", lambda: providers)
    services = compose(configuration(database), database)
    (adapter,) = services.adapters
    supervisors: list[SourceSupervisor] = []

    class ObservedSupervisor(SourceSupervisor):
        def run(self, stop: Event, *, poll_seconds: float = 1.0) -> None:
            supervisors.append(self)
            # The adapters stay started for as long as supervision runs.
            adapter.collect()
            if fails:
                raise SourceError("supervisor_already_running", 409)
            super().run(stop, poll_seconds=poll_seconds)

    monkeypatch.setattr(roles, "SourceSupervisor", ObservedSupervisor)
    stopped = Event()
    stopped.set()
    expected = (
        pytest.raises(SourceError, match="supervisor_already_running") if fails else nullcontext()
    )
    with expected:
        run_connectors(services, stopped, poll_seconds=0.01)
    (supervisor,) = supervisors
    # An equal default registry would lose the composed provider.
    assert supervisor.providers is services.source_providers is providers
    assert supervisor.providers.kinds() == ("mqtt", "direct", "meshcore", "beacon")
    with pytest.raises(RuntimeError, match="not started"):
        adapter.collect()


class IdleHelper:
    """Stands in for one part of the connectors, and keeps what happened to it."""

    def __init__(self, fails: bool = False) -> None:
        self.fails, self.events, self.stop = fails, list[str](), Event()

    def start(self, stop: Event) -> None:
        self.stop = stop
        if self.fails:
            raise RuntimeError("no more threads")
        self.events.append("started")

    def join(self, timeout: float) -> None:
        assert 0 <= timeout <= roles.HELPER_STOP_SECONDS
        assert self.stop.is_set()
        self.events.append("joined")


def test_a_helper_that_cannot_start_ends_the_ones_before_it(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    helpers = {
        "VirtualNodeKeeper": IdleHelper(),
        "DecodingWorker": IdleHelper(),
        "PublicationKeeper": IdleHelper(),
        "ModelSender": IdleHelper(fails=True),
        "WeatherKeeper": IdleHelper(),
    }
    for name, helper in helpers.items():

        def create(*_values: object, helper: IdleHelper = helper, **options: object) -> IdleHelper:
            # The Ask sender fails before the summary sender attempts to start.
            return IdleHelper() if options.get("name") == "summary-model" else helper

        monkeypatch.setattr(roles, name, create)
    services, stop = compose(configuration(database), database), Event()
    with pytest.raises(RuntimeError, match="no more threads"):
        run_connectors(services, stop, poll_seconds=0.01)
    assert stop.is_set()
    assert [helper.events for helper in helpers.values()] == [["started", "joined"]] * 3 + [[], []]
    # The adapters stopped too.
    with pytest.raises(RuntimeError, match="not started"):
        services.adapters[0].collect()


@pytest.mark.parametrize("fixture_mode", [False, True])
def test_the_authored_replay_has_no_model_provider(
    database: Database, monkeypatch: pytest.MonkeyPatch, fixture_mode: bool
) -> None:
    given: list[tuple[object, object, object, IdleHelper]] = []

    def create(
        _requests: object,
        _opener: object,
        provider: object,
        scripted: object,
        *,
        name: str = "model",
        slots: int = 2,
    ) -> IdleHelper:
        helper = IdleHelper()
        given.append(((name, slots), provider, type(scripted), helper))
        return helper

    def create_weather(*_: object) -> IdleHelper:
        return IdleHelper()

    monkeypatch.setattr(roles, "ModelSender", create)
    # No part of a live installation may reach its provider here.
    monkeypatch.setattr(roles, "WeatherKeeper", create_weather)
    config = replace(configuration(database), fixture_mode=fixture_mode)
    services, stopped = compose(config, database), Event()
    stopped.set()
    run_connectors(services, stopped, poll_seconds=0.01)
    assert [item[:3] for item in given] == (
        [
            (("model", 2), None, roles.ScriptedModel),
            (("summary-model", 1), None, roles.ScriptedSummaryModel),
        ]
        if fixture_mode
        else [(("model", 2), roles.OpenRouter, roles.ScriptedModel)]
    )
    assert [item[3].events for item in given] == [["started", "joined"]] * len(given)


def test_the_waits_of_the_replay_weather_follow_the_present_time(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    feeds: list[PostgresWeatherFeed] = []

    def create(feed: PostgresWeatherFeed, _provider: object) -> IdleHelper:
        feeds.append(feed)
        return IdleHelper()

    monkeypatch.setattr(roles, "WeatherKeeper", create)
    services, stopped = compose(configuration(database), database), Event()
    stopped.set()
    run_connectors(services, stopped, poll_seconds=0.01)
    weather = PostgresWeatherRepository(database)
    weather.add_site("Fictional", Place(-47.9, -123.1), "session:fictional", "add")
    weather.save(0, True, "session:fictional", "on")
    started = utc_now()
    [feed] = feeds
    claim = feed.claim()
    assert claim is not None and claim.fetch.since < REFERENCE_TIME
    with database.session() as session:
        next_at = session.scalars(select(WeatherAttemptRow.next_at)).one()
    assert started < next_at < utc_now() + timedelta(hours=1)


def test_a_restore_ends_open_questions_before_it_revokes_their_access(
    database: Database,
) -> None:
    with open_desk(database) as desk:
        desk.configure()
        run = desk.start()
        services = compose(configuration(database), database)
        mark_restored(services)
        ended = desk.repository.run("owner", run.id)[1]
        assert (ended.state, ended.code) == (RunState.FAILED, "analysis_restored")
        # The revocation alone would settle a waiting question without any cost.
        assert desk.spent(run.id) == run.reserved
        assert not desk.repository.standing().settings.enabled


def test_offline_restore_revokes_sessions_credentials_and_changes_epoch(database: Database) -> None:
    services = compose(configuration(database), database)
    principal, session_token = services.auth.setup(
        "fixture-setup-token", "owner", "fixture-owner-password"
    )
    _, api_token = services.auth.issue_credential(
        principal, name="fixture", scopes=("observe:read",), expires_at=None, key="fixture-token"
    )
    assert api_token is not None
    # A new state is already paused, so only a resumed one shows that the restore pauses it.
    with database.session() as session:
        session.execute(update(RuntimeState).values(transmissions_paused=False))
    before = services.observations.snapshot()
    assert not before.transmissions_paused
    mark_restored(services)
    restored = services.observations.snapshot()
    assert restored.cursor != before.cursor
    assert restored.transmissions_paused
    with pytest.raises(AuthError):
        services.auth.authenticate(None, session_token)
    with pytest.raises(AuthError):
        services.auth.authenticate(f"Bearer {api_token}", None)


def test_cli_local_password_file_recovery_invalidates_existing_session(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = configuration(database)
    services = compose(config, database)
    _, old_token = services.auth.setup("fixture-setup-token", "owner", "fixture-owner-password")
    replacement = tmp_path / "replacement"
    replacement.write_text("fixture-replacement-password")
    replacement.chmod(0o600)

    def fixture_database(_url: object) -> Database:
        return database

    monkeypatch.setattr(cli, "Database", fixture_database)
    assert cli.run_role("recover", config, password_file=str(replacement)) == 0
    with pytest.raises(AuthError):
        services.auth.authenticate(None, old_token)
    principal, _ = services.auth.login("owner", "fixture-replacement-password", "fixture-recovery")
    assert principal.username == "owner"


def test_database_health_reports_a_schema_mismatch(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def fixture_database(_url: object) -> Database:
        return database

    def fixture_config(*, role: str) -> Config:
        assert role == "health"
        return configuration(database)

    monkeypatch.setattr(database_health, "Database", fixture_database)
    monkeypatch.setattr(database_health.Config, "from_env", fixture_config)
    assert database_health.main() == 0
    progress = tmp_path / "progress"
    monkeypatch.setenv("BUNNY_UI_WORKER_PROGRESS_PATH", str(progress))
    assert database_health.main() == 1
    progress.touch()
    assert database_health.main() == 0
    os.utime(progress, (0.0, 0.0))
    assert database_health.main() == 1
    progress.touch()
    with database.session() as session:
        session.execute(text("UPDATE alembic_version SET version_num='future'"))
    assert database_health.main() == 1


def test_shutdown_handler_requests_stop_and_restores_previous_handlers() -> None:
    stop = Event()
    previous = signal.getsignal(signal.SIGTERM)
    with cli.shutdown_signals(stop):
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        handler(signal.SIGTERM, None)
        assert stop.is_set()
    assert signal.getsignal(signal.SIGTERM) == previous


def test_app_role_uses_explicit_server_policy_and_composed_factory(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fixture_database(_url: object) -> Database:
        return database

    calls: list[dict[str, object]] = []

    opened = [socket.socket()]

    def fixture_sockets(_config: Config) -> list[socket.socket]:
        return opened

    def fixture_server(_application: object, sockets: object, **options: object) -> None:
        assert sockets is opened
        calls.append(options)

    monkeypatch.setattr(cli, "Database", fixture_database)
    monkeypatch.setattr(cli, "listen", fixture_sockets)
    monkeypatch.setattr(cli, "serve", fixture_server)
    assert cli.run_role("app", configuration(database)) == 0
    assert calls[0]["proxy_headers"] is False
    assert calls[0]["access_log"] is False
    opened[0].close()
    assert isinstance(calls[0]["log_config"], dict)


def test_worker_drains_backlog_before_polling_and_exposes_pending_age(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bunnyui.storage.observations import PostgresObservationRepository
    from bunnyui_fixture import FixtureAdapter

    repository = PostgresObservationRepository(database)
    adapter = FixtureAdapter()
    adapter.start(repository)
    adapter.collect()
    adapter.stop()
    with Projector(database) as projector:
        projector.run_once()
    node = repository.read_snapshot().nodes[0]
    for index in range(251):
        repository.append_watch(node.id, bool(index % 2), f"worker-backlog-{index}")
    before = repository.read_snapshot()
    assert before.pending_work == 251 and before.oldest_pending_at is not None
    assert before.projection_lag_seconds is not None and before.projection_lag_seconds >= 0
    batches: list[int] = []
    original = Projector.run_once
    stop = Event()

    def record(projector: Projector, limit: int = 100) -> int:
        result = original(projector, limit)
        batches.append(result)
        return result

    def first_poll(_seconds: float | None = None) -> bool:
        stop.set()
        return True

    monkeypatch.setattr(Projector, "run_once", record)
    monkeypatch.setattr(stop, "wait", first_poll)
    run_worker(database, stop)
    assert batches == [100, 100, 51]
    after = repository.read_snapshot()
    assert after.pending_work == 0 and after.oldest_pending_at is None
    assert after.projection_lag_seconds is None


def test_worker_recreates_projector_after_actual_lock_session_loss(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bunnyui.storage.observations import PostgresObservationRepository
    from bunnyui_fixture import FixtureAdapter

    repository = PostgresObservationRepository(database)
    adapter = FixtureAdapter()
    adapter.start(repository)
    adapter.collect()
    adapter.stop()
    instances: list[Projector] = []
    stop = Event()

    class InterruptedProjector(Projector):
        def __init__(self, database: Database) -> None:
            super().__init__(database)
            instances.append(self)

        def run_once(self, limit: int = 100) -> int:
            if len(instances) == 1:
                with database.session() as session:
                    assert session.scalar(
                        text("SELECT pg_terminate_backend(:pid)"), {"pid": self._pid}
                    )
            result = super().run_once(limit)
            stop.set()
            return result

    monkeypatch.setattr(roles, "Projector", InterruptedProjector)
    run_worker(database, stop, poll_seconds=0.01)
    assert len(instances) == 2 and repository.read_snapshot().pending_work == 0
    assert len(repository.read_snapshot().nodes) == 3
