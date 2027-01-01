"""Explicit conversion between command values and their rows.

Every stored value passes through the domain constructors again when it is read, so a row
that claims an impossible state cannot become a command.
"""

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from bunnyui.domain.command_pacing import Pacing
from bunnyui.domain.command_routing import (
    MESSAGES,
    ChannelMessage,
    ClientPacket,
    CommandError,
    CommandRadio,
    CommandRequest,
    CommandTarget,
    Operation,
    TelemetryKind,
)
from bunnyui.domain.commands import (
    Command,
    CommandAnswer,
    CommandEvidence,
    CommandState,
    Dispatch,
    EvidenceKind,
)
from bunnyui.domain.ingestion import NeighborEntry, RouteReport, TelemetryValue
from bunnyui.domain.observations import Protocol
from bunnyui.storage.command_tables import (
    CommandRadioPacingRow,
    CommandRow,
    CommandTargetPacingRow,
    CommandTextRow,
)
from bunnyui.storage.message_ingestion import announce_messages
from sqlalchemy import delete
from sqlalchemy.orm import object_session

REQUEST_VERSION = 1
MAX_STORED_EVIDENCE = 64


def _utc(value: datetime | None) -> datetime | None:
    return value.astimezone(UTC) if value is not None else None


def _flag(value: object) -> bool:
    # The domain types do not check booleans, and any stored text would read as true.
    if not isinstance(value, bool):
        raise TypeError("a stored flag must be a boolean")
    return value


def _client(data: dict[str, Any] | None) -> ClientPacket | None:
    if data is None:
        return None
    return ClientPacket(
        endpoint_id=data["endpoint_id"],
        packet_id=data["packet_id"],
        want_ack=_flag(data["want_ack"]),
        pki_encrypted=_flag(data["pki_encrypted"]),
        target_key=data["target_key"],
    )


def encode_request(request: CommandRequest) -> dict[str, Any]:
    radio, target = request.radio, request.target
    return {
        "version": REQUEST_VERSION,
        "id": request.id,
        "operation": request.operation.value,
        "radio": {
            "source_id": radio.source_id,
            "network_id": radio.network_id,
            "protocol": radio.protocol.value,
            "physical_id": radio.physical_id,
            "generation": radio.generation,
            "configured_hop_limit": radio.configured_hop_limit,
            "selected_for_mqtt": radio.selected_for_mqtt,
        },
        "target": {
            "network_id": target.network_id,
            "protocol": target.protocol.value,
            "native_id": target.native_id,
            "mqtt_only": target.mqtt_only,
            "broadcast": target.broadcast,
        },
        "created_at": request.created_at.isoformat(),
        "expires_at": request.expires_at.isoformat(),
        "response_timeout_seconds": request.response_timeout_seconds,
        "channel_index": request.channel_index,
        "hop_limit": request.hop_limit,
        "observer_source_ids": list(request.observer_source_ids),
        # The text of a channel message has its own table, and never enters a command row.
        "message": {
            "reply_to": request.message.reply_to,
            "tapback": request.message.tapback,
            "target_key": request.message.target_key,
            **(
                {"channel_name": request.message.channel_name}
                if request.message.channel_name is not None
                else {}
            ),
        }
        if request.message
        else None,
        "client": asdict(request.client) if request.client else None,
        "telemetry": request.telemetry.value,
    }


def decode_request(data: dict[str, Any]) -> CommandRequest:
    if data["version"] != REQUEST_VERSION:
        raise ValueError("unsupported stored command version")
    radio, target = data["radio"], data["target"]
    # Commands from before channel messages have neither of these fields.
    message = data.get("message")
    return CommandRequest(
        id=data["id"],
        operation=Operation(data["operation"]),
        radio=CommandRadio(
            source_id=radio["source_id"],
            network_id=radio["network_id"],
            protocol=Protocol(radio["protocol"]),
            physical_id=radio["physical_id"],
            generation=radio["generation"],
            configured_hop_limit=radio["configured_hop_limit"],
            selected_for_mqtt=_flag(radio["selected_for_mqtt"]),
        ),
        target=CommandTarget(
            network_id=target["network_id"],
            protocol=Protocol(target["protocol"]),
            native_id=target["native_id"],
            mqtt_only=_flag(target["mqtt_only"]),
            broadcast=_flag(target.get("broadcast", False)),
        ),
        created_at=datetime.fromisoformat(data["created_at"]),
        expires_at=datetime.fromisoformat(data["expires_at"]),
        response_timeout_seconds=data["response_timeout_seconds"],
        channel_index=data["channel_index"],
        hop_limit=data["hop_limit"],
        observer_source_ids=tuple(data["observer_source_ids"]),
        message=ChannelMessage(
            message["reply_to"],
            tapback=_flag(message.get("tapback", False)),
            target_key=message.get("target_key"),
            channel_name=message.get("channel_name"),
        )
        if message is not None
        else None,
        client=_client(data.get("client")),
        telemetry=TelemetryKind(data.get("telemetry", TelemetryKind.DEVICE)),
    )


def encode_evidence(evidence: CommandEvidence) -> dict[str, Any]:
    return {
        "kind": evidence.kind.value,
        "source_id": evidence.source_id,
        "generation": evidence.generation,
        "network_id": evidence.network_id,
        "request_packet_id": evidence.request_packet_id,
        "origin_id": evidence.origin_id,
        "destination_id": evidence.destination_id,
        "observed_at": evidence.observed_at.isoformat(),
        "ingest_class": evidence.ingest_class,
        "gateway_id": evidence.gateway_id,
        "via_mqtt": evidence.via_mqtt,
        "packet_type": evidence.packet_type,
        "payload_decoded": evidence.payload_decoded,
        "error_code": evidence.error_code,
        "receipt_id": evidence.receipt_id,
        "authenticity": evidence.authenticity,
        "traceroute": asdict(evidence.traceroute) if evidence.traceroute is not None else None,
        "answer": _encode_answer(evidence.answer) if evidence.answer is not None else None,
    }


def _encode_answer(answer: CommandAnswer) -> dict[str, Any]:
    return {
        "name": answer.name,
        "has_position": answer.has_position,
        "telemetry": [asdict(value) for value in answer.telemetry],
        "neighbors": [
            {"native_id": entry.native_id, "snr_db": entry.snr_db} for entry in answer.neighbors
        ],
    }


def _decode_answer(data: dict[str, Any] | None) -> CommandAnswer | None:
    if data is None:
        return None
    return CommandAnswer(
        name=data["name"],
        has_position=_flag(data["has_position"]),
        telemetry=tuple(TelemetryValue(**value) for value in data["telemetry"]),
        neighbors=tuple(NeighborEntry(**entry) for entry in data["neighbors"]),
    )


def decode_evidence(data: dict[str, Any]) -> CommandEvidence:
    route = data.get("traceroute")
    traceroute = None
    if route is not None:
        traceroute = RouteReport(
            forward=tuple(route["forward"]),
            forward_snr_db=tuple(route["forward_snr_db"]),
            reverse=tuple(route["reverse"]),
            reverse_snr_db=tuple(route["reverse_snr_db"]),
            request_id=route["request_id"],
            # Records from before these values never had them.
            forward_mqtt=tuple(route.get("forward_mqtt", ())),
            reverse_mqtt=tuple(route.get("reverse_mqtt", ())),
        )
    return CommandEvidence(
        kind=EvidenceKind(data["kind"]),
        source_id=data["source_id"],
        generation=data["generation"],
        network_id=data["network_id"],
        request_packet_id=data["request_packet_id"],
        origin_id=data["origin_id"],
        destination_id=data["destination_id"],
        observed_at=datetime.fromisoformat(data["observed_at"]),
        ingest_class=data["ingest_class"],
        gateway_id=data["gateway_id"],
        via_mqtt=_flag(data["via_mqtt"]),
        packet_type=data["packet_type"],
        payload_decoded=_flag(data["payload_decoded"]),
        error_code=data["error_code"],
        receipt_id=data["receipt_id"],
        authenticity=data.get("authenticity", "unverified"),
        traceroute=traceroute,
        # Replies from before this value never had one.
        answer=_decode_answer(data.get("answer")),
    )


def _decode_dispatch(row: CommandRow) -> Dispatch | None:
    packet_id, generation = row.packet_id, row.dispatch_generation
    hop_limit, at = row.dispatch_hop_limit, _utc(row.dispatched_at)
    if packet_id is None and generation is None and hop_limit is None and at is None:
        return None
    if packet_id is None or generation is None or hop_limit is None or at is None:
        raise ValueError("a stored dispatch is incomplete")
    return Dispatch(packet_id, generation, hop_limit, at)


def decode_command(row: CommandRow) -> Command:
    """Rebuild one command, or refuse a row that its evidence and columns do not support."""
    try:
        request = decode_request(row.request)
        if (
            row.id,
            row.source_id,
            row.network_id,
            row.physical_id,
            row.target_id,
            row.operation,
        ) != (
            request.id,
            request.radio.source_id,
            request.radio.network_id,
            request.radio.physical_id,
            request.target.native_id,
            request.operation.value,
        ):
            raise ValueError("a stored command does not match its columns")
        if len(row.evidence) > MAX_STORED_EVIDENCE:
            raise ValueError("a stored command has too much evidence")
        return Command(
            request=request,
            state=CommandState(row.state),
            changed_at=row.changed_at.astimezone(UTC),
            earliest_send_at=_utc(row.earliest_send_at),
            dispatch=_decode_dispatch(row),
            evidence=tuple(decode_evidence(item) for item in row.evidence),
            reason=row.reason,
        )
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise CommandError("stored_command_invalid", 500) from error


def write_progress(row: CommandRow, command: Command) -> None:
    """Store what can change. The request and its columns never do."""
    sent = command.dispatch
    if command.request.operation in MESSAGES:
        session = object_session(row)
        if session is not None:
            # A dispatch already took the body. Every other end must discard it here.
            if (
                row.state != command.state.value
                and command.terminal
                and sent is None
                and command.request.client is None
            ):
                session.execute(delete(CommandTextRow).where(CommandTextRow.command_id == row.id))
            if (row.state, _utc(row.earliest_send_at), len(row.evidence or ())) != (
                command.state.value,
                command.earliest_send_at,
                len(command.evidence),
            ):
                announce_messages(session)
    row.state = command.state.value
    row.changed_at = command.changed_at
    row.earliest_send_at = command.earliest_send_at
    row.reason = command.reason
    row.packet_id = sent.packet_id if sent is not None else None
    row.dispatch_generation = sent.generation if sent is not None else None
    row.dispatch_hop_limit = sent.hop_limit if sent is not None else None
    row.dispatched_at = sent.at if sent is not None else None
    row.evidence = [encode_evidence(item) for item in command.evidence]


def new_command_row(
    command: Command,
    *,
    actor: str,
    epoch: UUID,
    request_key: str,
    fingerprint: str,
    rule_id: str | None = None,
) -> CommandRow:
    request = command.request
    row = CommandRow(
        id=request.id,
        epoch=epoch,
        request_key=request_key,
        fingerprint=fingerprint,
        actor_id=actor,
        source_id=request.radio.source_id,
        network_id=request.radio.network_id,
        physical_id=request.radio.physical_id,
        target_id=request.target.native_id,
        operation=request.operation.value,
        request=encode_request(request),
        rule_id=rule_id,
    )
    write_progress(row, command)
    return row


def read_pacing(
    request: CommandRequest,
    radio: CommandRadioPacingRow,
    target: CommandTargetPacingRow | None,
) -> Pacing:
    return Pacing(
        physical_id=radio.physical_id,
        network_id=request.target.network_id,
        target_id=request.target.native_id,
        last_send_at=_utc(radio.last_send_at),
        last_traceroute_at=_utc(radio.last_traceroute_at),
        last_neighbor_request_at=_utc(target.last_neighbor_request_at) if target else None,
    )


def write_pacing(
    pacing: Pacing, radio: CommandRadioPacingRow, target: CommandTargetPacingRow | None
) -> None:
    radio.last_send_at = pacing.last_send_at
    radio.last_traceroute_at = pacing.last_traceroute_at
    if target is not None:
        target.last_neighbor_request_at = pacing.last_neighbor_request_at
    elif pacing.last_neighbor_request_at is not None:
        raise RuntimeError("the target's pacing row was not locked")
