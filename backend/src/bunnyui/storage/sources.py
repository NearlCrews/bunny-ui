"""Transactional source administration; visible changes are queued for projection."""

import hashlib
import json
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from bunnyui.domain.auth import AuthError
from bunnyui.domain.direct_sources import DirectSettings, DirectSource
from bunnyui.domain.meshcore_sources import MeshCoreSettings, MeshCoreSource
from bunnyui.domain.observations import Protocol, WorkReceipt, utc_now
from bunnyui.domain.secrets import SealedSecret
from bunnyui.domain.sources import (
    HEALTH_TIMES,
    HEALTH_TUPLES,
    Channel,
    Enrollment,
    MqttSettings,
    MqttSource,
    Network,
    NodeData,
    NodeMetric,
    SourceCheck,
    SourceError,
    SourceHealth,
    SourceMutation,
    effective_source_state,
    mesh_node_id,
)
from bunnyui.storage.alerts import add_default_alerts
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.database import Database
from bunnyui.storage.models import CommittedWork, NodeProjection, RuntimeState
from bunnyui.storage.request_keys import REQUEST_RETENTION as REQUEST_RETENTION
from bunnyui.storage.request_keys import lookup_request, remember_request
from bunnyui.storage.rule_changes import lock_runtime
from bunnyui.storage.source_tables import (
    ChannelRow,
    NetworkRow,
    NodeIdentityRow,
    RequestRow,
    SourceCheckRow,
    SourceConfigurationRow,
    SourceHealthRow,
)
from bunnyui.storage.virtual_node_tables import CATALOG_LOCK, VirtualNodeRow
from bunnyui.storage.work_queue import queue_work as _queue_work
from sqlalchemy import ColumnElement, and_, delete, func, or_, select, text
from sqlalchemy.orm import Session

RADIO_KINDS = frozenset({"direct", "meshcore"})
# Changing a source that enables either setting also needs radio:command.
COMMAND_CONTROLS = ("mqtt_command_radio", "mqtt_proxy_enabled")
type RadioSettings = DirectSettings | MeshCoreSettings


def queue_work(session: Session, kind: str, payload: dict[str, Any], request_key: str) -> str:
    return _queue_work(session, kind, payload, request_key, created_at=utc_now())


def _audit(session: Session, actor: str, action: str, target: str) -> None:
    session.add(
        AuditRow(
            id=str(uuid4()),
            occurred_at=utc_now(),
            actor_id=actor,
            action=action,
            target_id=target,
            result="queued",
        )
    )


def _projection_key(request_key: str) -> str:
    return request_key + ":projection"


def _source_key(request_key: str, source_id: str) -> str:
    return f"{request_key}:source:{source_id}"


def _release(session: Session, request: RequestRow) -> bool:
    """Free an expired request and every work slot it holds, unless its work is pending."""
    # A connection check is its own durable work. Other results never use a check ID.
    check = session.get(SourceCheckRow, request.result.get("id", ""))
    if check is not None and check.result["state"] == "queued":
        return False
    # Exact keys use the unique index. A prefix scan would read all retained observations.
    keys = [
        _projection_key(request.id),
        *(
            _source_key(request.id, source_id)
            for source_id in session.scalars(select(SourceConfigurationRow.id))
        ),
    ]
    derived = session.scalars(
        select(CommittedWork).where(CommittedWork.idempotency_key.in_(keys)).with_for_update()
    ).all()
    if any(work.processed_at is None for work in derived):
        return False
    for work in derived:
        # Keep the original work facts. Only the deduplication slot is released.
        work.idempotency_key = f"expired:{work.id}"
    session.delete(request)
    session.flush()
    return True


def release_request(session: Session, request: RequestRow) -> bool:
    """Release a completed expired request under the caller's request-key lock."""
    return _release(session, request)


def _request(session: Session, key: str, fingerprint: str) -> dict[str, Any] | None:
    return lookup_request(session, key, fingerprint, expire=_release, clock=utc_now)


def _request_target(source_id: str, revision: int | None, request_key: str) -> str:
    """Identify what a source request addresses, independently of a create's candidate ID.

    A create proposes a new row ID on every attempt, so its request key stands in
    for the row when a retry is compared with the first attempt.
    """
    if revision is not None:
        return source_id
    return "source-" + uuid5(NAMESPACE_URL, request_key).hex


def _fingerprint(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def configuration_lock(session: Session) -> None:
    # Serialize the bounded catalog's capacity checks and cross-source revisions.
    session.execute(text("SELECT pg_advisory_xact_lock(478033288745)"))


def require_network_capacity(session: Session) -> None:
    """Call under the configuration lock before inserting a network."""
    if (session.scalar(select(func.count()).select_from(NetworkRow)) or 0) >= 128:
        raise SourceError("network_limit", 409)


def require_network(session: Session, network_id: str, protocol: Protocol) -> NetworkRow:
    """Refuse to mix protocols, because their node identities are not interchangeable."""
    network = session.get(NetworkRow, network_id)
    if network is None:
        raise SourceError("network_not_found", 404)
    if network.protocol != protocol.value:
        raise SourceError("network_protocol_mismatch")
    return network


def _enables_command_control(settings: dict[str, Any]) -> bool:
    """Report whether settings let a radio send commands or proxy its MQTT traffic.

    MeshCore settings and direct settings from earlier releases have neither field.
    """
    return any(settings.get(name) for name in COMMAND_CONTROLS)


def _same_radio(settings: RadioSettings) -> ColumnElement[bool]:
    """Match radio sources of either protocol that would open the same physical radio.

    A mistyped identity cannot hide a shared Bluetooth address, serial path, or TCP
    host and port. A TCP host alone is not an endpoint, because its ports can reach
    different radios.
    """
    stored = SourceConfigurationRow.settings
    same_node = (
        func.lower(stored["expected_public_key"].astext) == settings.expected_public_key
        if isinstance(settings, MeshCoreSettings)
        else func.lower(stored["expected_node_id"].astext) == settings.expected_node_id
    )
    endpoint = stored["endpoint"].astext
    if settings.transport == "tcp":
        same_endpoint = and_(
            func.lower(endpoint) == settings.endpoint.lower(),
            stored["port"].as_integer() == settings.port,
        )
    elif settings.transport == "ble":
        same_endpoint = func.upper(endpoint) == settings.endpoint.upper()
    else:
        same_endpoint = endpoint == settings.endpoint
    return or_(same_node, and_(stored["transport"].astext == settings.transport, same_endpoint))


def _remember(session: Session, key: str, fingerprint: str, result: dict[str, Any]) -> None:
    remember_request(session, key, fingerprint, result, utc_now())


def health_view(row: SourceHealthRow | None) -> SourceHealth:
    if row is None:
        return SourceHealth()
    payload = dict(row.payload)
    projection_dropped = payload.pop("_projection_dropped", 0)
    recorded_loss = payload.pop("_recorded_loss", 0)
    payload.pop("_projection_limited_until", None)
    payload.pop("_loss_only", None)
    payload["recorded_loss"] = projection_dropped + recorded_loss
    for name in HEALTH_TIMES:
        if payload.get(name):
            payload[name] = datetime.fromisoformat(payload[name])
    for name in HEALTH_TUPLES:
        if isinstance(payload.get(name), list):
            payload[name] = tuple(payload[name])
    return SourceHealth(**payload)


def source_view(row: SourceConfigurationRow, health: SourceHealthRow | None) -> MqttSource:
    settings = dict(row.settings)
    settings["topics"] = tuple(settings["topics"])
    observed = health_view(health)
    state = effective_source_state(
        enabled=settings["enabled"],
        generation=row.generation,
        observed_generation=health.generation if health else None,
        state=observed.state,
        observed_at=health.occurred_at if health else None,
        now=utc_now(),
    )
    observed = replace(
        observed,
        state=state,
        code="collector_heartbeat_missing" if state == "unknown" else observed.code,
    )
    return MqttSource(
        row.id,
        row.revision,
        row.client_id,
        MqttSettings(**settings),
        row.secret_key_id is not None,
        observed,
    )


def _radio_health(row: SourceConfigurationRow, health: SourceHealthRow | None) -> SourceHealth:
    """Overlay liveness, so that a silent collector never looks verified."""
    observed = health_view(health)
    state = effective_source_state(
        enabled=row.settings["enabled"],
        generation=row.generation,
        observed_generation=health.generation if health else None,
        state=observed.state,
        observed_at=health.occurred_at if health else None,
        now=utc_now(),
    )
    if state == "unknown":
        return replace(
            observed,
            state=state,
            code="collector_heartbeat_missing",
            note="Collector heartbeat missing; radio availability is unknown.",
        )
    return replace(observed, state=state)


def apply_radio_source(
    session: Session,
    kind: str,
    protocol: Protocol,
    settings: RadioSettings,
    actor: str,
    source_id: str,
    revision: int | None,
    request_key: str,
    *,
    allow_command_controls: bool = False,
) -> SourceMutation:
    """Save one source that owns a physical radio in the caller's transaction."""
    submitted = asdict(settings)
    if _enables_command_control(submitted) and not allow_command_controls:
        raise AuthError("permission_denied", 403)
    configuration_lock(session)
    # A first connection adds alerts. The rule engine takes this lock before it reads sources.
    lock_runtime(session)
    require_network(session, settings.network_id, protocol)
    if isinstance(settings, DirectSettings) and revision is not None:
        # Endpoint edits can lock the endpoint before the source. Take their
        # catalog lock first so the two paths never wait on each other's row.
        session.execute(select(func.pg_advisory_xact_lock(CATALOG_LOCK)))
    state = session.get(RuntimeState, 1)
    if settings.enabled and state is not None and state.fixture_mode:
        raise SourceError("fixture_source_active", 409)
    # An invalid target must not be reported as a conflict with another source.
    row = session.get(SourceConfigurationRow, source_id, with_for_update=True)
    if row is None:
        if revision is not None:
            raise SourceError("source_not_found", 404)
    elif row.kind != kind:
        raise SourceError("source_not_found", 404)
    elif _enables_command_control(row.settings) and not allow_command_controls:
        raise AuthError("permission_denied", 403)
    elif row.revision != revision:
        raise SourceError("revision_conflict", 409)
    if settings.enabled:
        conflict = session.scalar(
            select(SourceConfigurationRow.id)
            .where(
                SourceConfigurationRow.kind.in_(RADIO_KINDS),
                SourceConfigurationRow.id != source_id,
                SourceConfigurationRow.settings["enabled"].as_boolean().is_(True),
                _same_radio(settings),
            )
            .limit(1)
        )
        if conflict is not None:
            raise SourceError("radio_ownership_conflict", 409)
    joins = row is None or row.network_id != settings.network_id
    if row is None:
        if (session.scalar(select(func.count()).select_from(SourceConfigurationRow)) or 0) >= 64:
            raise SourceError("source_limit", 409)
        row = SourceConfigurationRow(
            id=source_id,
            kind=kind,
            network_id=settings.network_id,
            revision=1,
            generation=0,
            client_id="bunny-ui-" + uuid4().hex,
            settings=submitted,
        )
        session.add(row)
    else:
        if isinstance(settings, DirectSettings):
            # A status report locks the same rows in this order.
            bound = (
                select(VirtualNodeRow)
                .where(VirtualNodeRow.source_id == source_id)
                .order_by(VirtualNodeRow.id)
            )
            for node in session.scalars(bound.with_for_update()):
                if node.target_node_id == settings.expected_node_id:
                    raise SourceError("target_is_radio")
                if node.administration_until is not None:
                    node.administration_until = None
                    node.revision += 1
                    node.updated_at = utc_now()
        row.revision += 1
        row.network_id, row.settings = settings.network_id, submitted
    if joins:
        add_default_alerts(session, row, actor, utc_now())
    work_id = queue_work(
        session,
        "mqtt.source.changed",
        {"source_id": source_id},
        _projection_key(request_key),
    )
    _audit(session, actor, kind + ".source.save", source_id)
    return SourceMutation(source_id, row.revision, work_id)


def save_source_in_session(
    session: Session,
    settings: MqttSettings,
    secret: SealedSecret | None,
    actor: str,
    source_id: str,
    revision: int | None,
    request_key: str,
    secret_fingerprint: str | None,
    *,
    new_host_drops_secret: bool = False,
) -> SourceMutation:
    if (secret is None) != (secret_fingerprint is None):
        raise SourceError("secret_fingerprint_unavailable", 503)
    target = _request_target(source_id, revision, request_key)
    request = ["source.save", target, revision, asdict(settings), secret_fingerprint]
    if new_host_drops_secret:
        request.append("new_host_drops_secret")
    fingerprint = _fingerprint(request)
    existing = _request(session, request_key, fingerprint)
    if existing:
        return SourceMutation(**existing)
    configuration_lock(session)
    lock_runtime(session)
    require_network(session, settings.network_id, Protocol.MESHTASTIC)
    state = session.get(RuntimeState, 1)
    if settings.enabled and state is not None and state.fixture_mode:
        raise SourceError("fixture_source_active", 409)
    row = session.scalar(
        select(SourceConfigurationRow)
        .where(SourceConfigurationRow.id == source_id)
        .with_for_update()
    )
    joins = row is None or row.network_id != settings.network_id
    if row is None:
        if revision is not None:
            raise SourceError("source_not_found", 404)
        if (session.scalar(select(func.count()).select_from(SourceConfigurationRow)) or 0) >= 64:
            raise SourceError("source_limit", 409)
        row = SourceConfigurationRow(
            id=source_id,
            network_id=settings.network_id,
            revision=1,
            generation=0,
            client_id="bunny-ui-" + uuid4().hex,
            settings=asdict(settings),
        )
        session.add(row)
    else:
        if row.kind != "mqtt":
            raise SourceError("source_not_found", 404)
        if row.revision != revision:
            raise SourceError("revision_conflict", 409)
        changed_endpoint = any(
            row.settings[name] != getattr(settings, name) for name in ("hostname", "port", "tls")
        )
        if changed_endpoint and row.secret_key_id is not None and secret is None:
            # A stored login never goes to another endpoint. On the same host, a missing
            # one is more likely forgotten than meant.
            same_host = row.settings["hostname"].lower() == settings.hostname.lower()
            if same_host or not new_host_drops_secret:
                raise SourceError("secret_reentry_required", 409)
            row.secret_key_id = row.secret_ciphertext = None
            _audit(session, actor, "source.secret.remove", source_id)
        row.network_id = settings.network_id
        row.revision += 1
        row.settings = asdict(settings)
    if secret is not None:
        row.secret_key_id, row.secret_ciphertext = secret.key_id, secret.ciphertext
    if joins:
        add_default_alerts(session, row, actor, utc_now())
    work_id = queue_work(
        session,
        "mqtt.source.changed",
        {"source_id": source_id},
        _projection_key(request_key),
    )
    result = SourceMutation(source_id, row.revision, work_id)
    _remember(session, request_key, fingerprint, asdict(result))
    _audit(session, actor, "source.save", source_id)
    if secret is not None:
        _audit(session, actor, "source.secret.replace", source_id)
    return result


def save_channel_in_session(
    session: Session,
    network_id: str,
    name: str,
    mode: str,
    secret: SealedSecret,
    actor: str,
    channel_id: str,
    revision: int | None,
    request_key: str,
    secret_fingerprint: str,
    *,
    refreshed_source: str | None = None,
) -> Channel:
    if not secret_fingerprint:
        raise SourceError("secret_fingerprint_unavailable", 503)
    fingerprint = _fingerprint(
        ["channel.save", network_id, name, mode, revision, secret_fingerprint]
    )
    existing = _request(session, request_key, fingerprint)
    if existing:
        return Channel(**existing)
    configuration_lock(session)
    # Saved keys follow the Meshtastic channel convention.
    require_network(session, network_id, Protocol.MESHTASTIC)
    row = session.scalar(select(ChannelRow).where(ChannelRow.id == channel_id).with_for_update())
    if row is None:
        if revision is not None:
            raise SourceError("channel_not_found", 404)
        count = (
            session.scalar(
                select(func.count())
                .select_from(ChannelRow)
                .where(ChannelRow.network_id == network_id)
            )
            or 0
        )
        if count >= 64:
            raise SourceError("channel_limit", 409)
        row = ChannelRow(
            id=channel_id,
            network_id=network_id,
            name=name,
            mode=mode,
            revision=1,
            secret_key_id=secret.key_id,
            secret_ciphertext=secret.ciphertext,
        )
        session.add(row)
    else:
        if row.revision != revision or row.network_id != network_id:
            raise SourceError("revision_conflict", 409)
        row.revision += 1
        row.name, row.mode = name, mode
        row.secret_key_id, row.secret_ciphertext = secret.key_id, secret.ciphertext
    for source in session.scalars(
        select(SourceConfigurationRow)
        .where(SourceConfigurationRow.network_id == network_id)
        .where(SourceConfigurationRow.kind == "mqtt")
        .order_by(SourceConfigurationRow.id)
        .with_for_update()
    ):
        if source.id == refreshed_source:
            continue
        source.revision += 1
        queue_work(
            session,
            "mqtt.source.changed",
            {"source_id": source.id},
            _source_key(request_key, source.id),
        )
    result = Channel(row.id, row.network_id, row.name, row.mode, row.revision, True)
    _remember(session, request_key, fingerprint, asdict(result))
    _audit(session, actor, "channel.replace", channel_id)
    return result


class PostgresSourceRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def networks(self) -> tuple[Network, ...]:
        with self.database.session() as session:
            return tuple(
                Network(row.id, row.name, row.protocol)
                for row in session.scalars(select(NetworkRow).order_by(NetworkRow.name))
            )

    def create_network(
        self,
        name: str,
        actor: str,
        request_key: str,
        protocol: str = Protocol.MESHTASTIC.value,
    ) -> Network:
        # A default network keeps the fingerprint that earlier releases stored.
        request = ["network.create", name]
        if protocol != Protocol.MESHTASTIC.value:
            request.append(protocol)
        fingerprint = _fingerprint(request)
        with self.database.session() as session:
            existing = _request(session, request_key, fingerprint)
            if existing:
                return Network(**existing)
            configuration_lock(session)
            require_network_capacity(session)
            # A request key can create another network after it expires, so the ID is not derived.
            result = Network("network-" + uuid4().hex, name, protocol)
            session.add(NetworkRow(**asdict(result)))
            _remember(session, request_key, fingerprint, asdict(result))
            _audit(session, actor, "network.create", result.id)
            return result

    def sources(self) -> tuple[MqttSource, ...]:
        with self.database.session("REPEATABLE READ") as session:
            return tuple(
                source_view(row, session.get(SourceHealthRow, row.id))
                for row in session.scalars(
                    select(SourceConfigurationRow)
                    .where(SourceConfigurationRow.kind == "mqtt")
                    .order_by(SourceConfigurationRow.id)
                )
            )

    def direct_sources(self) -> tuple[DirectSource, ...]:
        with self.database.session("REPEATABLE READ") as session:
            return tuple(
                DirectSource(
                    row.id,
                    row.revision,
                    DirectSettings(**row.settings),
                    _radio_health(row, session.get(SourceHealthRow, row.id)),
                )
                for row in session.scalars(
                    select(SourceConfigurationRow)
                    .where(SourceConfigurationRow.kind == "direct")
                    .order_by(SourceConfigurationRow.id)
                )
            )

    def meshcore_sources(self) -> tuple[MeshCoreSource, ...]:
        with self.database.session("REPEATABLE READ") as session:
            result: list[MeshCoreSource] = []
            for row in session.scalars(
                select(SourceConfigurationRow)
                .where(SourceConfigurationRow.kind == "meshcore")
                .order_by(SourceConfigurationRow.id)
            ):
                settings = MeshCoreSettings(**row.settings)
                health = _radio_health(row, session.get(SourceHealthRow, row.id))
                result.append(
                    MeshCoreSource(row.id, row.revision, settings, health, settings.capabilities)
                )
            return tuple(result)

    def save_direct_source(
        self,
        settings: DirectSettings,
        actor: str,
        source_id: str,
        revision: int | None,
        request_key: str,
        *,
        allow_command_controls: bool = False,
    ) -> SourceMutation:
        return self._save_radio_source(
            "direct",
            Protocol.MESHTASTIC,
            settings,
            actor,
            source_id,
            revision,
            request_key,
            allow_command_controls=allow_command_controls,
        )

    def save_meshcore_source(
        self,
        settings: MeshCoreSettings,
        actor: str,
        source_id: str,
        revision: int | None,
        request_key: str,
    ) -> SourceMutation:
        return self._save_radio_source(
            "meshcore", Protocol.MESHCORE, settings, actor, source_id, revision, request_key
        )

    def _save_radio_source(
        self,
        kind: str,
        protocol: Protocol,
        settings: RadioSettings,
        actor: str,
        source_id: str,
        revision: int | None,
        request_key: str,
        *,
        allow_command_controls: bool = False,
    ) -> SourceMutation:
        """Save one source that owns a physical radio, whichever protocol it speaks.

        An exact retry returns its first result whatever changed since. Every other save needs
        the caller's authority if the submitted or the locked settings enable a command control.
        """
        submitted = asdict(settings)
        target = _request_target(source_id, revision, request_key)
        fingerprint = _fingerprint([kind + ".save", target, revision, submitted])
        with self.database.session() as session:
            existing = _request(session, request_key, fingerprint)
            if existing:
                return SourceMutation(**existing)
            result = apply_radio_source(
                session,
                kind,
                protocol,
                settings,
                actor,
                source_id,
                revision,
                request_key,
                allow_command_controls=allow_command_controls,
            )
            _remember(session, request_key, fingerprint, asdict(result))
            return result

    def save_source(
        self,
        settings: MqttSettings,
        secret: SealedSecret | None,
        actor: str,
        source_id: str,
        revision: int | None,
        request_key: str,
        secret_fingerprint: str | None,
        *,
        new_host_drops_secret: bool = False,
    ) -> SourceMutation:
        with self.database.session() as session:
            return save_source_in_session(
                session,
                settings,
                secret,
                actor,
                source_id,
                revision,
                request_key,
                secret_fingerprint,
                new_host_drops_secret=new_host_drops_secret,
            )

    def delete_source(
        self,
        source_id: str,
        revision: int,
        actor: str,
        request_key: str,
        *,
        allow_command_controls: bool = False,
    ) -> SourceMutation:
        """Forget the settings and the login of a source of any kind.

        A running collector ends on the next pass of its supervisor, because its settings are
        gone. What it already recorded keeps its source and ends with the usual retention.
        """
        fingerprint = _fingerprint(["source.delete", source_id, revision])
        with self.database.session() as session:
            existing = _request(session, request_key, fingerprint)
            if existing:
                return SourceMutation(**existing)
            configuration_lock(session)
            # A new phone app connection takes this lock before it reads its source.
            session.execute(select(func.pg_advisory_xact_lock(CATALOG_LOCK)))
            row = session.get(SourceConfigurationRow, source_id, with_for_update=True)
            if row is None:
                raise SourceError("source_not_found", 404)
            if _enables_command_control(row.settings) and not allow_command_controls:
                raise AuthError("permission_denied", 403)
            if row.revision != revision:
                raise SourceError("revision_conflict", 409)
            if session.scalar(
                select(VirtualNodeRow.id).where(VirtualNodeRow.source_id == source_id).limit(1)
            ):
                # Apps and a name in Tailscale can depend on it.
                raise SourceError("source_has_phone_app", 409)
            session.execute(delete(SourceCheckRow).where(SourceCheckRow.source_id == source_id))
            session.delete(row)
            work_id = queue_work(
                session,
                "mqtt.source.changed",
                {"source_id": source_id, "deleted": True},
                _projection_key(request_key),
            )
            result = SourceMutation(source_id, revision, work_id)
            _remember(session, request_key, fingerprint, asdict(result))
            _audit(session, actor, "source.delete", source_id)
            return result

    def channels(self, network_id: str) -> tuple[Channel, ...]:
        with self.database.session() as session:
            return tuple(
                Channel(row.id, row.network_id, row.name, row.mode, row.revision, True)
                for row in session.scalars(
                    select(ChannelRow)
                    .where(ChannelRow.network_id == network_id)
                    .order_by(ChannelRow.name)
                )
            )

    def save_channel(
        self,
        network_id: str,
        name: str,
        mode: str,
        secret: SealedSecret,
        actor: str,
        channel_id: str,
        revision: int | None,
        request_key: str,
        secret_fingerprint: str,
    ) -> Channel:
        with self.database.session() as session:
            return save_channel_in_session(
                session,
                network_id,
                name,
                mode,
                secret,
                actor,
                channel_id,
                revision,
                request_key,
                secret_fingerprint,
            )

    def enroll(self, source_id: str, native_id: int, actor: str, request_key: str) -> Enrollment:
        fingerprint = _fingerprint(["node.enroll", source_id, native_id])
        with self.database.session() as session:
            existing = _request(session, request_key, fingerprint)
            if existing:
                return Enrollment(**existing)
            source = session.scalar(
                select(SourceConfigurationRow)
                .where(SourceConfigurationRow.id == source_id)
                .with_for_update()
            )
            if source is None or source.kind != "mqtt":
                raise SourceError("source_not_found", 404)
            node_id = mesh_node_id(source.network_id, native_id)
            result = Enrollment(node_id, f"!{native_id:08x}", source.network_id, source_id, True)
            queue_work(
                session,
                "mqtt.node.enroll",
                {
                    "node_id": node_id,
                    "native_id": native_id,
                    "source_id": source_id,
                    "network_id": source.network_id,
                },
                _projection_key(request_key),
            )
            _remember(session, request_key, fingerprint, asdict(result))
            _audit(session, actor, "node.enroll", node_id)
            return result

    def node_data(self, node_id: str) -> NodeData:
        with self.database.session() as session:
            row = session.get(NodeIdentityRow, node_id)
            if row is None:
                raise SourceError("node_data_not_found", 404)
            metrics = tuple(
                NodeMetric(
                    item["name"],
                    item["value"],
                    item["unit"],
                    datetime.fromisoformat(item["received_at"])
                    if item.get("received_at")
                    else None,
                    item["source_id"],
                    item.get("ingest_class", "live"),
                    item.get("age_unknown", False),
                )
                for item in row.metrics
            )
            return NodeData(
                row.id,
                # A MeshCore identity is a full public key and has no integer form.
                f"!{row.native_id:08x}" if row.native_id is not None else row.native_key or row.id,
                row.identity_state,
                tuple(row.notes),
                metrics,
                row.metadata_at,
            )

    def enqueue_check(self, source_id: str, actor: str, request_key: str) -> SourceCheck:
        fingerprint = _fingerprint(["source.check", source_id])
        with self.database.session() as session:
            existing = _request(session, request_key, fingerprint)
            if existing:
                return SourceCheck(**existing)
            source = session.scalar(
                select(SourceConfigurationRow)
                .where(SourceConfigurationRow.id == source_id)
                .with_for_update()
            )
            if source is None or source.kind != "mqtt":
                raise SourceError("source_not_found", 404)
            now = utc_now()
            outstanding = (
                session.scalar(
                    select(func.count())
                    .select_from(SourceCheckRow)
                    .where(
                        SourceCheckRow.source_id == source_id,
                        SourceCheckRow.expires_at > now,
                        SourceCheckRow.result["state"].astext == "queued",
                    )
                )
                or 0
            )
            if outstanding >= 1:
                raise SourceError("source_check_pending", 409)
            result = SourceCheck("check-" + uuid4().hex, source_id, source.revision, "queued")
            session.add(
                SourceCheckRow(
                    id=result.id,
                    source_id=source_id,
                    revision=source.revision,
                    created_at=now,
                    expires_at=now + timedelta(seconds=60),
                    result={"state": "queued", "code": None},
                )
            )
            _remember(session, request_key, fingerprint, asdict(result))
            _audit(session, actor, "source.check", source_id)
            return result

    def check(self, check_id: str) -> SourceCheck:
        with self.database.session() as session:
            row = session.get(SourceCheckRow, check_id)
            if row is None:
                raise SourceError("source_check_not_found", 404)
            return SourceCheck(
                row.id, row.source_id, row.revision, row.result["state"], row.result.get("code")
            )

    def override_position(
        self,
        node_id: str,
        longitude: float | None,
        latitude: float | None,
        actor: str,
        request_key: str,
    ) -> WorkReceipt:
        fingerprint = _fingerprint(["position.override", node_id, longitude, latitude])
        with self.database.session() as session:
            existing = _request(session, request_key, fingerprint)
            if existing:
                return replace(WorkReceipt(**existing), duplicate=True)
            if session.get(NodeProjection, node_id) is None:
                raise SourceError("node_not_found", 404)
            work_id = queue_work(
                session,
                "node.position.override",
                {
                    "node_id": node_id,
                    "longitude": longitude,
                    "latitude": latitude,
                    "received_at": utc_now().isoformat(),
                },
                _projection_key(request_key),
            )
            result = WorkReceipt(work_id)
            _remember(session, request_key, fingerprint, asdict(result))
            _audit(session, actor, "node.position.override", node_id)
            return result
