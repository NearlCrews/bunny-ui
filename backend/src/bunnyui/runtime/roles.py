"""Process roles with explicit ownership and clean shutdown."""

import json
import sys
from datetime import datetime
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Protocol

from bunnyui.domain.observations import utc_now
from bunnyui.domain.workspace import REFERENCE_TIME
from bunnyui.ports.plugins import ObservationAdapter
from bunnyui.runtime.analysis_maintenance import AnalysisMaintenance
from bunnyui.runtime.command_maintenance import CommandMaintenance
from bunnyui.runtime.composition import Services
from bunnyui.runtime.decoding_worker import DecodingWorker
from bunnyui.runtime.message_worker import MessageWorker
from bunnyui.runtime.model_sender import ModelSender
from bunnyui.runtime.open_meteo import OpenMeteo
from bunnyui.runtime.openrouter import OpenRouter
from bunnyui.runtime.publication_keeper import PublicationKeeper
from bunnyui.runtime.radio_check import RadioCheckKeeper
from bunnyui.runtime.rule_worker import RuleWorker
from bunnyui.runtime.source_supervisor import SourceSupervisor, secret_opener
from bunnyui.runtime.storage_maintenance import StorageMaintenance
from bunnyui.runtime.virtual_node_process import VirtualNodeKeeper
from bunnyui.runtime.weather_keeper import WeatherKeeper
from bunnyui.storage.database import Database
from bunnyui.storage.model_requests import PostgresModelRequests
from bunnyui.storage.partition_maintenance import PartitionHeadroom
from bunnyui.storage.projector import Projector, ProjectorBusy, ProjectorLostLock
from bunnyui.storage.summary_requests import PostgresSummaryRequests
from bunnyui.storage.weather import PostgresWeatherFeed
from bunnyui_fixture.model import ScriptedModel
from bunnyui_fixture.summary_model import ScriptedSummaryModel
from bunnyui_fixture.weather import AuthoredWeather
from sqlalchemy.exc import SQLAlchemyError

MAINTENANCE_SECONDS = 3600.0
MAINTENANCE_RETRY_SECONDS = 30.0
# The source supervisor can use 15 seconds. Compose gives the whole role 35 seconds.
HELPER_STOP_SECONDS = 17.0


class PartitionSchedule:
    """Maintain partitions on time, whether or not any work arrives."""

    def __init__(self) -> None:
        self._due = monotonic()
        self._degraded = False

    def run_if_due(self, projector: Projector) -> None:
        if monotonic() < self._due:
            return
        headroom = projector.maintain_partitions()
        # A lock can prevent creation. Try again long before the remaining days run out.
        wait = MAINTENANCE_SECONDS if headroom.complete else MAINTENANCE_RETRY_SECONDS
        self._due = monotonic() + wait
        self._report(headroom)

    def _report(self, headroom: PartitionHeadroom) -> None:
        if headroom.degraded == self._degraded:
            return
        self._degraded = headroom.degraded
        state = "degraded" if headroom.degraded else "recovered"
        event = {"event": "partition_headroom", "state": state, "days": headroom.days}
        print(json.dumps(event), file=sys.stderr)


def run_worker(
    database: Database,
    stop: Event,
    *,
    poll_seconds: float = 1.0,
    free_space_path: Path | None = None,
    progress_path: Path | None = None,
) -> None:
    retry_seconds = poll_seconds
    batch_size = 100
    partitions = PartitionSchedule()
    commands = CommandMaintenance(database)
    rules = RuleWorker()
    messages = MessageWorker()
    analysis = AnalysisMaintenance()
    maintenance = StorageMaintenance(database.engine, free_space_path=free_space_path)
    progress_due = 0.0
    degraded = False
    if progress_path is not None:
        progress_path.unlink(missing_ok=True)
    while not stop.is_set():
        try:
            with Projector(database) as projector:
                while not stop.is_set():
                    partitions.run_if_due(projector)
                    processed = projector.run_once(limit=batch_size)
                    commands.run_if_due()
                    rules.run_if_due(projector)
                    messages.run_if_due(projector)
                    analysis.run_if_due(projector)
                    retry_seconds = poll_seconds
                    # A full batch can have more work behind it. Drain it before
                    # polling so the admission rate does not impose a fixed lag.
                    drained = processed < batch_size
                    more = not stop.is_set() and maintenance.run(projector, busy=not drained)
                    now = monotonic()
                    if progress_path is not None and now >= progress_due:
                        progress_path.touch()
                        progress_due = now + 5.0
                    if degraded:
                        print(
                            json.dumps({"event": "worker_progress", "state": "recovered"}),
                            file=sys.stderr,
                        )
                        degraded = False
                    if drained:
                        # The next maintenance step follows at once, after any new work.
                        stop.wait(0 if more else poll_seconds)
        except ProjectorBusy, ProjectorLostLock, SQLAlchemyError:
            # A lost session also loses its advisory lock. A new instance must
            # reacquire ownership before processing any further committed work.
            if not degraded:
                print(
                    json.dumps({"event": "worker_progress", "state": "degraded"}), file=sys.stderr
                )
                degraded = True
            stop.wait(retry_seconds)
            retry_seconds = min(max(retry_seconds * 2, 0.01), 5.0)


class Helper(Protocol):
    """A part of the connectors with threads of its own."""

    def start(self, stop: Event) -> None: ...

    def join(self, timeout: float) -> None: ...


def run_connectors(services: Services, stop: Event, *, poll_seconds: float = 1.0) -> None:
    started: list[ObservationAdapter] = []
    try:
        for adapter in services.adapters:
            adapter.start(services.work)
            started.append(adapter)
            adapter.collect()
        supervisor = SourceSupervisor(services.config, services.database, services.source_providers)
        apps = VirtualNodeKeeper(
            services.config, services.database, lambda: supervisor.acquired_before
        )
        decoding = DecodingWorker(
            services.config, services.database, lambda: supervisor.acquired_before
        )
        names = PublicationKeeper(
            services.config, services.database, lambda: supervisor.acquired_before
        )
        checks = RadioCheckKeeper(
            services.config, services.database, lambda: supervisor.acquired_before
        )
        models = ModelSender(
            PostgresModelRequests(services.database),
            lambda: secret_opener(services.config),
            None if services.config.fixture_mode else OpenRouter,
            ScriptedModel(),
        )
        # The authored replay ends at its reference time, and its weather needs no network. Only
        # the waits between its requests follow the present time, because they must end.
        weather = (
            WeatherKeeper(
                PostgresWeatherFeed(services.database, _replay_clock, utc_now),
                AuthoredWeather(_replay_clock),
            )
            if services.config.fixture_mode
            else WeatherKeeper(PostgresWeatherFeed(services.database), OpenMeteo())
        )
        threads: tuple[Helper, ...] = (apps, decoding, names, checks, models, weather)
        if services.config.fixture_mode:
            threads += (
                ModelSender(
                    PostgresSummaryRequests(services.database),
                    lambda: secret_opener(services.config),
                    None,
                    ScriptedSummaryModel(),
                    slots=1,
                    name="summary-model",
                ),
            )
        running: list[Helper] = []
        try:
            for thread in threads:
                thread.start(stop)
                running.append(thread)
            supervisor.run(stop, poll_seconds=poll_seconds)
        finally:
            # An error also ends this role, and the threads follow only this signal.
            stop.set()
            deadline = monotonic() + HELPER_STOP_SECONDS
            for thread in running:
                thread.join(max(0.0, deadline - monotonic()))
    finally:
        for adapter in reversed(started):
            adapter.stop()


def _replay_clock() -> datetime:
    return REFERENCE_TIME


def mark_restored(services: Services) -> None:
    # Restore is an offline operation. End the questions at their highest cost, revoke
    # credentials, and then change the epoch while retaining the projector lock. A failure
    # prevents role startup.
    with Projector(services.database) as projector:
        services.questions.restore()
        services.auth.restore_revoke()
        projector.reset_epoch()
