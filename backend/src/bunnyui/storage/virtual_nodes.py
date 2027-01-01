"""Store endpoints for Meshtastic apps, and answer the process that serves them."""

from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any
from uuid import uuid7

from bunnyui.domain.command_routing import (
    BROADCAST_ID,
    CommandError,
    CommandRadio,
    CommandTarget,
    Operation,
)
from bunnyui.domain.observations import Protocol, utc_now
from bunnyui.domain.sources import mesh_node_id
from bunnyui.domain.virtual_nodes import (
    ADMINISTRATION_PERIOD,
    MAX_ENDPOINTS,
    ClientSession,
    RefusedRequest,
    VirtualNode,
    VirtualNodeError,
    VirtualNodeSettings,
    VirtualNodeStatus,
)
from bunnyui.ports.virtual_nodes import (
    LiveRadio,
    ReplayPacket,
    SessionName,
    SessionPlan,
    SessionSource,
)
from bunnyui.storage.audited_changes import change_once, record_audit
from bunnyui.storage.command_routes import mqtt_only_nodes
from bunnyui.storage.database import Database
from bunnyui.storage.message_replay import deleted_packets
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.publication_tables import PublicationRow
from bunnyui.storage.publications import read_publications
from bunnyui.storage.source_tables import NodeIdentityRow, SourceConfigurationRow
from bunnyui.storage.virtual_node_tables import CATALOG_LOCK, VirtualNodeRow, VirtualNodeStatusRow
from sqlalchemy import func, select
from sqlalchemy.orm import Session


def _utc(value: datetime | None) -> datetime | None:
    return value.astimezone(UTC) if value is not None else None


def _status(row: VirtualNodeStatusRow | None) -> VirtualNodeStatus:
    if row is None:
        return VirtualNodeStatus()
    data = row.payload
    return VirtualNodeStatus(
        state=data["state"],
        code=data["code"],
        addresses=tuple(data["addresses"]),
        radio_ready=data["radio_ready"],
        snapshot_at=datetime.fromisoformat(data["snapshot_at"]) if data["snapshot_at"] else None,
        sessions=tuple(
            ClientSession(
                item["id"],
                item["address"],
                datetime.fromisoformat(item["connected_at"]),
                item["ready"],
            )
            for item in data["sessions"]
        ),
        refusals=tuple(
            RefusedRequest(item["kind"], item["count"], datetime.fromisoformat(item["last_at"]))
            for item in data["refusals"]
        ),
        observed_at=_utc(row.observed_at),
    )


def _payload(status: VirtualNodeStatus) -> dict[str, Any]:
    return {
        "state": status.state,
        "code": status.code,
        "addresses": list(status.addresses),
        "radio_ready": status.radio_ready,
        "snapshot_at": status.snapshot_at.isoformat() if status.snapshot_at else None,
        "sessions": [
            {**asdict(item), "connected_at": item.connected_at.isoformat()}
            for item in status.sessions
        ],
        "refusals": [
            {**asdict(item), "last_at": item.last_at.isoformat()} for item in status.refusals
        ],
    }


def _view(row: VirtualNodeRow, status: VirtualNodeStatusRow | None) -> VirtualNode:
    return VirtualNode(
        row.id,
        row.revision,
        VirtualNodeSettings(
            name=row.name,
            source_id=row.source_id,
            port=row.port,
            target_node_id=row.target_node_id,
            enabled=row.enabled,
            lan=row.lan,
            tailnet=row.tailnet,
            max_sessions=row.max_sessions,
            can_send=row.can_send,
        ),
        _utc(row.administration_until),
        _status(status),
    )


def _read(session: Session) -> tuple[VirtualNode, ...]:
    rows = session.execute(
        select(VirtualNodeRow, VirtualNodeStatusRow)
        .outerjoin(VirtualNodeStatusRow, VirtualNodeStatusRow.id == VirtualNodeRow.id)
        .order_by(VirtualNodeRow.name, VirtualNodeRow.id)
    )
    return tuple(_view(row, status) for row, status in rows)


def _state(session: Session) -> RuntimeState:
    state = session.get(RuntimeState, 1)
    if state is None:
        raise VirtualNodeError("runtime_state_unavailable", 503)
    return state


def _apply(session: Session, row: VirtualNodeRow, settings: VirtualNodeSettings) -> None:
    source = session.get(SourceConfigurationRow, settings.source_id, with_for_update={"read": True})
    if source is None:
        raise VirtualNodeError("source_not_found", 404)
    if source.kind != "direct":
        # Only a direct radio has a configuration to replay and a queue to send through.
        raise VirtualNodeError("virtual_node_needs_direct_radio", 409)
    own = str(source.settings["expected_node_id"]).lower()
    if settings.target_node_id == own:
        raise VirtualNodeError("target_is_radio")
    if settings.enabled and _state(session).fixture_mode:
        raise VirtualNodeError("fixture_source_active", 409)
    taken = session.scalar(
        select(VirtualNodeRow.id).where(
            VirtualNodeRow.port == settings.port, VirtualNodeRow.id != row.id
        )
    )
    if taken is not None:
        raise VirtualNodeError("virtual_node_port_used", 409)
    for name, value in asdict(settings).items():
        setattr(row, name, value)
    # Permission to change the radio was given for the endpoint as it was.
    row.administration_until = None


class PostgresVirtualNodeRepository:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock

    def nodes(self) -> tuple[VirtualNode, ...]:
        with self._database.session("REPEATABLE READ") as session:
            return _read(session)

    def node(self, node_id: str) -> VirtualNode:
        with self._database.session("REPEATABLE READ") as session:
            row = session.get(VirtualNodeRow, node_id)
            if row is None:
                raise VirtualNodeError("virtual_node_not_found", 404)
            return _view(row, session.get(VirtualNodeStatusRow, node_id))

    def _change(
        self,
        action: str,
        actor: str,
        request_key: str,
        request: object,
        apply: Callable[[Session, datetime], tuple[str, str]],
    ) -> str:
        return change_once(
            self._database, self._clock, CATALOG_LOCK, action, actor, request_key, request, apply
        )

    @staticmethod
    def _locked(session: Session, node_id: str, revision: int) -> VirtualNodeRow:
        row = session.get(VirtualNodeRow, node_id, with_for_update=True)
        if row is None:
            raise VirtualNodeError("virtual_node_not_found", 404)
        if row.revision != revision:
            raise VirtualNodeError("revision_conflict", 409)
        return row

    def create(self, settings: VirtualNodeSettings, actor: str, request_key: str) -> VirtualNode:
        def change(session: Session, now: datetime) -> tuple[str, str]:
            count = session.scalar(select(func.count()).select_from(VirtualNodeRow)) or 0
            if count >= MAX_ENDPOINTS:
                raise VirtualNodeError("virtual_node_limit", 409)
            row = VirtualNodeRow(id=str(uuid7()), revision=1, created_at=now, updated_at=now)
            with session.no_autoflush:
                _apply(session, row, settings)
            session.add(row)
            return row.id, _result(settings)

        request = asdict(settings)
        return self.node(self._change("virtual_node.create", actor, request_key, request, change))

    def save(
        self,
        node_id: str,
        revision: int,
        settings: VirtualNodeSettings,
        actor: str,
        request_key: str,
    ) -> VirtualNode:
        def change(session: Session, now: datetime) -> tuple[str, str]:
            row = self._locked(session, node_id, revision)
            with session.no_autoflush:
                _apply(session, row, settings)
            row.revision += 1
            row.updated_at = now
            return row.id, _result(settings)

        request = [node_id, revision, asdict(settings)]
        self._change("virtual_node.save", actor, request_key, request, change)
        return self.node(node_id)

    def delete(self, node_id: str, revision: int, actor: str, request_key: str) -> None:
        def change(session: Session, _now: datetime) -> tuple[str, str]:
            row = self._locked(session, node_id, revision)
            if row.enabled:
                raise VirtualNodeError("virtual_node_enabled", 409)
            if session.scalar(
                select(PublicationRow.id).where(PublicationRow.virtual_node_id == node_id).limit(1)
            ):
                # Its device in Tailscale would stay, and nothing would remember it.
                raise VirtualNodeError("virtual_node_published", 409)
            session.delete(row)
            return node_id, "deleted"

        self._change("virtual_node.delete", actor, request_key, [node_id, revision], change)

    def set_administration(
        self, node_id: str, revision: int, allowed: bool, actor: str, request_key: str
    ) -> VirtualNode:
        def change(session: Session, now: datetime) -> tuple[str, str]:
            row = self._locked(session, node_id, revision)
            if allowed and not row.enabled:
                raise VirtualNodeError("virtual_node_disabled", 409)
            if allowed and row.target_node_id is not None:
                # Administration of a remote node has no authorized path yet.
                raise VirtualNodeError("remote_administration_unproven", 409)
            if allowed and not row.can_send:
                raise VirtualNodeError("app_sending_off", 409)
            row.administration_until = now + ADMINISTRATION_PERIOD if allowed else None
            row.revision += 1
            row.updated_at = now
            return row.id, "allowed" if allowed else "stopped"

        request = [node_id, revision, allowed]
        self._change("virtual_node.administration", actor, request_key, request, change)
        return self.node(node_id)

    # The session service

    def plan(self, cached: tuple[ReplayPacket, ...] = ()) -> SessionPlan:
        with self._database.session("REPEATABLE READ") as session:
            state = _state(session)
            if state.fixture_mode:
                return SessionPlan(str(state.epoch), (), sources=())
            nodes = tuple(item for item in _read(session) if item.settings.enabled)
            served_sources = {item.settings.source_id for item in nodes}
            sources = tuple(
                SessionSource(row.id, row.network_id, row.settings.get("expected_node_id"))
                for row in session.scalars(
                    select(SourceConfigurationRow).where(
                        SourceConfigurationRow.id.in_(served_sources)
                    )
                )
            )
            served = {item.id for item in nodes}
            names = tuple(
                SessionName(name.id, name.virtual_node_id, name.retiring_since is None)
                for name in read_publications(session)
                if name.wanted and not name.binding_changed and name.virtual_node_id in served
            )
            deleted, withheld = deleted_packets(session, cached)
            return SessionPlan(str(state.epoch), nodes, names, deleted, withheld, sources)

    def report(self, statuses: dict[str, VirtualNodeStatus], at: datetime) -> None:
        """Replace each status, so that an address disappears with its session.

        An endpoint without a new status has no sessions. Only its counts remain.
        """
        with self._database.session() as session:
            ended = select(VirtualNodeStatusRow).where(
                VirtualNodeStatusRow.id.not_in(tuple(statuses)),
                VirtualNodeStatusRow.payload["state"].astext != "off",
            )
            for row in session.scalars(ended.with_for_update()):
                row.payload = _payload(VirtualNodeStatus(refusals=_status(row).refusals))
            for node_id, status in sorted(statuses.items()):
                if session.get(VirtualNodeRow, node_id, with_for_update={"read": True}) is None:
                    continue
                session.merge(
                    VirtualNodeStatusRow(id=node_id, payload=_payload(status), observed_at=at)
                )

    def route(
        self, node_id: str, radio: LiveRadio, operation: Operation, target: int
    ) -> tuple[CommandRadio, CommandTarget]:
        """Name the sender and target of an app request, from the live radio session.

        Submission and dispatch repeat every check of the queue. The stored health of a
        source is not used, because it is older than the session that carries the request.
        """
        with self._database.session("REPEATABLE READ") as session:
            endpoint = session.get(VirtualNodeRow, node_id)
            if endpoint is None or not endpoint.enabled or endpoint.source_id != radio.source_id:
                raise CommandError("virtual_node_disabled", 409)
            if not endpoint.can_send:
                raise CommandError("app_sending_off", 403)
            if endpoint.target_node_id not in {None, f"!{target:08x}"}:
                raise CommandError("other_target", 403)
            source = session.get(SourceConfigurationRow, radio.source_id)
            if source is None or source.kind != "direct":
                raise CommandError("source_not_command_radio", 409)
            network = source.network_id
            broadcast = operation is Operation.CHANNEL_TEXT
            mqtt = False
            if not broadcast:
                node = session.get(NodeIdentityRow, mesh_node_id(network, target))
                if node is None:
                    raise CommandError("command_target_not_found", 404)
                if operation is Operation.DIRECT_TEXT and node.identity_state == "conflicted":
                    # Two keys claim this node, so nobody can say who would read the message.
                    raise CommandError("identity_conflict", 409)
                mqtt = node.id in mqtt_only_nodes(session, (node.id,))
            return (
                CommandRadio(
                    source.id,
                    network,
                    Protocol.MESHTASTIC,
                    str(source.settings["expected_node_id"]),
                    radio.generation,
                    radio.hop_limit,
                    selected_for_mqtt=mqtt and source.settings.get("mqtt_command_radio") is True,
                ),
                CommandTarget(
                    network,
                    Protocol.MESHTASTIC,
                    BROADCAST_ID if broadcast else f"!{target:08x}",
                    mqtt,
                    broadcast=broadcast,
                ),
            )

    def authorize_write(
        self, node_id: str, kind: str, epoch: str, source_id: str, generation: int, revision: int
    ) -> None:
        """Record one settings write before it happens, or refuse it. The kind names no value."""
        with self._database.session() as session:
            source = session.get(SourceConfigurationRow, source_id, with_for_update={"read": True})
            row = session.get(VirtualNodeRow, node_id, with_for_update={"read": True})
            # A change of the pause waits for this lock, so no write follows it.
            state = session.get(RuntimeState, 1, with_for_update={"read": True})
            now = self._clock()
            if (
                row is None
                or state is None
                or row.source_id != source_id
                or row.target_node_id is not None
                or not row.can_send
                or source is None
                or source.kind != "direct"
                or source.settings.get("enabled") is not True
                or source.generation != generation
                or source.revision != revision
                or str(state.epoch) != epoch
                or state.fixture_mode
                or not _view(row, None).administration(now)
            ):
                raise VirtualNodeError("administration_not_allowed", 403)
            if state.transmissions_paused:
                raise VirtualNodeError("transmissions_paused", 409)
            record_audit(
                session, now, f"virtual-node:{node_id}", "virtual_node.write", node_id, kind
            )


def _result(settings: VirtualNodeSettings) -> str:
    return "enabled" if settings.enabled else "disabled"
