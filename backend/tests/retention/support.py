"""Fictional evidence and history for summary and retention tests.

Builders write the narrow evidence tables directly. A summary test therefore states its
exact input, and does not depend on how the projector derives that evidence.
"""

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from bunnyui.domain.observation_codec import encode_observation
from bunnyui.domain.rollups import Bucket, Grain, RollupFamily, RollupSelection
from bunnyui.domain.sources import mesh_node_id
from bunnyui.storage import ingestion, sources
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import (
    EvidenceState,
    LinkFact,
    PacketFact,
    ReceptionFact,
    TelemetryFact,
)
from bunnyui.storage.ingest_tables import (
    IngestionReceiptRow,
    LogicalPacketRow,
    ObservationHistoryRow,
)
from bunnyui.storage.models import Base, NodeProjection, SourceProjection
from bunnyui.storage.retention import activate_guarantees, advance_floors
from bunnyui.storage.retention_tables import MaintenanceStateRow
from bunnyui.storage.rollups import (
    ensure_day_buckets,
    finalize_next,
    read_rollups,
    recompute_next,
    seed_buckets,
)
from bunnyui.storage.source_tables import NodeIdentityRow, SourceCoverageRow
from process_accounts import open_days
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from backend.tests.mqtt.test_ingestion import observation

# Every time here is before the partitions that a new schema creates for the current week.
DAY = datetime(2026, 8, 3, tzinfo=UTC)
NEXT_DAY = DAY + timedelta(days=1)
# The first instant at which the whole day is 90 days old.
EXPIRED = NEXT_DAY + timedelta(days=90)
NETWORK, OTHER_NETWORK = "fictional-network", "other-network"
SOURCE, OTHER_SOURCE = "fictional-source", "second-source"
SENDER = 0x12345678
NODE = mesh_node_id(NETWORK, SENDER)
RECEIVER = mesh_node_id(NETWORK, 0x87654321)

# The projector and the source repository own these rules.
apply_metadata = ingestion._apply_metadata  # pyright: ignore[reportPrivateUsage]
release_request = sources._release  # pyright: ignore[reportPrivateUsage]


def at(hour: float) -> datetime:
    return DAY + timedelta(hours=hour)


def hour(start: int) -> Bucket:
    return Bucket(at(start), Grain.HOURLY)


TODAY = Bucket(DAY, Grain.DAILY)


def packet(id: str, **changes: Any) -> PacketFact:
    values: dict[str, Any] = {
        "protocol": "meshtastic",
        "network_id": NETWORK,
        "sender": NODE,
        "destination": None,
        "packet_id": 42,
        "packet_type": "text_message",
        "provenance": "Fictional report",
        "fixture": False,
        "first_report_at": None,
        "last_report_at": None,
    }
    return PacketFact(id=id, **{**values, **changes})


def reception(id: str, packet: str, received_at: datetime, **changes: Any) -> ReceptionFact:
    values: dict[str, Any] = {
        "source_id": SOURCE,
        "receiver": RECEIVER,
        "connection": "mqtt",
        "ingest_class": "live",
        "decode_state": "decoded_by_gateway",
        "authenticity": "broker_reported",
        "via_mqtt": False,
        "rssi_dbm": None,
        "snr_db": None,
        "evidence": "relayed_reception",
        "counts_as_traffic": True,
        "updates_sender_last_heard": True,
        "fixture": False,
    }
    return ReceptionFact(id=id, packet=packet, received_at=received_at, **{**values, **changes})


def link(id: str, observed_at: datetime, **changes: Any) -> LinkFact:
    values: dict[str, Any] = {
        "packet": None,
        "transmitter": NODE,
        "receiver": RECEIVER,
        "reporter": RECEIVER,
        "source_id": SOURCE,
        "evidence": "gateway_reported_reception",
        "snr_db": None,
        "rssi_dbm": None,
        "provenance": "Fictional report",
        "connection": "mqtt",
        "report_interval_seconds": None,
        "delivery_pairs": [{"source": SOURCE, "connection": "mqtt"}],
        "protocol": "meshtastic",
        "network_id": NETWORK,
        "fixture": False,
    }
    return LinkFact(id=id, observed_at=observed_at, **{**values, **changes})


def telemetry(
    id: str, packet: str | None, received_at: datetime, value: float, **changes: Any
) -> TelemetryFact:
    values: dict[str, Any] = {
        "receipt_id": id,
        "network_id": NETWORK,
        "node_id": NODE,
        "metric": "voltage",
        "unit": "V",
        "fixture": False,
        "counts_as_traffic": True,
    }
    return TelemetryFact(
        id=id, packet=packet, received_at=received_at, value=value, **{**values, **changes}
    )


def coverage(
    id: str, since: datetime, until: datetime, state: str, kind: str = "timeline"
) -> SourceCoverageRow:
    return SourceCoverageRow(
        id=id,
        source_id=SOURCE,
        kind=kind,
        since=since,
        until=until,
        state=state,
        note="Fictional coverage",
        dropped_count=0,
    )


def loss(id: str, since: datetime, until: datetime, dropped: int) -> SourceCoverageRow:
    row = coverage(id, since, until, "gap", "loss")
    row.dropped_count = dropped
    return row


def store(database: Database, *rows: object) -> None:
    with database.session() as session:
        session.execute(update(EvidenceState).values(ready=True))
        # Evidence has no foreign keys, but a reader expects each packet with its receptions.
        session.add_all(rows)


def compute(database: Database, now: datetime) -> list[Bucket]:
    """Seed the days, and compute every outdated bucket once."""
    with database.session() as session:
        # Direct evidence has no partition that would make this day known.
        ensure_day_buckets(session, (DAY.date(),))
        seed_buckets(session, now)
    done: list[Bucket] = []
    while True:
        with database.session() as session:
            bucket = recompute_next(session, now)
        if bucket is None:
            return done
        done.append(bucket)


def settle(database: Database, now: datetime) -> list[Bucket]:
    """Advance the floors, and finalize every bucket that they allow."""
    with database.session() as session:
        advance_floors(session, now)
        ensure_day_buckets(session, (DAY.date(),))
        seed_buckets(session, now)
    done: list[Bucket] = []
    while True:
        with database.session() as session:
            bucket = finalize_next(session, now)
        if bucket is None:
            return done
        done.append(bucket)


def totals(
    database: Database,
    family: RollupFamily,
    bucket: Bucket,
    *,
    scope: str | None = None,
    filters: tuple[tuple[str, str], ...] = (),
) -> dict[tuple[str, ...], dict[str, Any]]:
    """Read one bucket's measures by dimension values."""
    selection = RollupSelection(family, bucket.grain, bucket.start, bucket.end, scope, filters)
    with database.session() as session:
        page = read_rollups(session, selection)
    assert page.after is None
    return {tuple(record.dimensions.values()): record.measures for record in page.records}


def set_floors(database: Database, **values: Any) -> None:
    with database.session() as session:
        activate_guarantees(session, late_fence=True, digest_retry=True)
        if values:
            session.execute(update(MaintenanceStateRow).values(**values))


def count(database: Database, model: type[Base]) -> int:
    with database.session() as session:
        return session.scalar(select(func.count()).select_from(model)) or 0


def store_node(session: Session) -> None:
    session.add(
        SourceProjection(
            id=SOURCE,
            name=SOURCE,
            protocol="meshtastic",
            state="unknown",
            capabilities=["observe"],
        )
    )
    session.flush()
    session.add(
        NodeProjection(
            id=NODE,
            name=f"!{SENDER:08x}",
            protocol="meshtastic",
            network_id=NETWORK,
            source_id=SOURCE,
            watched=False,
        )
    )
    session.add(
        NodeIdentityRow(
            id=NODE,
            network_id=NETWORK,
            native_id=SENDER,
            public_key=None,
            identity_state="unverified",
            notes=["identity_claim_unverified"],
            metadata_at=None,
            name_at=None,
            metrics=[],
        )
    )


def store_history(session: Session, id: str, times: Iterable[datetime]) -> None:
    """Store one finished packet as receipts, history, a packet row, and evidence."""
    session.add(LogicalPacketRow(id=id, network_id=NETWORK, payload={"packet": {"id": id}}))
    session.add(packet(id))
    for index, received_at in enumerate(times):
        open_days(session, (received_at.date(),))
        receipt = f"{id}-{index}"
        payload = encode_observation(observation(received_at))
        session.add(
            IngestionReceiptRow(
                id=receipt,
                source_id=SOURCE,
                receipt_id=receipt,
                generation=7,
                origin_generation=7,
                network_id=NETWORK,
                received_at=received_at,
                ingest_class="live",
                payload=payload,
                projected_at=received_at,
                drop_reason=None,
            )
        )
        session.add(
            ObservationHistoryRow(
                received_at=received_at,
                receipt_id=receipt,
                network_id=NETWORK,
                source_id=SOURCE,
                native_sender=SENDER,
                packet_id=42,
                logical_id=id,
                counts_as_traffic=True,
                possible_replay=False,
                notes=[],
                payload=payload,
            )
        )
        session.add(reception(receipt, id, received_at))
        session.add(telemetry(f"{receipt}-voltage", id, received_at, 4.0))
        session.add(link(f"{receipt}-link", received_at, packet=id, snr_db=7.5))
    session.flush()
