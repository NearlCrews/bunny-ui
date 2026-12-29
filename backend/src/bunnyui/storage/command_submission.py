"""Add one validated command to the durable queue, inside the caller's transaction.

The command API and the rule engine both submit here, so automation cannot skip a check
that a manual request passes. `commands` documents the lock order.
"""

from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from uuid import UUID

from bunnyui.domain.command_pacing import next_send
from bunnyui.domain.command_routing import CommandError, CommandRadio, CommandRequest, Operation
from bunnyui.domain.commands import Command, accept, queue
from bunnyui.domain.pages import selection_fingerprint
from bunnyui.domain.rule_limits import MAX_WAITING_AUTOMATED
from bunnyui.domain.sources import mesh_node_id, node_number
from bunnyui.storage.command_codec import (
    decode_command,
    new_command_row,
    read_pacing,
    write_progress,
)
from bunnyui.storage.command_tables import (
    CommandRadioPacingRow,
    CommandRow,
    CommandTargetPacingRow,
    CommandTextRow,
)
from bunnyui.storage.command_transactions import (
    WAITING_COMMANDS,
    close_unsendable,
    lock_commands,
    lock_radio,
)
from bunnyui.storage.message_sending import add_sent_message
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.source_tables import (
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceGenerationRow,
)
from bunnyui.storage.virtual_node_tables import VirtualNodeRow
from sqlalchemy import select
from sqlalchemy.orm import Session

MAX_PENDING = 100
# One endpoint cannot fill the queue that every caller of the radio shares.
MAX_WAITING_CLIENT = 20

type Waiting = list[tuple[CommandRow, Command]]


def require_radio(session: Session, radio: CommandRadio) -> None:
    """Hold the source, and check that it is this physical radio's present session."""
    source = session.execute(
        select(
            SourceConfigurationRow.kind,
            SourceConfigurationRow.network_id,
            SourceConfigurationRow.generation,
            SourceConfigurationRow.settings,
            SourceConfigurationRow.revision,
        )
        .where(SourceConfigurationRow.id == radio.source_id)
        .with_for_update(read=True)
    ).one_or_none()
    if source is None:
        raise CommandError("source_not_found", 404)
    # An MQTT source only observes, whatever its broker would accept.
    if source.kind != "direct":
        raise CommandError("source_not_command_radio", 409)
    if not source.settings["enabled"]:
        raise CommandError("source_disabled", 409)
    expected = str(source.settings["expected_node_id"]).lower()
    if (source.network_id, expected) != (radio.network_id, radio.physical_id):
        raise CommandError("radio_identity_mismatch", 409)
    if source.generation != radio.generation:
        raise CommandError("source_ownership_lost", 409)
    generation = session.get(SourceGenerationRow, (radio.source_id, radio.generation))
    if (
        generation is None
        or generation.revision != source.revision
        or generation.network_id != source.network_id
    ):
        raise CommandError("source_ownership_lost", 409)
    if radio.selected_for_mqtt and source.settings.get("mqtt_command_radio") is not True:
        raise CommandError("no_command_radio_selected", 409)


def direct_refusal(session: Session, request: CommandRequest) -> str | None:
    """Hold the recipient identity until commit, including against an operator pin."""
    if request.operation is not Operation.DIRECT_TEXT:
        return None
    target, message = request.target, request.message
    assert message is not None
    node = session.execute(
        select(NodeIdentityRow.identity_state, NodeIdentityRow.public_key)
        .where(NodeIdentityRow.id == mesh_node_id(target.network_id, node_number(target.native_id)))
        .with_for_update(read=True)
    ).one_or_none()
    if node is None:
        return "command_target_not_found"
    if node.identity_state == "conflicted":
        return "identity_conflict"
    # Apps can rely on the key in their physical radio. Web messages always pin one.
    key = request.client.target_key if request.client is not None else message.target_key
    if node.public_key is None:
        return "direct_key_unknown" if request.client is None else None
    if key is not None and bytes.fromhex(key) != node.public_key:
        return "identity_conflict"
    return None


def require_known_nodes(session: Session, request: CommandRequest) -> None:
    target = request.target
    # A channel message is for every node on the channel, so it has no node to look up.
    known = target.broadcast or session.scalar(
        select(NodeIdentityRow.id)
        .where(
            NodeIdentityRow.network_id == target.network_id,
            NodeIdentityRow.protocol == target.protocol.value,
            NodeIdentityRow.native_id == node_number(target.native_id),
        )
        .limit(1)
    )
    if not known:
        raise CommandError("command_target_not_found", 404)
    observers = set(request.observer_source_ids)
    if observers:
        subscribed = session.scalars(
            select(SourceConfigurationRow.id).where(
                SourceConfigurationRow.id.in_(sorted(observers)),
                SourceConfigurationRow.kind == "mqtt",
                SourceConfigurationRow.network_id == target.network_id,
            )
        )
        if set(subscribed) != observers:
            raise CommandError("invalid_observer_source", 409)


def open_waiting(rows: list[CommandRow], epoch: UUID, now: datetime) -> Waiting:
    waiting: Waiting = []
    for row in rows:
        command = decode_command(row)
        kept = close_unsendable(row, command, epoch, now)
        if kept is command:
            waiting.append((row, command))
        else:
            write_progress(row, kept)
    return waiting


def earliest_send(
    request: CommandRequest,
    radio: CommandRadioPacingRow,
    target: CommandTargetPacingRow | None,
    now: datetime,
) -> datetime:
    earliest = next_send(read_pacing(request, radio, target), request.operation, now).earliest_at
    if radio.held_until is None:
        return earliest
    return max(earliest, radio.held_until.astimezone(UTC))


def request_fingerprint(request: CommandRequest) -> str:
    """Describe the caller's intent, without values that the service derives.

    A retry can meet another session, hop limit, set of observers, or view of the target.
    None of these is a different request.
    """
    target, message = request.target, request.message
    return selection_fingerprint(
        [
            request.radio.source_id,
            [target.network_id, target.protocol.value, target.native_id],
            request.operation.value,
            request.channel_index,
            request.hop_limit,
            (request.expires_at - request.created_at).total_seconds(),
            request.response_timeout_seconds,
            # Not the text itself, because a digest of a short text would reveal it.
            *([message.reply_to, message.tapback] if message is not None else []),
            *([asdict(request.client), request.telemetry.value] if request.client else []),
        ]
    )


def submit_command(
    session: Session,
    state: RuntimeState,
    request: CommandRequest,
    clock: Callable[[], datetime],
    *,
    actor: str,
    request_key: str,
    fingerprint: str,
    rule_id: str | None = None,
    live_channel: str | None = None,
) -> Command:
    """Check one request against the present installation, and queue it.

    `state` must come from `live_state`, which holds the epoch and the pause.
    """
    if state.fixture_mode:
        raise CommandError("fixture_source_active", 409)
    if state.transmissions_paused:
        raise CommandError("transmissions_paused", 409)
    require_radio(session, request.radio)
    radio = lock_radio(session, request.radio.physical_id)
    require_known_nodes(session, request)
    if reason := direct_refusal(session, request):
        raise CommandError(reason, 409)
    # Read the time after the locks, because another claim may have held them.
    now = clock()
    if now >= request.expires_at:
        raise CommandError("command_expired", 409)
    if session.get(CommandRow, request.id) is not None:
        raise CommandError("command_id_conflict", 409)
    rows = lock_commands(
        session, CommandRow.physical_id == request.radio.physical_id, WAITING_COMMANDS
    )
    waiting = open_waiting(rows, state.epoch, now)
    if len(waiting) >= MAX_PENDING:
        raise CommandError("command_queue_full", 409)
    if request.client is not None:
        require_unused_packet(session, request, [command for _, command in waiting])
    if rule_id is not None and (
        sum(row.rule_id is not None for row, _ in waiting) >= MAX_WAITING_AUTOMATED
    ):
        raise CommandError("automation_queue_full", 409)
    # Only a forecast, so this does not lock the target. A claim checks it again.
    target = (
        session.get(CommandTargetPacingRow, request.target.native_id)
        if request.operation is Operation.REQUEST_NEIGHBOR_INFO
        else None
    )
    earliest = earliest_send(request, radio, target, now)
    command = queue(accept(request.with_text(None)), earliest_send_at=earliest, at=now)
    session.add(
        new_command_row(
            command,
            actor=actor,
            epoch=state.epoch,
            request_key=request_key,
            fingerprint=fingerprint,
            rule_id=rule_id,
        )
    )
    add_sent_message(session, request, now, rule=rule_id is not None, live_channel=live_channel)
    # The queue never needs the text of an app, whose process holds the original.
    if request.message is not None and request.client is None:
        if request.message.text is None:
            raise CommandError("message_text_unavailable", 409)
        session.add(CommandTextRow(command_id=request.id, body=request.message.text))
    return command


def packet_id_used(session: Session, physical_id: str, packet_id: int) -> bool:
    return (
        session.scalar(
            select(CommandRow.id).where(
                CommandRow.physical_id == physical_id, CommandRow.packet_id == packet_id
            )
        )
        is not None
    )


def require_unused_packet(
    session: Session, request: CommandRequest, waiting: list[Command]
) -> None:
    """Refuse a packet that this radio already sent, or that waits. An app can repeat itself."""
    client = request.client
    assert client is not None
    if any(
        item.request.client is not None and item.request.client.packet_id == client.packet_id
        for item in waiting
    ) or packet_id_used(session, request.radio.physical_id, client.packet_id):
        raise CommandError("duplicate_packet_id", 409)
    held = sum(
        item.request.client is not None and item.request.client.endpoint_id == client.endpoint_id
        for item in waiting
    )
    if held >= MAX_WAITING_CLIENT:
        raise CommandError("client_queue_full", 429)


def missing_text(session: Session, request: CommandRequest, held: frozenset[str]) -> str | None:
    """Refuse a request whose content no longer exists. `held` names those in memory.

    An app that lost its session or its radio cannot expect a request to go out later, so
    the source process must still hold the original of each one.
    """
    if request.client is not None:
        if request.id not in held:
            return "client_request_unavailable"
        endpoint = session.get(VirtualNodeRow, request.client.endpoint_id)
        # An operator who turned the endpoint off, or limited it, expects nothing else from it.
        if (
            endpoint is None
            or not endpoint.enabled
            or endpoint.source_id != request.radio.source_id
        ):
            return "virtual_node_disabled"
        if not endpoint.can_send:
            return "app_sending_off"
        if endpoint.target_node_id not in {None, request.target.native_id}:
            return "other_target"
        return None
    if request.message is None or session.get(CommandTextRow, request.id) is not None:
        return None
    return "message_text_unavailable"


def take_text(session: Session, request: CommandRequest) -> str | None:
    """Return the text of a channel message once, and delete it in the same transaction."""
    row = session.get(CommandTextRow, request.id) if request.message is not None else None
    if row is None:
        return None
    session.delete(row)
    return row.body
