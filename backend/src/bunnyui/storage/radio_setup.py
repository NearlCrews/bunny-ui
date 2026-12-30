"""Keep the check of a picked radio, and turn a finished check into a source."""

from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4, uuid7

from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.observations import Protocol, utc_now
from bunnyui.domain.pages import selection_fingerprint
from bunnyui.domain.radio_settings import RadioTransport
from bunnyui.domain.radio_setup import (
    CHECK_PERIOD,
    CHECK_RETENTION,
    DEFAULT_NETWORK,
    FAILURES,
    HANDSHAKE_SECONDS,
    OPEN_STATES,
    PUBLIC_CHANNEL,
    UNFINISHED_STATES,
    RadioAddress,
    RadioCheck,
    RadioConnection,
    RadioFacts,
    RadioInUse,
    SavedRadio,
    internet_step_key,
)
from bunnyui.domain.secrets import SealedSecret
from bunnyui.domain.sources import MqttSettings, Network, SourceError
from bunnyui.storage.audited_changes import change_once, record_audit
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.radio_setup_tables import RadioCheckRow
from bunnyui.storage.request_keys import lookup_request, remember_request
from bunnyui.storage.source_tables import ChannelRow, NetworkRow, SourceConfigurationRow
from bunnyui.storage.sources import (
    RADIO_KINDS,
    apply_radio_source,
    configuration_lock,
    release_request,
    require_network_capacity,
    save_channel_in_session,
    save_source_in_session,
)
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, undefer

# Serializes new checks, so that one person never has two.
RADIO_CHECK_LOCK = 478033288751


def _radio_sources(session: Session) -> list[SourceConfigurationRow]:
    return list(
        session.scalars(
            select(SourceConfigurationRow)
            .where(SourceConfigurationRow.kind.in_(RADIO_KINDS))
            .order_by(SourceConfigurationRow.id)
        )
    )


def _earlier(session: Session, node_id: str) -> SourceConfigurationRow | None:
    """Find the source that this radio had before, turned on or off."""
    return next(
        (
            source
            for source in _radio_sources(session)
            if source.settings.get("expected_node_id") == node_id
        ),
        None,
    )


def _saved(session: Session) -> tuple[SavedRadio, ...]:
    return tuple(
        SavedRadio(
            row.id,
            str(row.settings.get("expected_node_id") or row.settings["expected_public_key"]),
            RadioAddress(
                row.settings["transport"],
                row.settings["endpoint"],
                row.settings["port"],
                row.settings["baudrate"],
            ),
            row.settings["name"],
            row.settings["enabled"],
        )
        for row in _radio_sources(session)
    )


def _address(row: RadioCheckRow) -> RadioAddress:
    return RadioAddress(cast(RadioTransport, row.transport), row.endpoint, row.port, row.baudrate)


def _clear_code(row: RadioCheckRow) -> None:
    row.secret_key_id = row.secret_ciphertext = None


def _default_network(session: Session, actor: str, now: datetime) -> Network:
    """Return the first Meshtastic network, or create the one that a new user needs."""
    configuration_lock(session)
    rows = session.scalars(
        select(NetworkRow)
        .where(NetworkRow.protocol == Protocol.MESHTASTIC.value)
        .order_by(NetworkRow.name, NetworkRow.id)
    ).all()
    if len(rows) > 1:
        raise SourceError("network_choice_required", 409)
    if rows:
        return Network(rows[0].id, rows[0].name, rows[0].protocol)
    require_network_capacity(session)
    network = Network("network-" + uuid4().hex, DEFAULT_NETWORK, Protocol.MESHTASTIC.value)
    session.add(NetworkRow(id=network.id, name=network.name, protocol=network.protocol))
    # A source refers to its network, and nothing else orders the two inserts.
    session.flush()
    record_audit(session, now, actor, "network.create", network.id, "applied")
    return network


class PostgresRadioSetup:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock

    def _view(self, session: Session, row: RadioCheckRow) -> RadioCheck:
        # The process that worked on a check can end without a word.
        late = row.state in UNFINISHED_STATES and row.expires_at <= self._clock()
        earlier = None
        if row.state == "found" and row.node_id is not None:
            earlier = _earlier(session, row.node_id)
        return RadioCheck(
            row.id,
            "failed" if late else row.state,
            _address(row),
            row.created_at.astimezone(UTC),
            row.expires_at.astimezone(UTC),
            "check_expired" if late else row.code,
            row.node_id,
            row.name,
            row.firmware,
            row.source_id,
            earlier.network_id if earlier is not None else None,
        )

    def _row(self, session: Session, check_id: str, *, lock: bool = False) -> RadioCheckRow:
        row = session.get(RadioCheckRow, check_id, with_for_update=lock)
        if row is None:
            raise SourceError("radio_check_not_found", 404)
        return row

    def saved_radios(self) -> tuple[SavedRadio, ...]:
        with self._database.session() as session:
            return _saved(session)

    def begin(self, address: RadioAddress, actor: str, request_key: str) -> RadioCheck:
        """Start one check. It replaces an unfinished one of the same person."""

        def apply(session: Session, now: datetime) -> tuple[str, str]:
            state = session.get(RuntimeState, 1)
            if state is not None and state.fixture_mode:
                raise SourceError("fixture_source_active", 409)
            for row in session.scalars(
                select(RadioCheckRow)
                .where(RadioCheckRow.actor == actor, RadioCheckRow.state.in_(UNFINISHED_STATES))
                .with_for_update()
            ):
                row.state = "canceled"
                _clear_code(row)
            row = RadioCheckRow(
                id=str(uuid7()),
                actor=actor,
                transport=address.transport,
                endpoint=address.endpoint,
                port=address.port,
                baudrate=address.baudrate,
                state="queued",
                created_at=now,
                expires_at=now + CHECK_PERIOD,
            )
            session.add(row)
            return row.id, "queued"

        request = [address.transport, address.endpoint, address.port, address.baudrate]
        return self.get(
            change_once(
                self._database,
                self._clock,
                RADIO_CHECK_LOCK,
                "radio.check",
                actor,
                request_key,
                request,
                apply,
            )
        )

    def get(self, check_id: str) -> RadioCheck:
        with self._database.session() as session:
            return self._view(session, self._row(session, check_id))

    def store_code(self, check_id: str, code: SealedSecret) -> RadioCheck:
        with self._database.session() as session:
            row = self._row(session, check_id, lock=True)
            if self._view(session, row).state != "code_needed":
                raise SourceError("bluetooth_code_not_expected", 409)
            row.secret_key_id, row.secret_ciphertext = code.key_id, code.ciphertext
            row.state = "pairing"
            return self._view(session, row)

    def cancel(self, check_id: str, actor: str) -> RadioCheck:
        """End a check. A radio that already became a source stays as it is."""
        with self._database.session() as session:
            row = self._row(session, check_id, lock=True)
            if row.state in (*UNFINISHED_STATES, "found"):
                row.state = "canceled"
                _clear_code(row)
                record_audit(session, self._clock(), actor, "radio.check.cancel", row.id, "applied")
            return self._view(session, row)

    def connect(
        self,
        check_id: str,
        name: str,
        network_id: str | None,
        actor: str,
        *,
        allow_command_controls: bool,
    ) -> RadioConnection:
        """Save the checked radio as an enabled source. A repeated call finds the same one."""
        with self._database.session() as session:
            row = self._row(session, check_id, lock=True)
            if row.state == "connected" and row.source_id is not None:
                saved = session.get(SourceConfigurationRow, row.source_id)
                if saved is None:
                    raise SourceError("source_not_found", 404)
                return RadioConnection(saved.id, saved.revision, saved.network_id)
            if row.state != "found" or row.node_id is None:
                raise SourceError("radio_check_not_ready", 409)
            now = self._clock()
            configuration_lock(session)
            earlier = _earlier(session, row.node_id)
            if network_id is None:
                network_id = (
                    earlier.network_id
                    if earlier is not None
                    else _default_network(session, actor, now).id
                )
            address = _address(row)
            handshake = HANDSHAKE_SECONDS[address.transport]
            settings = DirectSettings(
                name,
                network_id,
                address.transport,
                address.endpoint,
                row.node_id,
                port=address.port,
                baudrate=address.baudrate,
                enabled=True,
                handshake_timeout_seconds=handshake,
            )
            if earlier is not None:
                if earlier.settings["enabled"]:
                    raise SourceError("radio_ownership_conflict", 409)
                # The same radio returns, so its history and its other settings stay.
                settings = replace(
                    DirectSettings(**earlier.settings),
                    name=settings.name,
                    network_id=settings.network_id,
                    transport=settings.transport,
                    endpoint=settings.endpoint,
                    port=settings.port,
                    baudrate=settings.baudrate,
                    enabled=True,
                    handshake_timeout_seconds=handshake,
                )
            saved_source = apply_radio_source(
                session,
                "direct",
                Protocol.MESHTASTIC,
                settings,
                actor,
                earlier.id if earlier is not None else "source-" + uuid4().hex,
                earlier.revision if earlier is not None else None,
                "radio-check:" + row.id,
                allow_command_controls=allow_command_controls,
            )
            row.state, row.source_id = "connected", saved_source.id
            return RadioConnection(saved_source.id, saved_source.revision, network_id)

    def watch(
        self,
        settings: MqttSettings,
        network_id: str | None,
        source_id: str,
        revision: int | None,
        secret: SealedSecret | None,
        secret_fingerprint: str | None,
        actor: str,
        request_key: str,
        prepare_channel: Callable[[str], tuple[str, SealedSecret, str]],
    ) -> RadioConnection:
        fingerprint = selection_fingerprint(
            [
                asdict(settings),
                network_id,
                source_id if revision is not None else None,
                revision,
                secret_fingerprint,
            ]
        )
        with self._database.session() as session:
            prior = lookup_request(
                session, request_key, fingerprint, expire=release_request, clock=self._clock
            )
            if prior is not None:
                return RadioConnection(**prior)
            configuration_lock(session)
            if network_id is None and revision is not None:
                source = session.get(SourceConfigurationRow, source_id)
                if source is None or source.kind != "mqtt":
                    raise SourceError("source_not_found", 404)
                network_id = source.network_id
            if network_id is None:
                network_id = _default_network(session, actor, self._clock()).id
            saved = save_source_in_session(
                session,
                replace(settings, network_id=network_id),
                secret,
                actor,
                source_id,
                revision,
                internet_step_key(request_key, "source"),
                secret_fingerprint,
                new_host_drops_secret=True,
            )
            has_channel = session.scalar(
                select(ChannelRow.id)
                .where(ChannelRow.network_id == network_id, ChannelRow.name == PUBLIC_CHANNEL)
                .limit(1)
            )
            if has_channel is None:
                channel_id, channel_secret, channel_fingerprint = prepare_channel(network_id)
                # The source save already queued a refresh for the channel we are adding.
                save_channel_in_session(
                    session,
                    network_id,
                    PUBLIC_CHANNEL,
                    "aes_ctr",
                    channel_secret,
                    actor,
                    channel_id,
                    None,
                    internet_step_key(request_key, "channel"),
                    channel_fingerprint,
                    refreshed_source=saved.id,
                )
            result = RadioConnection(saved.id, saved.revision, network_id)
            remember_request(session, request_key, fingerprint, asdict(result), self._clock())
            return result


class PostgresRadioChecks:
    """The side of the connectors. It changes a check only while it owns it."""

    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock

    def _change(self, check_id: str, owner: str, values: dict[str, object], *states: str) -> bool:
        with self._database.session() as session:
            changed = session.scalars(
                update(RadioCheckRow)
                .where(
                    RadioCheckRow.id == check_id,
                    RadioCheckRow.claimed_by == owner,
                    RadioCheckRow.state.in_(states or OPEN_STATES),
                    RadioCheckRow.expires_at > self._clock(),
                )
                .values(**values)
                .returning(RadioCheckRow.id)
            )
            return changed.first() is not None

    def recover(self, owner: str) -> None:
        """End the checks that an earlier process left, and remove old ones."""
        with self._database.session() as session:
            session.execute(
                update(RadioCheckRow)
                .where(RadioCheckRow.state.in_(OPEN_STATES), RadioCheckRow.claimed_by != owner)
                .values(
                    state="failed", code="check_failed", secret_key_id=None, secret_ciphertext=None
                )
            )
            now = self._clock()
            session.execute(
                update(RadioCheckRow)
                .where(RadioCheckRow.expires_at <= now, RadioCheckRow.secret_key_id.is_not(None))
                .values(secret_key_id=None, secret_ciphertext=None)
            )
            session.execute(
                delete(RadioCheckRow).where(RadioCheckRow.created_at <= now - CHECK_RETENTION)
            )

    def claim(self, owner: str, limit: int) -> tuple[RadioCheck, ...]:
        now = self._clock()
        with self._database.session() as session:
            rows = session.scalars(
                select(RadioCheckRow)
                .where(RadioCheckRow.state == "queued", RadioCheckRow.expires_at > now)
                .order_by(RadioCheckRow.created_at, RadioCheckRow.id)
                .limit(limit)
                .with_for_update(skip_locked=True)
            ).all()
            for row in rows:
                row.claimed_by, row.state = owner, "opening"
            return tuple(
                RadioCheck(
                    row.id,
                    row.state,
                    _address(row),
                    row.created_at,
                    row.expires_at,
                )
                for row in rows
            )

    def advance(self, check_id: str, owner: str, state: str) -> bool:
        if state not in OPEN_STATES:
            raise ValueError("unknown step of a radio check")
        return self._change(check_id, owner, {"state": state})

    def waiting(self, check_id: str, owner: str) -> bool:
        """Say whether a person still waits for this check."""
        with self._database.session() as session:
            row = session.get(RadioCheckRow, check_id)
            return (
                row is not None
                and row.claimed_by == owner
                and row.state in OPEN_STATES
                and row.expires_at > self._clock()
            )

    def take_code(self, check_id: str, owner: str) -> SealedSecret | None:
        with self._database.session() as session:
            row = session.scalar(
                select(RadioCheckRow)
                .options(undefer(RadioCheckRow.secret_ciphertext))
                .where(RadioCheckRow.id == check_id, RadioCheckRow.claimed_by == owner)
                .with_for_update()
            )
            if row is None or row.secret_key_id is None or row.secret_ciphertext is None:
                return None
            code = SealedSecret(row.secret_key_id, row.secret_ciphertext)
            _clear_code(row)
            return code

    def succeed(self, check_id: str, owner: str, facts: RadioFacts) -> bool:
        return self._change(
            check_id,
            owner,
            {
                "state": "found",
                "node_id": facts.node_id,
                "name": facts.name,
                "firmware": facts.firmware,
            },
        )

    def fail(self, check_id: str, owner: str, code: str, source_id: str | None = None) -> bool:
        if code not in FAILURES:
            raise ValueError("unknown failure of a radio check")
        return self._change(
            check_id,
            owner,
            {
                "state": "failed",
                "code": code,
                "source_id": source_id,
                "secret_key_id": None,
                "secret_ciphertext": None,
            },
        )

    def radios_in_use(self) -> tuple[RadioInUse, ...]:
        with self._database.session() as session:
            return tuple(radio for radio in _saved(session) if radio.enabled)
