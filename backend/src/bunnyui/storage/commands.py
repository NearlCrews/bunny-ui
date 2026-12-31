"""The durable command queue that every caller of a physical radio shares.

Each method is one short transaction, and none waits for a radio or a network. Every method
takes the locks that it needs in this order, so no two methods can wait for each other:

1. the request key
2. the runtime state, which the projector also locks first
3. the source configuration
4. the radio's pacing row
5. command rows, by sequence
6. target pacing rows, by target

A dispatch commits before its caller writes to the radio. Nothing here returns a dispatched
command to the queue.
"""

import secrets
from collections.abc import Callable, Iterable
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from uuid import UUID, uuid7

from bunnyui.domain.command_pacing import RADIO_INTERVAL, record_send
from bunnyui.domain.command_routing import (
    PERSONAL_TEXTS,
    CommandError,
    CommandRadio,
    CommandRequest,
    Operation,
    require_identifier,
    require_range,
)
from bunnyui.domain.command_views import MAX_COMMAND_PAGE, CommandControl, CommandPage
from bunnyui.domain.commands import (
    IN_FLIGHT_STATES,
    MAX_PACKET_ID,
    Command,
    CommandEvidence,
    CommandState,
    EvidenceKind,
    cancel,
    close_response_period,
    dispatch,
    queue,
    record_evidence,
    reject,
    settle_lost_dispatch,
)
from bunnyui.domain.movements import REQUEST_KINDS
from bunnyui.domain.observations import NodeNotFound, utc_now
from bunnyui.domain.owner_management import OWNER_OPERATIONS
from bunnyui.domain.pages import selection_fingerprint
from bunnyui.domain.sources import SourceError
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.automation_gate import AutomationGate, automated_send_time
from bunnyui.storage.command_codec import (
    MAX_STORED_EVIDENCE,
    decode_command,
    read_pacing,
    write_pacing,
    write_progress,
)
from bunnyui.storage.command_maintenance import sweep_commands
from bunnyui.storage.command_submission import (
    MAX_PENDING as MAX_PENDING,
)
from bunnyui.storage.command_submission import (
    Waiting,
    direct_refusal,
    earliest_send,
    missing_text,
    open_waiting,
    packet_id_used,
    request_fingerprint,
    require_radio,
    submit_command,
    take_text,
)
from bunnyui.storage.command_tables import (
    CommandControlRow,
    CommandRadioPacingRow,
    CommandRow,
    CommandTargetPacingRow,
)
from bunnyui.storage.command_transactions import ACTIVE_COMMANDS as _ACTIVE
from bunnyui.storage.command_transactions import WAITING_COMMANDS as _WAITING
from bunnyui.storage.command_transactions import close_unsendable as _close_unsendable
from bunnyui.storage.command_transactions import live_state as _live_state
from bunnyui.storage.command_transactions import lock_commands as _lock_commands
from bunnyui.storage.command_transactions import lock_radio as _lock_radio
from bunnyui.storage.database import Database
from bunnyui.storage.message_sending import name_sent_packet, queued_channel
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.owner_operations import owns_writer
from bunnyui.storage.request_keys import lookup_request, remember_request
from bunnyui.storage.rule_notices import announce
from bunnyui.storage.source_tables import (
    NodeIdentityRow,
    SourceConfigurationRow,
)
from bunnyui.storage.sources import release_request
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

# Audit columns hold this many characters.
MAX_AUDITED_NAME = 80
# A caution of BunnyUI, not a firmware limit. The radio does not say when it can send again.
DUTY_CYCLE_HOLD = timedelta(minutes=5)


def _require_evidence_source(session: Session, evidence: CommandEvidence) -> None:
    source = session.execute(
        select(
            SourceConfigurationRow.network_id,
            SourceConfigurationRow.generation,
            SourceConfigurationRow.settings,
        )
        .where(SourceConfigurationRow.id == evidence.source_id)
        .with_for_update(read=True)
    ).one_or_none()
    if (
        source is None
        or not source.settings["enabled"]
        or (source.network_id, source.generation) != (evidence.network_id, evidence.generation)
    ):
        raise CommandError("source_ownership_lost", 409)


def _lock_targets(
    session: Session, requests: Iterable[CommandRequest]
) -> dict[str, CommandTargetPacingRow]:
    """Lock the targets of neighbor requests. No other operation has a limit by target."""
    targets = sorted(
        {
            request.target.native_id
            for request in requests
            if request.operation is Operation.REQUEST_NEIGHBOR_INFO
        }
    )
    if not targets:
        return {}
    session.execute(
        insert(CommandTargetPacingRow)
        .values([{"target_id": target} for target in targets])
        .on_conflict_do_nothing()
    )
    rows = session.scalars(
        select(CommandTargetPacingRow)
        .where(CommandTargetPacingRow.target_id.in_(targets))
        .order_by(CommandTargetPacingRow.target_id)
        .with_for_update()
    )
    return {row.target_id: row for row in rows}


def _lock_command(session: Session, command_id: str) -> CommandRow:
    rows = _lock_commands(
        session, CommandRow.id == command_id, CommandRow.operation.not_in(OWNER_OPERATIONS)
    )
    if not rows:
        raise CommandError("command_not_found", 404)
    return rows[0]


def _refusal(request: CommandRequest, radio: CommandRadio, channels: frozenset[int]) -> str | None:
    """Return why the present session cannot send a request that an earlier one accepted."""
    chosen = request.radio
    if (radio.network_id, radio.physical_id) != (chosen.network_id, chosen.physical_id):
        return "different_radio"
    try:
        request.hop_limit_through(radio)
    except CommandError as error:
        return str(error.code)
    if request.channel_index not in channels:
        return "radio_channel_disabled"
    return None


def _path_works(request: CommandRequest, mqtt_channels: frozenset[int]) -> bool:
    return not request.target.mqtt_only or request.channel_index in mqtt_channels


def _paced_send(
    row: CommandRow,
    request: CommandRequest,
    radio: CommandRadioPacingRow,
    targets: dict[str, CommandTargetPacingRow],
    now: datetime,
) -> datetime:
    """Return when every interval that applies to the author of a command permits it."""
    earliest = earliest_send(request, radio, targets.get(request.target.native_id), now)
    if row.rule_id is None:
        return earliest
    return max(earliest, automated_send_time(request.operation, radio, now))


def _send_time(
    row: CommandRow,
    command: Command,
    radio: CommandRadioPacingRow,
    targets: dict[str, CommandTargetPacingRow],
    now: datetime,
) -> datetime:
    """Return when the pacing and the stored forecast both permit a waiting command."""
    stored = command.earliest_send_at
    earliest = _paced_send(row, command.request, radio, targets, now)
    return earliest if stored is None else max(earliest, stored)


def _unused_packet_id(session: Session, physical_id: str) -> int:
    """Choose an unpredictable ID. The radio's pacing lock keeps the choice unique."""
    while True:
        packet_id = secrets.randbelow(MAX_PACKET_ID) + 1
        if not packet_id_used(session, physical_id, packet_id):
            return packet_id


def _settle(
    row: CommandRow,
    command: Command,
    radio: CommandRadio,
    epoch: UUID,
    now: datetime,
    *,
    cutoff: datetime,
    active: frozenset[int],
) -> Command:
    sent = command.dispatch
    if sent is None:
        return _close_unsendable(row, command, epoch, now)
    # The caller holds the physical radio, so another source's session has also ended. A
    # dispatch of this session that its owner does not know lost the result of its claim.
    if (
        row.epoch != epoch
        or row.source_id != radio.source_id
        or sent.generation < radio.generation
        or sent.packet_id not in active
    ):
        return settle_lost_dispatch(command, lost_generation=sent.generation, at=now)
    if cutoff >= sent.at + command.request.response_timeout:
        return close_response_period(command, cutoff)
    return command


def _control(state: RuntimeState, row: CommandControlRow | None) -> CommandControl:
    revision = 0
    if row is not None:
        revision = row.revision if row.epoch == state.epoch else row.revision + 1
    return CommandControl(state.transmissions_paused, revision, str(state.epoch))


def _scoped_key(operation: str, actor: str, request_key: str) -> str:
    if not 1 <= len(actor) <= MAX_AUDITED_NAME:
        raise CommandError("invalid_actor")
    return f"{operation}:{selection_fingerprint([actor, request_key])}"


class PostgresCommandRepository:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock

    def by_request(self, actor: str, request_key: str) -> Command | None:
        key = _scoped_key("command.submit", actor, request_key)
        with self._database.session() as session:
            row = session.scalar(select(CommandRow).where(CommandRow.request_key == key))
            return decode_command(row) if row is not None else None

    def sweep(self, limit: int = 100) -> int:
        return sweep_commands(self._database, self._clock, limit)

    def _audit(self, session: Session, actor: str, action: str, target: str, result: str) -> None:
        session.add(
            AuditRow(
                id=str(uuid7()),
                occurred_at=self._clock(),
                actor_id=actor,
                action=action,
                target_id=target,
                result=result,
            )
        )

    def control(self) -> CommandControl:
        # One snapshot, so that the pause and its revision belong together.
        with self._database.session("REPEATABLE READ") as session:
            state = session.get(RuntimeState, 1)
            if state is None:
                raise CommandError("runtime_state_unavailable", 503)
            return _control(state, session.get(CommandControlRow, 1))

    def set_paused(
        self, paused: bool, revision: int, actor: str, request_key: str, epoch: str
    ) -> CommandControl:
        """Change the pause. No dispatch commits after a pause has committed."""
        key = _scoped_key("command.pause", actor, request_key)
        fingerprint = selection_fingerprint([paused, revision, epoch])
        with self._database.session() as session:
            prior = lookup_request(
                session, key, fingerprint, expire=release_request, clock=self._clock
            )
            if prior is not None:
                return CommandControl(**prior)
            state = session.scalar(
                select(RuntimeState).where(RuntimeState.id == 1).with_for_update()
            )
            if state is None:
                raise CommandError("runtime_state_unavailable", 503)
            if str(state.epoch) != epoch:
                raise CommandError("command_restore_epoch", 409)
            # The runtime lock also serializes this row, including its first insertion.
            row = session.get(CommandControlRow, 1)
            current = _control(state, row)
            if revision != current.revision:
                raise CommandError("revision_conflict", 409)
            result = CommandControl(paused, current.revision + 1, str(state.epoch))
            state.transmissions_paused = paused
            if row is None:
                session.add(CommandControlRow(id=1, revision=result.revision, epoch=state.epoch))
            else:
                row.revision, row.epoch = result.revision, state.epoch
            action = "command.pause" if paused else "command.resume"
            self._audit(session, actor, action, "transmissions", "saved")
            remember_request(session, key, fingerprint, asdict(result), self._clock())
            return result

    def submit(
        self,
        request: CommandRequest,
        actor: str,
        request_key: str,
        epoch: str,
        *,
        live_channel: str | None = None,
    ) -> Command:
        """Queue one validated request, or return the command that its key already created."""
        if len(request.id) > MAX_AUDITED_NAME:
            raise CommandError("invalid_identifier")
        key = _scoped_key("command.submit", actor, request_key)
        fingerprint = request_fingerprint(request)
        with self._database.session() as session:
            lookup_request(session, key, fingerprint, expire=release_request, clock=self._clock)
            # The command remembers its key for as long as it exists. A late retry must not
            # transmit again just because the shared request row has expired.
            prior = session.scalar(select(CommandRow).where(CommandRow.request_key == key))
            if prior is not None:
                if prior.fingerprint != fingerprint:
                    raise SourceError("idempotency_conflict", 409)
                return decode_command(prior)
            state = _live_state(session, epoch)
            command = submit_command(
                session,
                state,
                request,
                self._clock,
                actor=actor,
                request_key=key,
                fingerprint=fingerprint,
                live_channel=live_channel,
            )
            self._audit(session, actor, "command.submit", request.id, "queued")
            remember_request(session, key, fingerprint, {"command_id": request.id}, self._clock())
            return command

    def get(self, command_id: str) -> Command:
        require_identifier(command_id)
        with self._database.session() as session:
            row = session.get(CommandRow, command_id)
            if row is None or row.operation in OWNER_OPERATIONS:
                raise CommandError("command_not_found", 404)
            return decode_command(row)

    def ended(self, command_ids: frozenset[str]) -> dict[str, tuple[CommandState, str | None]]:
        """Return the end of each named command that never had a dispatch."""
        with self._database.session() as session:
            rows = session.scalars(
                select(CommandRow).where(
                    CommandRow.id.in_(command_ids),
                    CommandRow.packet_id.is_(None),
                    CommandRow.operation.not_in(OWNER_OPERATIONS),
                )
            )
            commands = [decode_command(row) for row in rows]
        return {item.request.id: (item.state, item.reason) for item in commands if item.terminal}

    def page(
        self,
        source_id: str | None = None,
        after: str | None = None,
        limit: int = 50,
        node_id: str | None = None,
    ) -> CommandPage:
        """List commands from newest to oldest, starting below the command named by `after`."""
        require_range(limit, 1, MAX_COMMAND_PAGE, "invalid_page_limit")
        statement = (
            select(CommandRow)
            .where(CommandRow.operation.not_in(OWNER_OPERATIONS))
            .order_by(CommandRow.sequence.desc())
            .limit(limit + 1)
        )
        if source_id is not None:
            require_identifier(source_id)
            statement = statement.where(CommandRow.source_id == source_id)
        if after is not None:
            require_identifier(after)
        with self._database.session() as session:
            if node_id is not None:
                require_identifier(node_id)
                identity = session.get(NodeIdentityRow, node_id)
                if identity is None:
                    raise NodeNotFound(node_id)
                if identity.protocol != "meshtastic" or identity.native_id is None:
                    return CommandPage((), None)
                statement = statement.where(
                    CommandRow.network_id == identity.network_id,
                    CommandRow.target_id == f"!{identity.native_id:08x}",
                )
            if after is not None:
                position = session.scalar(
                    statement.with_only_columns(CommandRow.sequence).where(CommandRow.id == after)
                )
                if position is None:
                    raise CommandError("invalid_page_cursor")
                statement = statement.where(CommandRow.sequence < position)
            rows = list(session.scalars(statement))
            shown = rows[:limit]
            return CommandPage(
                tuple(decode_command(row) for row in shown),
                shown[-1].id if len(rows) > limit else None,
            )

    def cancel(
        self, command_id: str, actor: str, request_key: str, *, own_message: bool = False
    ) -> Command:
        """Cancel a command that still waits. A dispatched command cannot be recalled."""
        require_identifier(command_id)
        key = _scoped_key("command.cancel", actor, request_key)
        fingerprint = selection_fingerprint([command_id])
        with self._database.session() as session:
            prior = lookup_request(
                session, key, fingerprint, expire=release_request, clock=self._clock
            )
            if own_message:
                # Do not reveal whether an unrelated command exists.
                rows = _lock_commands(
                    session,
                    CommandRow.id == command_id,
                    CommandRow.actor_id == actor,
                    CommandRow.operation.in_(PERSONAL_TEXTS),
                )
                if not rows:
                    raise CommandError("permission_denied", 403)
                row = rows[0]
            else:
                row = _lock_command(session, command_id)
            command = decode_command(row)
            if prior is not None:
                return command
            now = self._clock()
            canceled = cancel(command, now)
            write_progress(row, canceled)
            self._audit(session, actor, "command.cancel", command_id, "canceled")
            remember_request(session, key, fingerprint, {"command_id": command_id}, now)
            return canceled

    def claim_next(
        self,
        radio: CommandRadio,
        epoch: str,
        *,
        channels: frozenset[int],
        mqtt_channels: frozenset[int],
        held: frozenset[str] = frozenset(),
    ) -> Command | None:
        """Commit the oldest due command as dispatched, and return it to be written once.

        Only the source process that holds the radio may call this. If this call raises, the
        caller must not write. If the write fails, the caller reports `fail_dispatch`.

        `channels` are the enabled channels of the verified session. A request on any other
        channel is refused. `mqtt_channels` are those whose MQTT path works at present. An
        MQTT-only request on another channel keeps waiting, because an outage can end. `held`
        names the app messages whose text the caller has, because storage never has it.
        """
        with self._database.session() as session:
            state = _live_state(session, epoch)
            require_radio(session, radio)
            pacing = _lock_radio(session, radio.physical_id)
            # Read the time after the locks, because another claim may have held them.
            now = self._clock()
            if owns_writer(session, radio.physical_id, state, now, local_only=True):
                return None
            rows = _lock_commands(
                session, CommandRow.source_id == radio.source_id, _WAITING, limit=MAX_PENDING
            )
            waiting = open_waiting(rows, state.epoch, now)
            if state.transmissions_paused or state.fixture_mode:
                return None
            sendable: Waiting = []
            for row, command in waiting:
                reason = (
                    _refusal(command.request, radio, channels)
                    or direct_refusal(session, command.request)
                    or missing_text(session, command.request, held)
                )
                if reason is None:
                    sendable.append((row, command))
                else:
                    write_progress(row, reject(command, reason, now))
            targets = _lock_targets(session, (command.request for _, command in sendable))
            claimed: Command | None = None
            gate = AutomationGate(session, radio, now)
            manual_due = [
                _send_time(row, command, pacing, targets, now)
                for row, command in sendable
                if row.rule_id is None and _path_works(command.request, mqtt_channels)
            ]
            # A manual command never waits behind automation, not even for one radio interval.
            reserved = any(at <= now + RADIO_INTERVAL for at in manual_due)
            sendable.sort(key=lambda item: (item[0].rule_id is not None, item[0].sequence))
            # A command that waits for its own limit does not hold back a later one that is due.
            for index, (row, command) in enumerate(sendable):
                request = command.request
                if (
                    not _path_works(request, mqtt_channels)
                    or _send_time(row, command, pacing, targets, now) > now
                ):
                    continue
                if row.rule_id is not None and (reserved or gate.held()):
                    continue
                client = request.client
                if client is not None and packet_id_used(
                    session, radio.physical_id, client.packet_id
                ):
                    write_progress(row, reject(command, "duplicate_packet_id", now))
                    del sendable[index]
                    break
                target = targets.get(request.target.native_id)
                text = take_text(session, request)
                claimed, sent = dispatch(
                    command,
                    radio=radio,
                    current_generation=radio.generation,
                    pacing=read_pacing(request, pacing, target),
                    packet_id=client.packet_id
                    if client is not None
                    else _unused_packet_id(session, radio.physical_id),
                    at=now,
                )
                write_progress(row, claimed)
                name_sent_packet(session, claimed)
                write_pacing(sent, pacing, target)
                if row.rule_id is not None and request.operation in REQUEST_KINDS:
                    announce(session)
                if text is not None:
                    # Only the process that writes the packet receives the text.
                    outgoing = claimed.request.with_text(text)
                    name = queued_channel(session, outgoing)
                    if name is not None and outgoing.message is not None:
                        outgoing = replace(
                            outgoing, message=replace(outgoing.message, channel_name=name)
                        )
                    claimed = replace(claimed, request=outgoing)
                del sendable[index]
                break
            # Show the others when they can go, now that the radio's times may have changed.
            for row, command in sendable:
                earliest = _paced_send(row, command.request, pacing, targets, now)
                if earliest > now and earliest != command.earliest_send_at:
                    write_progress(row, queue(command, earliest_send_at=earliest, at=now))
            return claimed

    def settle_lost(
        self, radio: CommandRadio, epoch: str, *, cutoff: datetime, active: frozenset[int]
    ) -> int:
        """End what this radio's earlier sessions left open, and return how many changed.

        Call it before the first claim of a session, and then regularly to end response
        periods. Results are final, so take `cutoff` first, then record all evidence that was
        already received, and then call this. A response period that ends after `cutoff` stays
        open, however long this call waits for its locks.

        `active` names the packets of this session that the caller tracks. Any other dispatch
        of the session is unknown, because the result of its claim never reached the caller.
        """
        with self._database.session() as session:
            state = _live_state(session, epoch)
            require_radio(session, radio)
            _lock_radio(session, radio.physical_id)
            now = self._clock()
            rows = _lock_commands(
                session,
                or_(
                    CommandRow.source_id == radio.source_id,
                    CommandRow.physical_id == radio.physical_id,
                ),
                _ACTIVE,
            )
            changed = 0
            for row in rows:
                command = decode_command(row)
                settled = _settle(
                    row, command, radio, state.epoch, now, cutoff=cutoff, active=active
                )
                if settled is not command:
                    write_progress(row, settled)
                    changed += 1
            return changed

    def end_session(self, radio: CommandRadio, epoch: str) -> int:
        """A closing source can settle only the dispatches owned by that exact generation."""
        with self._database.session() as session:
            state = _live_state(session, epoch)
            session.scalar(
                select(SourceConfigurationRow)
                .where(
                    SourceConfigurationRow.id == radio.source_id,
                )
                .with_for_update(read=True)
            )
            _lock_radio(session, radio.physical_id)
            rows = _lock_commands(
                session,
                CommandRow.source_id == radio.source_id,
                CommandRow.physical_id == radio.physical_id,
                CommandRow.dispatch_generation == radio.generation,
                CommandRow.state.in_([value.value for value in IN_FLIGHT_STATES]),
                limit=MAX_PENDING,
            )
            changed = 0
            for row in rows:
                if row.epoch != state.epoch:
                    continue
                command = decode_command(row)
                updated = settle_lost_dispatch(
                    command,
                    lost_generation=radio.generation,
                    at=max(self._clock(), command.changed_at),
                )
                if updated is not command:
                    write_progress(row, updated)
                    changed += 1
            return changed

    def fail_dispatch(self, command_id: str, radio: CommandRadio, epoch: str) -> Command:
        """Record that the write of a claimed command was interrupted or failed.

        The radio may have sent it, so the outcome is unknown and the pacing stays. A session
        that has since been replaced may still report its own dispatch, and no other.
        """
        require_identifier(command_id)
        with self._database.session() as session:
            state = _live_state(session, epoch)
            row = _lock_command(session, command_id)
            command = decode_command(row)
            sent, chosen = command.dispatch, command.request.radio
            if sent is None:
                raise CommandError("command_not_dispatched", 409)
            if row.epoch != state.epoch or (
                radio.source_id,
                radio.network_id,
                radio.physical_id,
                radio.generation,
            ) != (chosen.source_id, chosen.network_id, chosen.physical_id, sent.generation):
                raise CommandError("source_ownership_lost", 409)
            settled = settle_lost_dispatch(
                command, lost_generation=radio.generation, at=self._clock()
            )
            if settled is not command:
                write_progress(row, settled)
            return settled

    def add_evidence(self, command_id: str, evidence: CommandEvidence, epoch: str) -> Command:
        """Apply one observation, or return the command unchanged when it does not match.

        Only the runtime may call this, with evidence from a session that it owns. No API
        caller can supply evidence.
        """
        require_identifier(command_id)
        with self._database.session() as session:
            state = _live_state(session, epoch)
            _require_evidence_source(session, evidence)
            # The physical identity never changes, so this read needs no lock.
            physical_id = session.scalar(
                select(CommandRow.physical_id).where(CommandRow.id == command_id)
            )
            if physical_id is None:
                raise CommandError("command_not_found", 404)
            # Only a routing error can restart the pacing.
            pacing = (
                _lock_radio(session, physical_id)
                if evidence.kind is EvidenceKind.ROUTING_ERROR
                else None
            )
            row = _lock_command(session, command_id)
            command = decode_command(row)
            if row.epoch != state.epoch or len(command.evidence) >= MAX_STORED_EVIDENCE:
                return command
            result = record_evidence(command, evidence)
            if result.refusal is not None:
                return command
            updated = result.command
            write_progress(row, updated)
            if pacing is not None and updated.rate_limited:
                request = updated.request
                target = _lock_targets(session, (request,)).get(request.target.native_id)
                # The later time is the longer wait if the evidence was recorded late.
                at = max(self._clock(), evidence.observed_at)
                times = record_send(read_pacing(request, pacing, target), request.operation, at)
                write_pacing(times, pacing, target)
                if updated.reason == "duty_cycle_limit":
                    held = at + DUTY_CYCLE_HOLD
                    if pacing.held_until is None or pacing.held_until < held:
                        pacing.held_until = held
            return updated
