"""Target-attributable, allowlisted fields from stored connector and reception evidence."""

from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from bunnyui.domain.fleet import FleetFirmware, FleetSource
from bunnyui.domain.meshcore_sources import meshcore_public_key
from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import SourceError, effective_source_state, mesh_node_id, node_number
from bunnyui.domain.workspace import ProtocolName
from bunnyui.storage.evidence_tables import PacketFact, ReceptionFact
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.meshcore_ingestion import meshcore_node_id
from bunnyui.storage.models import SourceProjection
from bunnyui.storage.source_tables import (
    SourceConfigurationRow,
    SourceGenerationRow,
    SourceHealthRow,
)
from bunnyui.storage.sql_workspace import among
from sqlalchemy import Text, and_, func, select, tuple_
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session


@dataclass(frozen=True)
class Identity:
    id: str
    name: str
    protocol: ProtocolName
    network_id: str
    native_id: str | None


@dataclass(frozen=True)
class Binding:
    target: Identity
    source: FleetSource
    firmware: FleetFirmware | None
    generation: int
    config_revision: int


def bound_identity(
    kind: str, network: str, expected: str | None, reported: str | None
) -> Identity | None:
    try:
        if kind == "direct":
            if reported != expected:
                return None
            native = str(expected)
            id = mesh_node_id(network, node_number(native))
            protocol: ProtocolName = "meshtastic"
        else:
            if reported != "meshcore:" + str(expected):
                return None
            native = meshcore_public_key(str(expected))
            id = meshcore_node_id(network, native)
            protocol = "meshcore"
    except SourceError:
        return None
    return Identity(id, native, protocol, network, native)


def bindings(session: Session) -> list[Binding]:
    """Up to 64 configured sources; an expected identity alone supplies no binding."""
    config, health, gen = SourceConfigurationRow, SourceHealthRow, SourceGenerationRow
    settings, data = config.settings, health.payload
    rows = session.execute(
        select(
            config.id,
            config.kind,
            config.network_id,
            config.generation,
            config.revision,
            settings["name"].astext.label("name"),
            settings["transport"].astext.label("transport"),
            settings["enabled"].as_boolean().label("enabled"),
            settings["expected_node_id"].astext.label("node"),
            settings["expected_public_key"].astext.label("key"),
            data["radio_node_id"].astext.label("reported"),
            data["radio_firmware"].astext.label("firmware"),
            data["radio_firmware_reported_at"].astext.label("firmware_at"),
            data["state"].astext.label("state"),
            data["radio_verified_at"].astext.label("verified"),
            gen.started_at,
            health.occurred_at,
        )
        .join(health, and_(health.id == config.id, health.generation == config.generation))
        .join(
            gen,
            and_(
                gen.source_id == config.id,
                gen.generation == config.generation,
                gen.revision == config.revision,
                gen.network_id == config.network_id,
            ),
        )
        .where(config.kind.in_(("direct", "meshcore")))
        .order_by(config.id)
    )
    result: list[Binding] = []
    now = utc_now()
    for row in rows:
        if not row.verified or not row.reported or not row.transport:
            continue
        at = datetime.fromisoformat(row.verified)
        # Health retains the previous verified time on a disconnect. A new generation
        # must prove the identity itself before those retained fields can describe it.
        if not row.started_at <= at <= row.occurred_at:
            continue
        target = bound_identity(
            row.kind, row.network_id, row.node if row.kind == "direct" else row.key, row.reported
        )
        if target is None:
            continue
        state = effective_source_state(
            enabled=row.enabled,
            generation=row.generation,
            observed_generation=row.generation,
            state=row.state,
            observed_at=row.occurred_at,
            now=now,
        )
        source = FleetSource(row.id, row.name, row.transport, "connection", state, at)
        # A TCP session may terminate at a virtual endpoint reporting its own version.
        reported_at = datetime.fromisoformat(row.firmware_at) if row.firmware_at else None
        firmware = (
            FleetFirmware(row.firmware, row.id, reported_at)
            if row.firmware
            and row.transport in {"serial", "ble"}
            and (reported_at is None or row.started_at <= reported_at <= at)
            else None
        )
        result.append(Binding(target, source, firmware, row.generation, row.revision))
    return result


def observations(
    session: Session, ids: Collection[str], fixture_mode: bool
) -> dict[str, list[FleetSource]]:
    packet, rx = PacketFact, ReceptionFact
    sources: defaultdict[str, list[FleetSource]] = defaultdict(list)
    for row in session.execute(
        select(
            packet.sender,
            rx.source_id,
            SourceProjection.name,
            rx.connection,
            rx.via_mqtt,
            func.max(rx.received_at).label("heard"),
        )
        .select_from(packet)
        .join(rx, rx.packet == packet.id)
        .outerjoin(SourceProjection, SourceProjection.id == rx.source_id)
        .where(
            among(packet.sender, ids),
            rx.counts_as_traffic,
            rx.updates_sender_last_heard,
            *((rx.fixture.is_(False),) if not fixture_mode else ()),
        )
        .group_by(packet.sender, rx.source_id, SourceProjection.name, rx.connection, rx.via_mqtt)
        .order_by(packet.sender, rx.source_id, rx.connection, rx.via_mqtt)
    ):
        sources[row.sender].append(
            FleetSource(
                row.source_id,
                row.name or row.source_id,
                row.connection,
                "observation",
                None,
                row.heard,
                row.via_mqtt,
            )
        )
    return dict(sources)


def firmware_reports(
    session: Session, targets: Sequence[Identity]
) -> dict[str, list[FleetFirmware]]:
    """Read the latest explicit version claim per source and target, never packet bodies."""
    history = ObservationHistoryRow
    reports: defaultdict[str, list[FleetFirmware]] = defaultdict(list)
    for protocol in ("meshtastic", "meshcore"):
        lookup: dict[tuple[str, int | str], str] = {}
        for target in targets:
            if target.protocol == protocol and target.native_id is not None:
                native = (
                    node_number(target.native_id) if protocol == "meshtastic" else target.native_id
                )
                lookup[(target.network_id, native)] = target.id
        if not lookup:
            continue
        meshtastic = protocol == "meshtastic"
        key = history.native_sender if meshtastic else history.native_key
        claim = history.payload["node_claim" if meshtastic else "key_claim"]
        version = claim["firmware"].astext
        keys = (history.network_id, key, history.source_id)
        own_report = (
            claim["native_id"].astext == sql_cast(history.native_sender, Text)
            if meshtastic
            else claim["public_key"].astext == history.native_key
        )
        for row in session.execute(
            select(
                history.network_id,
                key.label("native"),
                history.source_id,
                version.label("version"),
                history.received_at,
            )
            .ext(distinct_on(*keys))
            .where(
                history.protocol == protocol,
                tuple_(history.network_id, key).in_(tuple(lookup)),
                own_report,
                version != "",
                history.possible_replay.is_(False),
                history.payload["ingest_class"].astext.not_in(("device_cache", "retained")),
                *(() if meshtastic else (history.payload["connection"].astext != "tcp",)),
            )
            .order_by(*keys, history.received_at.desc(), history.receipt_id.desc())
        ):
            id = lookup[(row.network_id, cast(int | str, row.native))]
            reports[id].append(FleetFirmware(row.version, row.source_id, row.received_at))
    return dict(reports)
