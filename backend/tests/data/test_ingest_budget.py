"""Rate and lag limits of real admission and projection for one bounded burst.

These are engineering limits for a local fixture, not a production capacity. Every
observation passes the source fences of `append` and the projector's own transaction. Only
elapsed time is measured. The fictional receive times never enter a lag.
"""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from time import monotonic

import pytest
from bunnyui.domain.ingestion import MeshObservation, NodeClaim, PositionSample, TelemetryValue
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import LinkFact, PacketFact, ReceptionFact, TelemetryFact
from bunnyui.storage.ingest_tables import (
    IngestionReceiptRow,
    ObservationHistoryRow,
    PositionCandidateRow,
)
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from sqlalchemy import func, select

from backend.tests.data.test_history_growth import HOME, count
from backend.tests.mqtt.test_ingestion import NOW, delivery, observation, seed

pytestmark = pytest.mark.integration

NODES, REPORTS = 100, 3
OBSERVATIONS = NODES * REPORTS
# The batch that the worker uses.
BATCH = 100
MINIMUM_ADMISSION_RATE = 20.0
MAXIMUM_TOTAL_SECONDS = 30.0
MAXIMUM_LAG_SECONDS = 30.0


def report(index: int) -> MeshObservation:
    """Build one distinct packet. Each node sends a name, a position, and a metric."""
    node, kind = index % NODES + 1, index // NODES
    base = replace(
        observation(NOW - timedelta(seconds=OBSERVATIONS - index)),
        native_sender=node,
        packet_id=index + 1,
        fingerprint=f"{index:064x}",
    )
    if kind == 0:
        claim = NodeClaim(node, f"Fictional node {node}")
        return replace(base, packet_type="nodeinfo", port=4, node_claim=claim)
    if kind == 1:
        fix = PositionSample(HOME.latitude + node / 1000, HOME.longitude, 32)
        return replace(base, packet_type="position", port=3, position=fix)
    metric = TelemetryValue("voltage", 3 + node / 1000, "V")
    return replace(base, packet_type="telemetry", port=67, telemetry=(metric,))


def projected_receipts(database: Database) -> set[str]:
    with database.session() as session:
        return set(
            session.scalars(
                select(IngestionReceiptRow.id).where(IngestionReceiptRow.projected_at.is_not(None))
            )
        )


def test_burst_is_admitted_and_projected_within_rate_and_lag_limits(
    database: Database, record_property: Callable[[str, object], None]
) -> None:
    repository = seed(database)
    items = [delivery(f"burst-{index}", report(index)) for index in range(OBSERVATIONS)]
    queued: dict[str, float] = {}
    committed: dict[str, float] = {}
    batches: list[int] = []

    started = monotonic()
    for item in items:
        # Starting before the call makes each lag include its own admission commit.
        submitted = monotonic()
        receipt = repository.append(item)
        assert not receipt.duplicate
        queued[receipt.work_id] = submitted
    admission_seconds = monotonic() - started
    assert len(queued) == OBSERVATIONS

    projection_started = monotonic()
    with Projector(database) as projector:
        # One more batch than the burst needs shows that nothing is left.
        for _ in range(OBSERVATIONS // BATCH + 1):
            finished = projector.run_once(limit=BATCH)
            at = monotonic()
            if not finished:
                break
            # The batch commits together, and its rows prove which receipts it finished.
            batch = projected_receipts(database) - committed.keys()
            assert len(batch) == finished
            committed.update(dict.fromkeys(batch, at))
            batches.append(finished)
        projection_seconds = monotonic() - projection_started
    total_seconds = monotonic() - started
    lags = [at - queued[id] for id, at in committed.items()]

    # The limits mean nothing unless every observation reached history and its evidence.
    assert committed.keys() == queued.keys()
    assert batches == [BATCH] * (OBSERVATIONS // BATCH)
    snapshot = PostgresObservationRepository(database).read_snapshot()
    assert (snapshot.pending_work, snapshot.quarantined_work) == (0, 0)
    with database.session() as session:
        dropped = select(func.count()).where(IngestionReceiptRow.drop_reason.is_not(None))
        counted = select(func.count()).where(ObservationHistoryRow.counts_as_traffic)
        named = select(func.count()).where(NodeProjection.name.startswith("Fictional node "))
        assert session.scalar(dropped) == 0
        assert session.scalar(counted) == OBSERVATIONS
        assert session.scalar(named) == NODES
    for model in (IngestionReceiptRow, ObservationHistoryRow, PacketFact, ReceptionFact, LinkFact):
        assert count(database, model) == OBSERVATIONS
    assert count(database, PositionCandidateRow) == count(database, TelemetryFact) == NODES
    # The gateway that reported every packet is a node as well.
    assert count(database, NodeProjection) == NODES + 1

    rate, lag = OBSERVATIONS / admission_seconds, max(lags)
    # Recorded before any limit is enforced, so that a failure still shows its values.
    record_property(
        "ingestion_measurement",
        json.dumps(
            {
                "kind": "owned synthetic burst through PostgreSQL admission and projection",
                "observations": OBSERVATIONS,
                "nodes": NODES,
                "sources": 1,
                "batches": batches,
                "admission_seconds": admission_seconds,
                "admission_per_second": rate,
                "admission_per_second_budget": MINIMUM_ADMISSION_RATE,
                "projection_seconds": projection_seconds,
                "projection_per_second": OBSERVATIONS / projection_seconds,
                "total_seconds": total_seconds,
                "total_budget_seconds": MAXIMUM_TOTAL_SECONDS,
                "maximum_queued_to_commit_seconds": lag,
                "lag_budget_seconds": MAXIMUM_LAG_SECONDS,
                "final_pending_work": snapshot.pending_work,
                "limitations": [
                    "One sequential writer admits the whole burst before projection starts, so "
                    "the maximum lag is that of a queued burst, not of steady traffic.",
                    "Projection time includes taking the projector role, creating a missing "
                    "daily partition, and reading back which receipts each batch finished.",
                    "Distinct packets only. Duplicates, late records, and maintenance beside "
                    "projection are not part of this burst. It is not a production capacity.",
                ],
            }
        ),
    )
    assert rate >= MINIMUM_ADMISSION_RATE
    assert total_seconds <= MAXIMUM_TOTAL_SECONDS
    assert lag <= MAXIMUM_LAG_SECONDS
