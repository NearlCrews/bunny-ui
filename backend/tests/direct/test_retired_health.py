"""Final contention status of a retired direct child, through the real projection.

Processes are scripted, so that a child can outlive its retirement and report late.
Generations, committed work, and projected health use the isolated database.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.ingestion import IngestionDelivery, MeshObservation
from bunnyui.domain.observations import utc_now
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import SourceHealth
from bunnyui.runtime import source_supervisor
from bunnyui.runtime.source_supervisor import SHUTDOWN_TIMEOUT, SourceSupervisor
from bunnyui.services.sources import SourceService
from bunnyui.storage import ingestion, source_projection, source_runtime, sources
from bunnyui.storage.automation_gate import recent_utilization
from bunnyui.storage.database import Database
from bunnyui.storage.ingestion import PostgresIngestionRepository
from bunnyui.storage.models import CommittedWork
from bunnyui.storage.projector import Projector
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.source_tables import SourceConfigurationRow, SourceCoverageRow, SourceHealthRow
from bunnyui.storage.sources import PostgresSourceRepository
from sqlalchemy import select

from .test_runtime import SOURCE, SupervisorClock, manual_supervisor, project, seed
from .test_supervision import FakeProcess, FakeSpawnContext, silence_third_session

pytestmark = pytest.mark.integration


def last_observation() -> SourceHealth:
    """Describe a verified session whose radio probe is still pending."""
    now = utc_now()
    return SourceHealth(
        state="limited",
        code="radio_probe_pending",
        note="Fictional collector status.",
        last_received_at=now,
        received=7,
        decoded=5,
        opaque=2,
        reconnects=2,
        radio_node_id="!11223344",
        radio_firmware="fictional-firmware",
        transport="tcp",
        radio_verified_at=now,
        probe_active=True,
        probe_coverage_limited=True,
        probe_started_at=now,
        demotion_counts={"configuration_cache_or_pending_probe": 1},
    )


@dataclass
class Retired:
    """A source whose third verified session was retired, but has not exited."""

    database: Database
    supervisor: SourceSupervisor
    clock: SupervisorClock
    process: FakeProcess

    def reconcile(self) -> None:
        self.supervisor.admission.set()
        self.supervisor.reconcile()

    def report(self, health: SourceHealth, generation: int = 3) -> None:
        """Submit a status exactly as that generation's collector would."""
        repository = SourceRuntimeRepository(self.database)
        assert repository.health(repository.load(SOURCE, 2, generation), health)

    def observed(self) -> SourceHealth:
        project(self.database)
        (source,) = PostgresSourceRepository(self.database).direct_sources()
        return source.health

    def generation(self) -> int:
        with self.database.session() as session:
            row = session.get(SourceConfigurationRow, SOURCE)
            assert row is not None
            return row.generation

    def submitted(self) -> list[tuple[int, str, str | None]]:
        with self.database.session() as session:
            return [
                (
                    work.payload["generation"],
                    work.payload["health"]["state"],
                    work.payload["health"]["transport"],
                )
                for work in session.scalars(
                    select(CommittedWork)
                    .where(CommittedWork.kind == "mqtt.source.health")
                    .order_by(CommittedWork.created_at)
                )
            ]


@pytest.fixture
def retired(database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Retired:
    clock = SupervisorClock()
    monkeypatch.setattr(source_supervisor, "time", clock)
    seed(database, 9)
    supervisor = manual_supervisor(database, tmp_path)
    spawn = FakeSpawnContext([])

    def get_fake_context(_method: str) -> FakeSpawnContext:
        return spawn

    monkeypatch.setattr(source_supervisor.multiprocessing, "get_context", get_fake_context)
    process = silence_third_session(supervisor, SOURCE, clock)
    process.ignores_kill = True
    return Retired(database, supervisor, clock, process)


@pytest.mark.parametrize("stops_cleanly", [True, False])
def test_contention_outlives_the_last_report_of_a_slowly_stopping_child(
    retired: Retired, stops_cleanly: bool
) -> None:
    last = last_observation()
    retired.report(last)
    if stops_cleanly:
        last = replace(
            last, state="stopped", received=9, probe_active=False, probe_coverage_limited=False
        )
        retired.report(last)
    late = [(3, "limited", "tcp"), (3, "stopped", "tcp")][: 1 + stops_cleanly]
    assert retired.submitted() == late
    assert retired.observed() == last

    # An unconfirmed exit permits neither the final status nor a replacement.
    for _ in range(2):
        retired.clock.advance(SHUTDOWN_TIMEOUT)
        retired.reconcile()
    assert SOURCE in retired.supervisor.stopping and retired.generation() == 3
    assert retired.submitted() == late

    retired.process.alive = False
    retired.reconcile()
    assert retired.supervisor.stopping == {} and retired.process.closed
    assert retired.submitted() == [*late, (3, "contended", "tcp")]
    contended = retired.observed()
    assert contended == replace(
        last,
        state="contended",
        code="radio_connection_flapping",
        note=contended.note,
        probe_active=False,
        probe_coverage_limited=False,
    )
    assert contended.note.startswith("Another client or gateway failure")

    # The diagnostic remains for the rest of the 60-second backoff.
    retired.clock.advance(20)
    retired.reconcile()
    assert retired.supervisor.children == {} and retired.generation() == 3
    assert retired.observed() == contended

    retired.clock.advance(60)
    retired.reconcile()
    assert SOURCE in retired.supervisor.children and retired.generation() == 4
    retired.report(SourceHealth(state="connected", received=1, transport="tcp"), generation=4)
    replacement = retired.observed()
    assert (replacement.state, replacement.received) == ("connected", 1)


@pytest.mark.parametrize("change", ["revision", "disabled", "generation", "epoch"])
def test_pending_contention_cannot_describe_a_superseded_launch(
    retired: Retired, change: str
) -> None:
    database = retired.database
    service = SourceService(PostgresSourceRepository(database), None)
    (source,) = service.direct_sources()
    if change in {"revision", "disabled"}:
        service.save_direct_source(
            replace(source.settings, name="Edited gateway", enabled=change == "revision"),
            "fixture",
            "edit",
            source_id=SOURCE,
            revision=2,
        )
    elif change == "generation":
        assert SourceRuntimeRepository(database).start_generation(SOURCE, 2).generation == 4
    else:
        project(database)
        with Projector(database) as projector:
            projector.reset_epoch()
        # A restore keeps the revision and generation, so only the epoch differs.
        assert retired.generation() == 3
    before = retired.observed()

    retired.process.alive = False
    retired.reconcile()
    assert retired.supervisor.stopping == {} and retired.process.closed
    assert retired.submitted() == []
    after = retired.observed()
    assert after == before and after.state != "contended"


def test_contention_does_not_inherit_counters_from_an_earlier_generation(
    database: Database,
) -> None:
    repository = seed(database, 9)
    observed = replace(last_observation(), state="connected")
    assert repository.health(repository.start_generation(SOURCE, 2), observed)
    project(database)
    status = SourceHealth(
        state="contended", code="radio_connection_flapping", transport="tcp", reconnects=3
    )
    assert repository.health(repository.start_generation(SOURCE, 2), status)
    project(database)
    (source,) = PostgresSourceRepository(database).direct_sources()
    health = source.health
    assert (health.state, health.code, health.transport) == (
        "contended",
        "radio_connection_flapping",
        "tcp",
    )
    assert (health.received, health.decoded, health.opaque, health.reconnects) == (0, 0, 0, 3)
    assert health.last_received_at is None and health.demotion_counts == {}


@dataclass
class CoverageHistory:
    """Queue and project reports at chosen seconds after a fixed base time."""

    database: Database
    monkeypatch: pytest.MonkeyPatch
    base: datetime

    def at(self, seconds: int) -> None:
        moment = self.base + timedelta(seconds=seconds)
        for module in (ingestion, source_projection, source_runtime, sources):
            self.monkeypatch.setattr(module, "utc_now", lambda: moment)

    def project_at(self, seconds: int, *, lose_observations: bool = False) -> None:
        """Project all queued work, optionally with no identity budget for observations."""
        self.at(seconds)
        with self.monkeypatch.context() as patch:
            if lose_observations:
                patch.setattr(ingestion, "MAX_IDENTITY_RECORDS", 0)
            project(self.database)

    def queue_report(self, seconds: int, source: RuntimeSource, health: SourceHealth) -> None:
        self.at(seconds)
        assert SourceRuntimeRepository(self.database).health(source, health)

    def report(self, seconds: int, source: RuntimeSource, health: SourceHealth) -> None:
        self.queue_report(seconds, source, health)
        self.project_at(seconds)

    def save_enabled(self, seconds: int, revision: int, enabled: bool) -> None:
        """Queue a configuration change that only enables or disables the source."""
        self.at(seconds)
        service = SourceService(PostgresSourceRepository(self.database), None)
        (source,) = service.direct_sources()
        service.save_direct_source(
            replace(source.settings, enabled=enabled),
            "fixture",
            f"enabled-{enabled}-{revision}",
            source_id=SOURCE,
            revision=revision,
        )

    def queue_observation(
        self, seconds: int, source: RuntimeSource, received: int | None = None
    ) -> None:
        self.at(seconds)
        observation = MeshObservation(
            received_at=self.base + timedelta(seconds=seconds if received is None else received),
            native_sender=0x12345678,
            native_destination=0xFFFFFFFF,
            packet_id=42,
            gateway_id=0x87654321,
            channel="Fictional",
            packet_type="text_message",
            port=1,
            decode_state="decoded_by_radio",
            authenticity="radio_reported",
            ingest_class="live",
            via_mqtt=False,
            hop_start=3,
            hop_limit=3,
            rssi_dbm=-90.0,
            snr_db=7.5,
            fingerprint="a" * 64,
            fingerprint_kind="decoded_payload",
            connection="tcp",
        )
        PostgresIngestionRepository(self.database).append(
            IngestionDelivery(
                source.id,
                source.generation,
                source.generation,
                source.settings.network_id,
                "fictional-lost-receipt",
                observation,
                restore_epoch=source.epoch,
            )
        )

    def lose_observation(
        self, seconds: int, source: RuntimeSource, received: int | None = None
    ) -> None:
        """Exceed the identity budget, so that the projector itself records the loss."""
        self.queue_observation(seconds, source, received)
        self.project_at(seconds, lose_observations=True)
        assert self.recorded_loss() == 1

    def recorded_loss(self) -> int:
        (source,) = PostgresSourceRepository(self.database).direct_sources()
        return source.health.recorded_loss

    def timeline(self) -> list[tuple[str, float, float]]:
        with self.database.session() as session:
            return [
                (
                    row.state,
                    (row.since - self.base).total_seconds(),
                    (row.until - self.base).total_seconds(),
                )
                for row in session.scalars(
                    select(SourceCoverageRow)
                    .where(
                        SourceCoverageRow.source_id == SOURCE,
                        SourceCoverageRow.kind == "timeline",
                        SourceCoverageRow.since >= self.base,
                    )
                    .order_by(SourceCoverageRow.since, SourceCoverageRow.until)
                )
            ]


@pytest.mark.parametrize(
    "state", ["contended", "upstream_unavailable", "failed", "stopped", "connecting"]
)
def test_recent_projection_loss_limits_active_coverage_but_never_hides_an_outage(
    database: Database, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    repository = seed(database, 9)
    history = CoverageHistory(database, monkeypatch, utc_now() + timedelta(seconds=1))
    first = repository.start_generation(SOURCE, 2)
    connected = SourceHealth(state="connected", transport="tcp")
    outage = SourceHealth(state=state, transport="tcp")

    history.report(0, first, connected)
    history.lose_observation(1, first)  # Limits active coverage until second 61.
    history.report(3, first, connected)
    history.report(5, first, outage)
    history.report(20, first, outage)
    second = repository.start_generation(SOURCE, 2)
    history.report(30, second, connected)
    history.report(61, second, connected)
    history.report(70, second, replace(connected, state="limited"))

    assert history.timeline() == [
        ("connected", 0, 1),
        ("limited", 1, 3),
        ("limited", 3, 5),
        ("gap", 5, 30),
        ("limited", 30, 61),  # The outage did not discard the loss window.
        ("connected", 61, 70),
        ("limited", 70, 70),  # An explicit limited report needs no loss window.
    ]
    assert history.recorded_loss() == 1


@pytest.mark.parametrize(
    "state", ["contended", "upstream_unavailable", "failed", "stopped", "connecting"]
)
def test_backlog_dropped_during_an_outage_keeps_the_gap_and_limits_later_coverage(
    database: Database, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    repository = seed(database, 9)
    history = CoverageHistory(database, monkeypatch, utc_now() + timedelta(seconds=1))
    first = repository.start_generation(SOURCE, 2)
    connected = SourceHealth(state="connected", transport="tcp")
    outage = SourceHealth(state=state, transport="tcp")

    history.report(0, first, connected)
    history.report(5, first, outage)
    assert history.recorded_loss() == 0
    before = history.timeline()
    assert before == [("connected", 0, 5), ("gap", 5, 5)]

    # Received before the outage, but projected and dropped only after it.
    history.lose_observation(10, first, received=4)
    assert history.timeline() == before
    history.report(20, first, outage)
    assert history.timeline() == [("connected", 0, 5), ("gap", 5, 20)]

    second = repository.start_generation(SOURCE, 2)
    history.report(30, second, connected)
    history.report(70, second, connected)
    assert history.timeline() == [
        ("connected", 0, 5),
        ("gap", 5, 30),
        ("limited", 30, 70),  # The drop at second 10 still limits recovered coverage.
        ("connected", 70, 70),
    ]
    assert history.recorded_loss() == 1


def test_contention_backoff_after_projection_loss_is_a_gap_until_a_new_generation_connects(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = seed(database, 9)
    history = CoverageHistory(database, monkeypatch, utc_now() + timedelta(seconds=1))
    retired = repository.start_generation(SOURCE, 2)
    connected = SourceHealth(state="connected", transport="tcp")
    history.report(0, retired, connected)
    history.lose_observation(1, retired)
    history.report(
        5,
        retired,
        SourceHealth(state="contended", code="radio_connection_flapping", transport="tcp"),
    )

    # The supervisor reports contention once, then stays silent for its 60-second backoff.
    assert history.timeline()[-1] == ("gap", 5, 5)
    history.at(65)
    replacement = repository.start_generation(SOURCE, 2)
    assert not repository.health(retired, connected)
    history.report(65, replacement, connected)

    assert history.timeline() == [
        ("connected", 0, 1),
        ("limited", 1, 5),
        ("gap", 5, 65),
        ("connected", 65, 65),
    ]
    assert history.recorded_loss() == 1


def test_delayed_projection_of_a_loss_cannot_hide_the_contention_queued_after_it(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = seed(database, 9)
    history = CoverageHistory(database, monkeypatch, utc_now() + timedelta(seconds=1))
    retired = repository.start_generation(SOURCE, 2)
    connected = SourceHealth(state="connected", transport="tcp")
    history.report(0, retired, connected)

    history.queue_observation(4, retired)
    history.queue_report(
        5,
        retired,
        SourceHealth(state="contended", code="radio_connection_flapping", transport="tcp"),
    )
    assert history.timeline() == [("connected", 0, 0)]
    history.project_at(10, lose_observations=True)
    assert history.recorded_loss() == 1
    assert history.timeline() == [("connected", 0, 4), ("limited", 4, 5), ("gap", 5, 5)]

    # No other report arrives during the 60-second backoff.
    history.at(65)
    replacement = repository.start_generation(SOURCE, 2)
    assert not repository.health(retired, connected)
    history.report(65, replacement, connected)
    history.report(70, replacement, connected)
    assert history.timeline() == [
        ("connected", 0, 4),
        ("limited", 4, 5),
        ("gap", 5, 65),
        ("limited", 65, 70),  # The loss window still starts at projection, second 10.
        ("connected", 70, 70),
    ]
    assert history.recorded_loss() == 1


def test_delayed_projection_of_a_loss_cannot_hide_the_disable_queued_after_it(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = seed(database, 9)
    history = CoverageHistory(database, monkeypatch, utc_now() + timedelta(seconds=1))
    first = repository.start_generation(SOURCE, 2)
    connected = SourceHealth(state="connected", transport="tcp")
    history.report(0, first, connected)

    history.queue_observation(4, first)
    history.save_enabled(5, revision=2, enabled=False)
    assert not repository.health(first, connected)
    history.project_at(10, lose_observations=True)
    assert history.recorded_loss() == 1
    assert history.timeline() == [("connected", 0, 4), ("limited", 4, 5), ("gap", 5, 5)]

    history.save_enabled(60, revision=3, enabled=True)
    history.project_at(60)
    second = repository.start_generation(SOURCE, 4)
    history.report(65, second, connected)
    assert history.timeline() == [
        ("connected", 0, 4),
        ("limited", 4, 5),
        ("gap", 5, 65),
        ("limited", 65, 65),
    ]
    assert history.recorded_loss() == 1


def test_projector_lag_beyond_the_heartbeat_limit_does_not_fabricate_coverage(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = seed(database, 9)
    history = CoverageHistory(database, monkeypatch, utc_now() + timedelta(seconds=1))
    source = repository.start_generation(SOURCE, 2)
    connected = SourceHealth(state="connected", transport="tcp")
    history.report(0, source, connected)

    # The collector reports on time, but the projector stalls for over 90 seconds.
    history.queue_observation(4, source)
    history.queue_report(60, source, connected)
    history.queue_report(120, source, connected)
    history.queue_report(125, source, replace(connected, state="contended"))
    history.project_at(200, lose_observations=True)

    # Neither a missing heartbeat nor coverage up to second 200 was ever observed.
    assert history.timeline() == [
        ("connected", 0, 4),
        ("limited", 4, 60),
        ("limited", 60, 125),
        ("gap", 125, 125),
    ]
    assert history.recorded_loss() == 1


def test_a_new_session_does_not_make_a_busy_channel_quiet(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rules read this value. A connection that restarts must not let them send."""
    repository = seed(database, 9)
    history = CoverageHistory(database, monkeypatch, utc_now() + timedelta(seconds=1))

    def utilization() -> float | None:
        with database.session() as session:
            row = session.get(SourceHealthRow, SOURCE)
            return recent_utilization(row, source_runtime.utc_now())

    first = repository.start_generation(SOURCE, 2)
    assert isinstance(first.settings, DirectSettings)
    busy = SourceHealth(
        state="connected",
        transport="tcp",
        radio_node_id=first.settings.expected_node_id,
        radio_channel_utilization=0.3,
        radio_channel_utilization_at=history.base,
    )
    history.report(0, first, busy)
    second = repository.start_generation(SOURCE, 2)
    history.report(5, second, SourceHealth(state="connecting", transport="tcp"))
    assert utilization() == 0.3
    history.save_enabled(10, 2, enabled=False)
    history.save_enabled(20, 3, enabled=True)
    history.project_at(20)
    assert utilization() == 0.3
    # The value still ends with its lifetime.
    history.at(3700)
    assert utilization() is None
