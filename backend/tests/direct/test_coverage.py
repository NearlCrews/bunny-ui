"""Source timelines stay continuous without extending loss or uncertainty overlays."""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import timedelta
from uuid import uuid4

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import SourceHealth
from bunnyui.domain.workspace import TimeRange, WorkspaceFilters, WorkspaceQuery
from bunnyui.storage import source_runtime
from bunnyui.storage.database import Database
from bunnyui.storage.migrations import migrate
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.source_projection import UNCERTAIN_NOTE
from bunnyui.storage.source_tables import SourceCoverageRow
from sqlalchemy import select, text

from .test_runtime import SOURCE, project, seed

pytestmark = pytest.mark.integration


@contextmanager
def prior_coverage_schema(parent: Database) -> Generator[Database]:
    schema = "ht_coverage_upgrade_" + uuid4().hex
    with parent.session() as session:
        session.execute(text(f'CREATE SCHEMA "{schema}"'))
    isolated = Database(parent.engine.url, schema=schema)
    try:
        migrate(isolated, "20261223_05")
        yield isolated
    finally:
        isolated.dispose()
        with parent.session() as session:
            session.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


@pytest.mark.parametrize("overlay_id", ["000-overlay", "zzz-overlay"])
def test_failed_generations_do_not_repeat_uncertainty_or_leave_backoff_holes(
    database: Database, monkeypatch: pytest.MonkeyPatch, overlay_id: str
) -> None:
    repository = seed(database, 9)
    base = utc_now() + timedelta(seconds=1)
    current = repository.start_generation(SOURCE, 2)

    def submit(seconds: int, health: SourceHealth) -> None:
        monkeypatch.setattr(source_runtime, "utc_now", lambda: base + timedelta(seconds=seconds))
        assert repository.health(current, health)
        project(database)

    submit(0, SourceHealth(state="connected", radio_verified_at=base))
    failed = base + timedelta(seconds=10)
    submit(
        10,
        SourceHealth(
            state="upstream_unavailable", radio_verified_at=base, failure_detected_at=failed
        ),
    )
    with database.session() as session:
        overlay = session.scalar(
            select(SourceCoverageRow).where(SourceCoverageRow.kind == "uncertainty")
        )
        assert overlay is not None
        overlay.id = overlay_id
        overlay.note = "Fictional uncertainty annotation with different presentation text."
    for seconds in (20, 40, 70):
        current = repository.start_generation(SOURCE, 2)
        submit(
            seconds,
            SourceHealth(
                state="upstream_unavailable",
                failure_detected_at=base + timedelta(seconds=seconds),
            ),
        )
    current = repository.start_generation(SOURCE, 2)
    submit(80, SourceHealth(state="connected", radio_verified_at=base + timedelta(seconds=80)))
    with database.session() as session:
        rows = list(session.scalars(select(SourceCoverageRow)))
        uncertain = [row for row in rows if row.kind == "uncertainty"]
        assert len(uncertain) == 1
        assert (uncertain[0].since, uncertain[0].until) == (base, failed)
        gaps = sorted(
            (
                row
                for row in rows
                if row.kind == "timeline" and row.state == "gap" and row.until > failed
            ),
            key=lambda row: row.since,
        )
        end = failed
        for row in gaps:
            assert row.since <= end
            end = max(end, row.until)
        assert end == base + timedelta(seconds=80)


@pytest.mark.parametrize("loss_id", ["000-loss", "zzz-loss"])
def test_loss_overlay_cannot_extend_or_displace_the_health_timeline(
    database: Database, monkeypatch: pytest.MonkeyPatch, loss_id: str
) -> None:
    repository = seed(database, 9)
    base = utc_now() + timedelta(seconds=1)
    current = repository.start_generation(SOURCE, 2)

    def submit(seconds: int, health: SourceHealth) -> None:
        monkeypatch.setattr(source_runtime, "utc_now", lambda: base + timedelta(seconds=seconds))
        assert repository.health(current, health)
        project(database)

    submit(0, SourceHealth(state="connected", radio_verified_at=base))
    gap = {
        "gap_id": loss_id,
        "source_id": SOURCE,
        "restore_epoch": repository.epoch(),
        "since": (base + timedelta(seconds=2)).isoformat(),
        "until": (base + timedelta(seconds=2, microseconds=1)).isoformat(),
        "reason": "snapshot_queue_limited",
        "count": 3,
    }
    assert not repository.submit_gap(gap)
    project(database)
    assert repository.submit_gap(gap)
    with database.session() as session:
        loss = session.get(SourceCoverageRow, loss_id)
        assert loss is not None and loss.kind == "loss"
        loss.note = "Fictional loss annotation with different presentation text."
    submit(5, SourceHealth(state="limited"))
    submit(8, SourceHealth(state="connected", radio_verified_at=base + timedelta(seconds=8)))
    submit(10, SourceHealth(state="connected", radio_verified_at=base + timedelta(seconds=10)))

    with database.session() as session:
        loss = session.get(SourceCoverageRow, loss_id)
        assert loss is not None
        assert (loss.since, loss.until, loss.dropped_count) == (
            base + timedelta(seconds=2),
            base + timedelta(seconds=2, microseconds=1),
            3,
        )
        timeline = list(
            session.scalars(
                select(SourceCoverageRow)
                .where(SourceCoverageRow.kind == "timeline", SourceCoverageRow.since >= base)
                .order_by(SourceCoverageRow.since)
            )
        )
        assert [(row.state, row.since, row.until) for row in timeline] == [
            ("connected", base, base + timedelta(seconds=5)),
            ("limited", base + timedelta(seconds=5), base + timedelta(seconds=8)),
            ("connected", base + timedelta(seconds=8), base + timedelta(seconds=10)),
        ]
    result = PostgresObservationRepository(database).read_workspace(
        WorkspaceQuery(
            filters=WorkspaceFilters(source=SOURCE),
            range=TimeRange(base, base + timedelta(seconds=10)),
        )
    )
    assert not any(
        row.note == "No source coverage record for this interval." for row in result.coverage
    )
    assert sum(row.dropped_count for row in result.coverage) == 3


def test_upgrade_classifies_old_coverage_without_changing_history(database: Database) -> None:
    base = utc_now()
    rows = [
        (str(uuid4()), "connected", "Fictional prior timeline", 0, "timeline"),
        (str(uuid4()), "gap", "Observation loss: snapshot_queue_limited", 0, "loss"),
        (str(uuid4()), "gap", "Historical dropped records", 7, "loss"),
        (str(uuid4()), "unknown", UNCERTAIN_NOTE, 0, "uncertainty"),
    ]
    with prior_coverage_schema(database) as candidate:
        with candidate.session() as session:
            for identifier, state, note, dropped, _kind in rows:
                session.execute(
                    text("""INSERT INTO source_coverage
                        (id, source_id, since, until, state, note, dropped_count)
                        VALUES (:id, :source, :since, :until, :state, :note, :dropped)"""),
                    {
                        "id": identifier,
                        "source": SOURCE,
                        "since": base,
                        "until": base + timedelta(seconds=2),
                        "state": state,
                        "note": note,
                        "dropped": dropped,
                    },
                )
        migrate(candidate)
        with candidate.session() as session:
            for identifier, state, note, dropped, kind in rows:
                row = session.get(SourceCoverageRow, identifier)
                assert row is not None
                assert (row.kind, row.state, row.note, row.dropped_count, row.since, row.until) == (
                    kind,
                    state,
                    note,
                    dropped,
                    base,
                    base + timedelta(seconds=2),
                )
            session.execute(
                text("""INSERT INTO source_coverage
                    (id, source_id, since, until, state, note, dropped_count)
                    VALUES (:id, :source, :at, :at, 'connected', 'Default kind', 0)"""),
                {"id": "default-kind", "source": SOURCE, "at": base},
            )
            default = session.get(SourceCoverageRow, "default-kind")
            assert default is not None and default.kind == "timeline"
