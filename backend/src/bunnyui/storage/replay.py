"""Durable fixture replay records, installed only inside a projector transaction."""

import json
from dataclasses import asdict
from datetime import datetime
from typing import Any

from bunnyui.domain.workspace import (
    Coverage,
    LinkRecord,
    PacketRecord,
    PositionRecord,
    ReceptionRecord,
    ReplayBatch,
    WorkspaceQueryTooLarge,
)
from bunnyui.storage.evidence_projection import install_fixture_evidence
from bunnyui.storage.models import Base
from sqlalchemy import DateTime, ForeignKey, String, func, literal, or_, select
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Mapped, Session, mapped_column


class ReplayPacket(Base):
    __tablename__ = "replay_packet"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class ReplayReception(Base):
    __tablename__ = "replay_reception"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    packet: Mapped[str] = mapped_column(ForeignKey("replay_packet.id"), nullable=False, index=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("source_projection.id"), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class ReplayPosition(Base):
    __tablename__ = "replay_position"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    node: Mapped[str] = mapped_column(ForeignKey("node_projection.id"), nullable=False, index=True)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class ReplayLink(Base):
    __tablename__ = "replay_link"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class ReplaySettings(Base):
    __tablename__ = "replay_settings"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


def encode_replay(batch: ReplayBatch) -> dict[str, Any]:
    return json.loads(json.dumps(asdict(batch), default=lambda value: value.isoformat()))


def decode_replay(payload: dict[str, Any]) -> ReplayBatch:
    def dates(row: dict[str, Any], *keys: str) -> dict[str, Any]:
        return {
            key: datetime.fromisoformat(value) if key in keys and value is not None else value
            for key, value in row.items()
        }

    def link(row: dict[str, Any]) -> LinkRecord:
        fields = dates(row, "observed_at")
        fields["delivery_source_ids"] = tuple(row.get("delivery_source_ids", ()))
        fields["delivery_pairs"] = tuple(
            (source, connection) for source, connection in row.get("delivery_pairs", ())
        )
        return LinkRecord(**fields)

    return ReplayBatch(
        packets=tuple(PacketRecord(**row) for row in payload.get("packets", [])),
        receptions=tuple(
            ReceptionRecord(**dates(row, "received_at")) for row in payload.get("receptions", [])
        ),
        positions=tuple(
            PositionRecord(**dates(row, "observed_at", "received_at", "fix_time"))
            for row in payload.get("positions", [])
        ),
        links=tuple(link(row) for row in payload.get("links", [])),
        coverage=tuple(
            Coverage(**dates(row, "since", "until")) for row in payload.get("coverage", [])
        ),
        connections=tuple((row[0], row[1]) for row in payload.get("connections", [])),
    )


def _upsert[Record: (ReplayPacket, ReplayReception, ReplayPosition, ReplayLink, ReplaySettings)](
    session: Session, model: type[Record], rows: list[dict[str, Any]]
) -> None:
    for start in range(0, len(rows), 1000):
        statement = insert(model).values(rows[start : start + 1000])
        session.execute(
            statement.on_conflict_do_update(
                index_elements=[model.id],
                set_={
                    column.name: statement.excluded[column.name]
                    for column in model.__table__.columns
                    if column.name != "id"
                },
            )
        )


def install_replay(session: Session, batch: ReplayBatch) -> None:
    payload = encode_replay(batch)
    _upsert(
        session, ReplayPacket, [{"id": row["id"], "payload": row} for row in payload["packets"]]
    )
    _upsert(
        session,
        ReplayReception,
        [
            {
                "id": row.id,
                "packet": row.packet,
                "source_id": row.source_id,
                "received_at": row.received_at,
                "payload": data,
            }
            for row, data in zip(batch.receptions, payload["receptions"], strict=True)
        ],
    )
    _upsert(
        session,
        ReplayPosition,
        [
            {"id": row.id, "node": row.node, "observed_at": row.observed_at, "payload": data}
            for row, data in zip(batch.positions, payload["positions"], strict=True)
        ],
    )
    _upsert(
        session,
        ReplayLink,
        [
            {"id": row.id, "observed_at": row.observed_at, "payload": data}
            for row, data in zip(batch.links, payload["links"], strict=True)
        ],
    )
    _upsert(
        session,
        ReplaySettings,
        [
            {
                "id": "fixture",
                "payload": {"coverage": payload["coverage"], "connections": payload["connections"]},
            }
        ],
    )
    install_fixture_evidence(session, batch)


MAX_QUERY_RECORDS = 250_000


def load_replay(
    session: Session, since: datetime, until: datetime, *, fixture: bool = True
) -> ReplayBatch:
    """Read bounded indexed time slices. Never return a silently partial aggregate."""
    receptions = list(
        session.scalars(
            select(ReplayReception.payload)
            .where(
                literal(fixture),
                ReplayReception.received_at >= since,
                ReplayReception.received_at < until,
            )
            .limit(MAX_QUERY_RECORDS + 1)
        )
    )
    packets = list(
        session.scalars(
            select(ReplayPacket.payload)
            .where(
                literal(fixture),
                ReplayPacket.id.in_(
                    select(ReplayReception.packet).where(
                        ReplayReception.received_at >= since, ReplayReception.received_at < until
                    )
                ),
            )
            .limit(MAX_QUERY_RECORDS + 1)
        )
    )
    overridden = ReplayPosition.payload["origin"].as_string() == "operator_override"
    # Only a node's last override before the range can still apply inside it, because a
    # removal cancels every earlier override as well. Python breaks ties by code point.
    newest_first = (ReplayPosition.observed_at.desc(), ReplayPosition.id.collate("C").desc())
    ranked = (
        select(
            ReplayPosition.id,
            func.row_number()
            .over(partition_by=ReplayPosition.node, order_by=newest_first)
            .label("place"),
        )
        .where(ReplayPosition.observed_at < since, overridden)
        .subquery()
    )
    prior_overrides = select(ranked.c.id).where(ranked.c.place == 1)
    positions = list(
        session.scalars(
            select(ReplayPosition.payload)
            .where(
                ReplayPosition.observed_at < until,
                literal(fixture) | overridden,
                or_(
                    ~overridden,
                    ReplayPosition.observed_at >= since,
                    ReplayPosition.id.in_(prior_overrides),
                ),
            )
            .limit(MAX_QUERY_RECORDS + 1)
        )
    )
    links = list(
        session.scalars(
            select(ReplayLink.payload)
            .where(
                literal(fixture), ReplayLink.observed_at >= since, ReplayLink.observed_at < until
            )
            .limit(MAX_QUERY_RECORDS + 1)
        )
    )
    if any(len(rows) > MAX_QUERY_RECORDS for rows in (receptions, packets, positions, links)):
        raise WorkspaceQueryTooLarge("workspace query exceeds replay record budget")
    settings = session.get(ReplaySettings, "fixture") if fixture else None
    return decode_replay(
        {
            "packets": packets,
            "receptions": receptions,
            "positions": positions,
            "links": links,
            **(settings.payload if settings else {}),
        }
    )
