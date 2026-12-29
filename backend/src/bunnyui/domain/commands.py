"""The lifecycle of one command and the evidence that can move it.

A repository stores these values and commits each result before acting on it. It commits a
dispatch, together with its pacing, before any byte reaches a radio. No function here
returns a dispatched command to the queue.
"""

import re
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from bunnyui.domain.command_pacing import Pacing, PacingRefused, next_send, record_send
from bunnyui.domain.command_routing import (
    BROADCAST_ID,
    MAX_GENERATION,
    MAX_HOP_LIMIT,
    CommandError,
    CommandRadio,
    CommandRequest,
    Operation,
    native_identity,
    require_identifier,
    require_range,
    require_time,
)
from bunnyui.domain.ingestion import NeighborEntry, RouteReport, TelemetryValue
from bunnyui.domain.observations import Protocol

MAX_PACKET_ID = 0xFFFFFFFF


class CommandState(StrEnum):
    ACCEPTED = "accepted"
    QUEUED = "queued"
    DISPATCHED = "dispatched"
    BROKER_ACCEPTED = "broker_accepted"
    GATEWAY_HANDLED = "gateway_handled"
    TRANSMITTED = "transmitted"
    COMPLETED = "completed"
    # The response period ended. This says nothing about the health of a link.
    NO_RESPONSE = "no_response"
    REJECTED = "rejected"
    OUTCOME_UNKNOWN = "outcome_unknown"
    EXPIRED = "expired"
    CANCELED = "canceled"


WAITING_STATES = frozenset({CommandState.ACCEPTED, CommandState.QUEUED})
# The order of the contract. A later stage does not imply an earlier one, so the evidence
# list stays the record of which stages were observed.
_IN_FLIGHT_ORDER = (
    CommandState.DISPATCHED,
    CommandState.BROKER_ACCEPTED,
    CommandState.GATEWAY_HANDLED,
    CommandState.TRANSMITTED,
)
IN_FLIGHT_STATES = frozenset(_IN_FLIGHT_ORDER)
TERMINAL_STATES = frozenset(CommandState) - WAITING_STATES - IN_FLIGHT_STATES

# The packet type that answers each request, as the decoder names it. Nothing answers a
# channel message, so it can never complete.
_REPLY_TYPES: dict[Operation, str] = {
    Operation.TRACEROUTE: "traceroute",
    Operation.REQUEST_NODE_INFO: "nodeinfo",
    Operation.REQUEST_POSITION: "position",
    Operation.REQUEST_TELEMETRY: "telemetry",
    Operation.REQUEST_NEIGHBOR_INFO: "neighborinfo",
}
_RATE_ERRORS = frozenset({"rate_limit_exceeded", "duty_cycle_limit"})
# The radio stopped waiting for an acknowledgment. A reply can still arrive.
_INCONCLUSIVE_ERRORS = frozenset({"max_retransmit", "timeout"})


class EvidenceKind(StrEnum):
    """What was observed. The stage it supports is derived, never supplied by a caller."""

    # The broker acknowledged the publication that the radio's own proxy made.
    BROKER_ACK = "broker_ack"
    # A subscription returned the outgoing packet, uplinked by the named gateway.
    BROKER_COPY = "broker_copy"
    # The radio reported the transmission. Entering the radio's own queue is not enough.
    TRANSMIT_REPORT = "transmit_report"
    ROUTING_ACK = "routing_ack"
    ROUTING_ERROR = "routing_error"
    REPLY = "reply"


_OUTGOING = frozenset(
    {EvidenceKind.BROKER_ACK, EvidenceKind.BROKER_COPY, EvidenceKind.TRANSMIT_REPORT}
)


@dataclass(frozen=True)
class CommandAnswer:
    """What a reply said, for the person who asked. A route has its own report.

    A position says only that it came. The coordinates stay with the positions of the
    radio, which have their own retention.
    """

    name: str | None = None
    has_position: bool = False
    telemetry: tuple[TelemetryValue, ...] = ()
    neighbors: tuple[NeighborEntry, ...] = ()


@dataclass(frozen=True)
class CommandEvidence:
    """One observation that may describe a command.

    The origin and destination are those of the observed packet. `request_packet_id` is
    the ID of the outgoing packet: its own ID on a copy, or the request ID on a reply. A
    match correlates a packet with a command. It does not prove who sent the packet, so
    keep the authenticity class of the observation that `receipt_id` names.
    """

    kind: EvidenceKind
    source_id: str
    generation: int
    network_id: str
    request_packet_id: int
    origin_id: str
    destination_id: str
    observed_at: datetime
    ingest_class: str
    # The uplinking gateway, and whether it received the packet from MQTT. Copies only.
    gateway_id: str | None = None
    via_mqtt: bool = False
    # The packet type, and whether its payload could be read. Replies only. A failed
    # decode keeps its type, but it answers nothing.
    packet_type: str | None = None
    payload_decoded: bool = False
    # The lowercase routing error name. Routing errors only.
    error_code: str | None = None
    receipt_id: str | None = None
    authenticity: str = "unverified"
    traceroute: RouteReport | None = None
    # Unset for a route, and for replies from before BunnyUI kept what they said.
    answer: CommandAnswer | None = None

    def __post_init__(self) -> None:
        require_identifier(self.source_id)
        require_identifier(self.network_id)
        require_range(self.generation, 1, MAX_GENERATION, "invalid_source_generation")
        require_range(self.request_packet_id, 1, MAX_PACKET_ID, "invalid_packet_id")
        require_time(self.observed_at)
        if self.authenticity not in {
            "public_key_verified",
            "channel_encrypted",
            "plaintext",
            "broker_reported",
            "unverified",
        }:
            raise CommandError("invalid_evidence_authenticity")
        if self.traceroute is not None and (
            type(self.traceroute) is not RouteReport
            or self.kind is not EvidenceKind.REPLY
            or self.packet_type != "traceroute"
        ):
            raise CommandError("invalid_traceroute_result")
        if self.answer is not None and (
            type(self.answer) is not CommandAnswer
            or self.kind is not EvidenceKind.REPLY
            or self.packet_type == "traceroute"
        ):
            raise CommandError("invalid_command_answer")
        # Only Meshtastic commands can be dispatched, so only its identities correlate.
        for name in ("origin_id", "destination_id", "gateway_id"):
            value: str | None = getattr(self, name)
            # Only a copy or report of an outgoing channel message names every node.
            if value == BROADCAST_ID and name == "destination_id" and self.kind in _OUTGOING:
                continue
            if value is not None:
                object.__setattr__(self, name, native_identity(Protocol.MESHTASTIC, value))
        for detail, kind in (
            (self.gateway_id, EvidenceKind.BROKER_COPY),
            (self.packet_type, EvidenceKind.REPLY),
            (self.error_code, EvidenceKind.ROUTING_ERROR),
        ):
            if (detail is not None) != (self.kind is kind):
                raise CommandError("invalid_evidence_fields")
        # The protocol's error "none" is an acknowledgment, not an error.
        if self.error_code is not None and (
            self.error_code == "none" or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", self.error_code)
        ):
            raise CommandError("invalid_error_code")
        if self.receipt_id is not None:
            require_identifier(self.receipt_id)


class EvidenceRefusal(StrEnum):
    """Why an observation did not change a command."""

    NOT_DISPATCHED = "not_dispatched"
    TERMINAL = "terminal"
    DUPLICATE = "duplicate"
    NOT_LIVE = "not_live"
    OUTSIDE_RESPONSE_PERIOD = "outside_response_period"
    WRONG_NETWORK = "wrong_network"
    WRONG_SOURCE = "wrong_source"
    WRONG_GENERATION = "wrong_generation"
    WRONG_REQUEST = "wrong_request"
    WRONG_NODES = "wrong_nodes"
    WRONG_REPLY_TYPE = "wrong_reply_type"
    UNREADABLE_REPLY = "unreadable_reply"


@dataclass(frozen=True)
class Dispatch:
    """The durable record of a handoff, committed before the radio is written to."""

    packet_id: int
    generation: int
    hop_limit: int
    at: datetime

    def __post_init__(self) -> None:
        require_range(self.packet_id, 1, MAX_PACKET_ID, "invalid_packet_id")
        require_range(self.generation, 1, MAX_GENERATION, "invalid_source_generation")
        require_range(self.hop_limit, 0, MAX_HOP_LIMIT, "invalid_hop_limit")
        require_time(self.at)


def _mismatch(
    request: CommandRequest, sent: Dispatch, evidence: CommandEvidence
) -> EvidenceRefusal | None:
    """Check that an observation belongs to exactly this dispatched packet."""
    radio, kind = request.radio, evidence.kind
    if evidence.ingest_class != "live":
        return EvidenceRefusal.NOT_LIVE
    if evidence.network_id != radio.network_id:
        return EvidenceRefusal.WRONG_NETWORK
    if evidence.source_id == radio.source_id:
        if evidence.generation != sent.generation:
            return EvidenceRefusal.WRONG_GENERATION
    elif (
        kind is not EvidenceKind.BROKER_COPY
        or evidence.source_id not in request.observer_source_ids
    ):
        # Another source has its own generations. It can only report a copy.
        return EvidenceRefusal.WRONG_SOURCE
    if evidence.request_packet_id != sent.packet_id:
        return EvidenceRefusal.WRONG_REQUEST
    if not sent.at <= evidence.observed_at < sent.at + request.response_timeout:
        return EvidenceRefusal.OUTSIDE_RESPONSE_PERIOD
    sender, target = radio.physical_id, request.target.native_id
    nodes = (evidence.origin_id, evidence.destination_id)
    if kind in _OUTGOING:
        expected = {(sender, target)}
    elif kind is EvidenceKind.REPLY:
        expected = {(target, sender)}
    else:
        # The radio reports its own acknowledgments and errors as packets to itself.
        expected = {(target, sender), (sender, sender)}
    if nodes not in expected:
        return EvidenceRefusal.WRONG_NODES
    if kind is EvidenceKind.REPLY:
        if evidence.packet_type != _REPLY_TYPES.get(request.operation):
            return EvidenceRefusal.WRONG_REPLY_TYPE
        if not evidence.payload_decoded:
            return EvidenceRefusal.UNREADABLE_REPLY
    return None


def _stage(request: CommandRequest, evidence: CommandEvidence) -> CommandState | None:
    """Return the only stage that matching evidence supports, or None for a note."""
    sender = request.radio.physical_id
    match evidence.kind:
        case EvidenceKind.BROKER_ACK:
            return CommandState.BROKER_ACCEPTED
        case EvidenceKind.BROKER_COPY:
            # A copy from the radio itself, or one that came from MQTT, proves no reception.
            heard = evidence.gateway_id != sender and not evidence.via_mqtt
            return CommandState.GATEWAY_HANDLED if heard else CommandState.BROKER_ACCEPTED
        case EvidenceKind.TRANSMIT_REPORT:
            return CommandState.TRANSMITTED
        case EvidenceKind.ROUTING_ACK:
            # On the MQTT path, the radio acknowledges its own packet when the broker
            # returns it. Elsewhere the cause of a self-acknowledgment is not known. An
            # acknowledgment from the target shows delivery, not the requested data.
            if evidence.origin_id == sender and request.target.mqtt_only:
                return CommandState.BROKER_ACCEPTED
            # Delivery is all that a direct message asks for. A radio's acknowledgment of
            # its own packet is not delivery.
            if request.operation is Operation.DIRECT_TEXT and evidence.origin_id != sender:
                return CommandState.COMPLETED
            return None
        case EvidenceKind.ROUTING_ERROR:
            return None if evidence.error_code in _INCONCLUSIVE_ERRORS else CommandState.REJECTED
        case EvidenceKind.REPLY:
            return CommandState.COMPLETED


def _observed_state(
    request: CommandRequest, sent: Dispatch, evidence: tuple[CommandEvidence, ...]
) -> CommandState:
    """Derive the state from evidence alone, refusing a list that could not have formed."""
    state = CommandState.DISPATCHED
    for item in evidence:
        if state in TERMINAL_STATES or _mismatch(request, sent, item) is not None:
            raise CommandError("evidence_does_not_match")
        stage = _stage(request, item)
        if stage is None:
            continue
        state = stage if stage in TERMINAL_STATES else max(state, stage, key=_IN_FLIGHT_ORDER.index)
    return state


@dataclass(frozen=True)
class Command:
    """A request and its present state.

    Construction derives the state from the evidence again, so a stored row that claims a
    stage without matching evidence cannot be loaded.
    """

    request: CommandRequest
    state: CommandState
    changed_at: datetime
    earliest_send_at: datetime | None = None
    dispatch: Dispatch | None = None
    evidence: tuple[CommandEvidence, ...] = ()
    # Why the firmware or the coordinator refused.
    reason: str | None = None

    def __post_init__(self) -> None:
        require_time(self.changed_at)
        if self.earliest_send_at is not None:
            require_time(self.earliest_send_at)
        if self.dispatch is None:
            if self.evidence:
                raise CommandError("evidence_before_dispatch")
            allowed = WAITING_STATES | {
                CommandState.REJECTED,
                CommandState.EXPIRED,
                CommandState.CANCELED,
            }
        else:
            allowed = {_observed_state(self.request, self.dispatch, self.evidence)}
            if allowed <= IN_FLIGHT_STATES:
                allowed |= {CommandState.NO_RESPONSE, CommandState.OUTCOME_UNKNOWN}
        if self.state not in allowed:
            raise CommandError("state_without_evidence")
        if self.state is CommandState.QUEUED and self.earliest_send_at is None:
            raise CommandError("queued_without_send_time")
        if (self.reason is not None) != (self.state is CommandState.REJECTED):
            raise CommandError("invalid_rejection_reason")
        if self.reason is not None:
            require_identifier(self.reason)

    @property
    def terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    @property
    def rate_limited(self) -> bool:
        """Whether the firmware refused for rate, so the caller must restart the pacing."""
        return self.dispatch is not None and self.reason in _RATE_ERRORS


def _require_waiting(command: Command) -> None:
    if command.terminal:
        raise CommandError("command_is_terminal", 409)
    if command.state not in WAITING_STATES:
        raise CommandError("command_already_dispatched", 409)


def _changed_at(command: Command, at: datetime) -> datetime:
    require_time(at)
    # The host clock can step back. The recorded order of changes does not.
    return max(command.changed_at, at)


def accept(request: CommandRequest) -> Command:
    return Command(request, CommandState.ACCEPTED, request.created_at)


def queue(command: Command, *, earliest_send_at: datetime, at: datetime) -> Command:
    """Queue a command, or update the earliest send time of one that still waits."""
    _require_waiting(command)
    return replace(
        command,
        state=CommandState.QUEUED,
        changed_at=_changed_at(command, at),
        earliest_send_at=earliest_send_at,
    )


def cancel(command: Command, at: datetime) -> Command:
    _require_waiting(command)
    return replace(command, state=CommandState.CANCELED, changed_at=_changed_at(command, at))


def expire(command: Command, now: datetime) -> Command:
    _require_waiting(command)
    changed_at = _changed_at(command, now)
    if now < command.request.expires_at:
        raise CommandError("command_not_expired", 409)
    return replace(command, state=CommandState.EXPIRED, changed_at=changed_at)


def reject(command: Command, reason: str, at: datetime) -> Command:
    """Refuse a waiting command. After dispatch, only matching evidence can reject it."""
    _require_waiting(command)
    return replace(
        command, state=CommandState.REJECTED, changed_at=_changed_at(command, at), reason=reason
    )


def dispatch(
    command: Command,
    *,
    radio: CommandRadio,
    current_generation: int,
    pacing: Pacing,
    packet_id: int,
    at: datetime,
) -> tuple[Command, Pacing]:
    """Hand one queued command to the present owner of its radio.

    `radio` is what the writing process holds, and `current_generation` is what storage
    records. Commit both results in one transaction before writing to the radio. If that
    commit fails, do not write.
    """
    _require_waiting(command)
    changed_at = _changed_at(command, at)
    request, chosen = command.request, command.request.radio
    if command.state is not CommandState.QUEUED:
        raise CommandError("command_not_queued", 409)
    if at >= request.expires_at:
        raise CommandError("command_expired", 409)
    if command.earliest_send_at is not None and at < command.earliest_send_at:
        raise CommandError("command_not_due", 409)
    if (radio.source_id, radio.network_id, radio.physical_id) != (
        chosen.source_id,
        chosen.network_id,
        chosen.physical_id,
    ):
        raise CommandError("different_radio", 409)
    # A reconnected source has a later generation, and it can send what still waits.
    if radio.generation != current_generation or radio.generation < chosen.generation:
        raise CommandError("source_ownership_lost", 409)
    hop_limit = request.hop_limit_through(radio)
    if not pacing.applies_to(radio, request.target):
        raise CommandError("pacing_mismatch")
    decision = next_send(pacing, request.operation, at)
    if not decision.allowed:
        raise PacingRefused(decision)
    dispatched = replace(
        command,
        state=CommandState.DISPATCHED,
        changed_at=changed_at,
        dispatch=Dispatch(packet_id, radio.generation, hop_limit, at),
    )
    return dispatched, record_send(pacing, request.operation, at)


@dataclass(frozen=True)
class EvidenceResult:
    command: Command
    # None means that the evidence was recorded, even if the state stayed the same.
    refusal: EvidenceRefusal | None = None


def record_evidence(command: Command, evidence: CommandEvidence) -> EvidenceResult:
    """Apply one observation, or return the unchanged command and the reason.

    Unrelated traffic is ordinary, so a mismatch is a result and not an error. When the
    result is `rate_limited`, pass the observation time to `record_send` as well.
    """
    if command.terminal:
        return EvidenceResult(command, EvidenceRefusal.TERMINAL)
    request, sent = command.request, command.dispatch
    if sent is None:
        return EvidenceResult(command, EvidenceRefusal.NOT_DISPATCHED)
    refusal = _mismatch(request, sent, evidence)
    if refusal is not None:
        return EvidenceResult(command, refusal)
    # One record for each kind, origin, and stage keeps the list bounded under repeats.
    key = (evidence.kind, evidence.origin_id, _stage(request, evidence))
    if key in {(item.kind, item.origin_id, _stage(request, item)) for item in command.evidence}:
        return EvidenceResult(command, EvidenceRefusal.DUPLICATE)
    recorded = (*command.evidence, evidence)
    state = _observed_state(request, sent, recorded)
    return EvidenceResult(
        replace(
            command,
            state=state,
            changed_at=_changed_at(command, evidence.observed_at),
            evidence=recorded,
            reason=evidence.error_code if state is CommandState.REJECTED else None,
        )
    )


def close_response_period(command: Command, now: datetime) -> Command:
    """End an unanswered command. This is not evidence that any link failed.

    Apply evidence that was already received first, because this result is final.
    """
    if command.terminal:
        raise CommandError("command_is_terminal", 409)
    if command.dispatch is None:
        raise CommandError("command_not_dispatched", 409)
    changed_at = _changed_at(command, now)
    if now < command.dispatch.at + command.request.response_timeout:
        raise CommandError("response_period_open", 409)
    return replace(command, state=CommandState.NO_RESPONSE, changed_at=changed_at)


def settle_lost_dispatch(command: Command, *, lost_generation: int, at: datetime) -> Command:
    """Settle a command after its owner stopped or a write was interrupted.

    A command in flight becomes unknown, because the radio may have sent it. A waiting or
    finished command, and one that a later generation dispatched, is returned unchanged.
    """
    require_range(lost_generation, 1, MAX_GENERATION, "invalid_source_generation")
    changed_at = _changed_at(command, at)
    sent = command.dispatch
    if command.terminal or sent is None or sent.generation > lost_generation:
        return command
    return replace(command, state=CommandState.OUTCOME_UNKNOWN, changed_at=changed_at)
