"""Manual command rules: who may send, how soon, and what counts as an outcome.

Every identity here is fictional. Intervals are written as plain numbers, so a changed
constant fails a test instead of moving the expectation with it.
"""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, asdict, replace
from datetime import UTC, datetime, timedelta, timezone
from itertools import pairwise
from typing import Any

import pytest
from bunnyui.domain.command_pacing import (
    Pacing,
    PacingLimit,
    PacingRefused,
    next_send,
    record_send,
)
from bunnyui.domain.command_routing import (
    DIAGNOSTICS,
    UNSUPPORTED_FEATURES,
    Capability,
    CapabilityReason,
    CommandError,
    CommandRadio,
    CommandRequest,
    CommandTarget,
    Operation,
    command_capability,
)
from bunnyui.domain.commands import (
    Command,
    CommandEvidence,
    CommandState,
    Dispatch,
    EvidenceKind,
    EvidenceRefusal,
    accept,
    cancel,
    close_response_period,
    dispatch,
    expire,
    queue,
    record_evidence,
    reject,
    settle_lost_dispatch,
)
from bunnyui.domain.observations import Protocol

NOW = datetime(2026, 1, 5, 12, tzinfo=UTC)
NAIVE = datetime(2026, 1, 5, 12)
OFFSET = datetime(2026, 1, 5, 12, tzinfo=timezone(timedelta(hours=2)))
RADIO_ID = "!0a0b0c0d"
TARGET_ID = "!11223344"
OTHER_ID = "!55667788"
MESHCORE_ID = "meshcore:" + "a1" * 32
PACKET = 77
GENERATION = 3


def after(seconds: float) -> datetime:
    return NOW + timedelta(seconds=seconds)


@contextmanager
def refused(code: str) -> Generator[None]:
    with pytest.raises(CommandError) as raised:
        yield
    assert raised.value.code == code


def radio(**changes: Any) -> CommandRadio:
    values: dict[str, Any] = {
        "source_id": "radio-source",
        "network_id": "net-a",
        "protocol": Protocol.MESHTASTIC,
        "physical_id": RADIO_ID,
        "generation": GENERATION,
        "configured_hop_limit": 3,
        **changes,
    }
    return CommandRadio(**values)


def target(**changes: Any) -> CommandTarget:
    values: dict[str, Any] = {
        "network_id": "net-a",
        "protocol": Protocol.MESHTASTIC,
        "native_id": TARGET_ID,
        "mqtt_only": False,
        **changes,
    }
    return CommandTarget(**values)


def request(**changes: Any) -> CommandRequest:
    values: dict[str, Any] = {
        "id": "command-1",
        "operation": Operation.TRACEROUTE,
        "radio": radio(),
        "target": target(),
        "created_at": after(-60),
        "expires_at": after(600),
        "observer_source_ids": ("mqtt-feed",),
        **changes,
    }
    return CommandRequest(**values)


def mqtt_request(**changes: Any) -> CommandRequest:
    return request(radio=radio(selected_for_mqtt=True), target=target(mqtt_only=True), **changes)


def pacing(**changes: Any) -> Pacing:
    values: dict[str, Any] = {
        "physical_id": RADIO_ID,
        "network_id": "net-a",
        "target_id": TARGET_ID,
        **changes,
    }
    return Pacing(**values)


def queued(value: CommandRequest | None = None) -> Command:
    return queue(accept(value or request()), earliest_send_at=NOW, at=after(-30))


def send(command: Command, **changes: Any) -> tuple[Command, Pacing]:
    values: dict[str, Any] = {
        "radio": command.request.radio,
        "current_generation": GENERATION,
        "pacing": pacing(),
        "packet_id": PACKET,
        "at": NOW,
        **changes,
    }
    return dispatch(command, **values)


def sent(value: CommandRequest | None = None) -> Command:
    return send(queued(value))[0]


def evidence(kind: EvidenceKind, **changes: Any) -> CommandEvidence:
    """Build an observation that matches the default dispatched traceroute."""
    incoming = kind in {EvidenceKind.ROUTING_ACK, EvidenceKind.ROUTING_ERROR, EvidenceKind.REPLY}
    values: dict[str, Any] = {
        "kind": kind,
        "source_id": "radio-source",
        "generation": GENERATION,
        "network_id": "net-a",
        "request_packet_id": PACKET,
        "origin_id": TARGET_ID if incoming else RADIO_ID,
        "destination_id": RADIO_ID if incoming else TARGET_ID,
        "observed_at": after(5),
        "ingest_class": "live",
        "receipt_id": "receipt-1",
    }
    if kind is EvidenceKind.BROKER_COPY:
        # An observing source counts its own generations.
        values |= {"source_id": "mqtt-feed", "generation": 9, "gateway_id": OTHER_ID}
    if kind is EvidenceKind.REPLY:
        values |= {"packet_type": "traceroute", "payload_decoded": True}
    if kind is EvidenceKind.ROUTING_ERROR:
        values |= {"error_code": "no_channel"}
    return CommandEvidence(**(values | changes))


def self_ack(**changes: Any) -> CommandEvidence:
    return evidence(
        EvidenceKind.ROUTING_ACK, origin_id=RADIO_ID, destination_id=RADIO_ID, **changes
    )


def applied(command: Command, *items: CommandEvidence) -> Command:
    for item in items:
        result = record_evidence(command, item)
        assert result.refusal is None
        command = result.command
    return command


def in_flight_commands() -> dict[CommandState, Command]:
    return {
        CommandState.DISPATCHED: sent(),
        CommandState.BROKER_ACCEPTED: applied(sent(), evidence(EvidenceKind.BROKER_ACK)),
        CommandState.GATEWAY_HANDLED: applied(sent(), evidence(EvidenceKind.BROKER_COPY)),
        CommandState.TRANSMITTED: applied(sent(), evidence(EvidenceKind.TRANSMIT_REPORT)),
    }


def terminal_commands() -> dict[CommandState, Command]:
    return {
        CommandState.COMPLETED: applied(sent(), evidence(EvidenceKind.REPLY)),
        CommandState.REJECTED: applied(sent(), evidence(EvidenceKind.ROUTING_ERROR)),
        CommandState.NO_RESPONSE: close_response_period(sent(), after(60)),
        CommandState.OUTCOME_UNKNOWN: settle_lost_dispatch(
            sent(), lost_generation=GENERATION, at=after(5)
        ),
        CommandState.CANCELED: cancel(queued(), NOW),
        CommandState.EXPIRED: expire(queued(), after(600)),
    }


# Participants and capability


def test_identities_are_canonical_so_that_one_radio_has_one_pacing_key() -> None:
    assert radio(physical_id=RADIO_ID.upper()) == radio()
    assert target(native_id="!AABBCCDD").native_id == "!aabbccdd"
    meshcore = target(protocol=Protocol.MESHCORE, native_id="meshcore:" + "A1" * 32)
    assert meshcore.native_id == MESHCORE_ID


@pytest.mark.parametrize(
    "native_id", ["!ffffffff", "!FFFFFFFF", "!00000000", "11223344", "!1122334", "", MESHCORE_ID]
)
def test_a_broadcast_or_malformed_meshtastic_target_is_refused(native_id: str) -> None:
    with refused("invalid_native_node"):
        target(native_id=native_id)


@pytest.mark.parametrize(
    ("native_id", "code"),
    [
        ("a1" * 32, "invalid_native_node"),
        (TARGET_ID, "invalid_native_node"),
        # A short prefix can match several nodes.
        ("meshcore:a1a1a1", "invalid_meshcore_public_key"),
        ("meshcore:" + "0" * 64, "invalid_meshcore_public_key"),
    ],
)
def test_a_meshcore_target_needs_its_full_public_key(native_id: str, code: str) -> None:
    with refused(code):
        target(protocol=Protocol.MESHCORE, native_id=native_id)


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"source_id": "not a source"}, "invalid_identifier"),
        ({"network_id": ""}, "invalid_identifier"),
        ({"generation": 0}, "invalid_source_generation"),
        ({"generation": True}, "invalid_source_generation"),
        ({"generation": 2**63}, "invalid_source_generation"),
        ({"configured_hop_limit": 8}, "invalid_hop_limit"),
        ({"configured_hop_limit": -1}, "invalid_hop_limit"),
    ],
)
def test_radio_values_are_bounded(changes: dict[str, Any], code: str) -> None:
    with refused(code):
        radio(**changes)


@pytest.mark.parametrize("operation", DIAGNOSTICS)
def test_every_diagnostic_is_supported_from_a_connected_meshtastic_radio(
    operation: Operation,
) -> None:
    assert command_capability(operation, target(), radio()) == Capability(True)
    assert request(operation=operation).operation is operation


def test_an_mqtt_only_target_needs_a_radio_that_the_operator_selected() -> None:
    remote = target(mqtt_only=True)
    not_selected = Capability(False, CapabilityReason.NO_COMMAND_RADIO_SELECTED)
    assert command_capability(Operation.TRACEROUTE, remote, None) == not_selected
    # A connected radio is never chosen on the operator's behalf.
    assert command_capability(Operation.TRACEROUTE, remote, radio()) == not_selected
    with refused("no_command_radio_selected"):
        request(target=remote)
    # The path is offered, but the remote gateway is not presented as working.
    assert command_capability(
        Operation.TRACEROUTE, remote, radio(selected_for_mqtt=True)
    ) == Capability(True, CapabilityReason.REMOTE_GATEWAY_UNPROVEN)


@pytest.mark.parametrize(
    ("candidate", "reason"),
    [
        (None, "no_connected_radio"),
        (radio(network_id="net-b"), "different_network"),
        (radio(protocol=Protocol.MESHCORE, physical_id=MESHCORE_ID), "different_network"),
        (radio(physical_id=TARGET_ID), "target_is_radio"),
        (radio(configured_hop_limit=None), "configured_hop_limit_unknown"),
    ],
)
def test_an_unusable_radio_has_an_explicit_reason(
    candidate: CommandRadio | None, reason: str
) -> None:
    capability = command_capability(Operation.REQUEST_POSITION, target(), candidate)
    assert (capability.supported, capability.reason) == (False, reason)
    if candidate is not None:
        with refused(reason):
            request(operation=Operation.REQUEST_POSITION, radio=candidate)


@pytest.mark.parametrize(
    ("operation", "reason"),
    [
        (Operation.TRACEROUTE, "meshcore_operation_unproven"),
        (Operation.REQUEST_NODE_INFO, "meshcore_operation_unproven"),
        (Operation.REQUEST_POSITION, "meshcore_operation_unproven"),
        # These need a login, which transmits and changes the repeater's access list.
        (Operation.REQUEST_TELEMETRY, "meshcore_login_unproven"),
        (Operation.REQUEST_NEIGHBOR_INFO, "meshcore_login_unproven"),
    ],
)
def test_no_meshcore_operation_can_be_requested(operation: Operation, reason: str) -> None:
    node = target(protocol=Protocol.MESHCORE, native_id="meshcore:" + "b2" * 32)
    companion = radio(protocol=Protocol.MESHCORE, physical_id=MESHCORE_ID)
    for candidate in (None, companion, radio()):
        assert command_capability(operation, node, candidate) == Capability(
            False, CapabilityReason(reason)
        )
    with refused(reason):
        request(operation=operation, target=node, radio=companion)


def test_later_features_have_a_reason_but_are_not_operations() -> None:
    meshcore = UNSUPPORTED_FEATURES[Protocol.MESHCORE]
    assert meshcore["login"] == meshcore["remote_administration"] == "meshcore_login_unproven"
    meshtastic = UNSUPPORTED_FEATURES[Protocol.MESHTASTIC]
    assert meshtastic["remote_administration"] == "remote_administration_unproven"
    names = {name for features in UNSUPPORTED_FEATURES.values() for name in features}
    for name in (*names, "send_text", "remote_login", "remote_admin", "configure", ""):
        with refused("unsupported_operation"):
            request(operation=name)


# Requests


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"id": "command 1"}, "invalid_identifier"),
        ({"created_at": NAIVE}, "timestamp_not_utc"),
        ({"expires_at": OFFSET}, "timestamp_not_utc"),
        ({"expires_at": after(-60)}, "invalid_command_expiry"),
        ({"expires_at": after(-61)}, "invalid_command_expiry"),
        ({"expires_at": after(-60 + 86400.001)}, "invalid_command_expiry"),
        ({"response_timeout_seconds": 4}, "invalid_response_timeout"),
        ({"response_timeout_seconds": 601}, "invalid_response_timeout"),
        ({"channel_index": 8}, "invalid_channel_index"),
        ({"channel_index": -1}, "invalid_channel_index"),
        ({"channel_index": False}, "invalid_channel_index"),
        ({"hop_limit": 8, "radio": radio(configured_hop_limit=7)}, "invalid_hop_limit"),
        ({"hop_limit": -1}, "invalid_hop_limit"),
        ({"hop_limit": 4}, "hop_limit_above_configured"),
        ({"observer_source_ids": ("not a source",)}, "invalid_identifier"),
        (
            {"observer_source_ids": tuple(f"feed-{number}" for number in range(17))},
            "too_many_observer_sources",
        ),
    ],
)
def test_request_values_are_bounded(changes: dict[str, Any], code: str) -> None:
    with refused(code):
        request(**changes)


@pytest.mark.parametrize(("asked", "used"), [(None, 3), (3, 3), (1, 1), (0, 0)])
def test_the_dispatched_hop_limit_never_exceeds_the_configured_one(
    asked: int | None, used: int
) -> None:
    handoff = sent(request(hop_limit=asked)).dispatch
    assert handoff is not None and handoff.hop_limit == used


def test_values_cannot_be_changed_in_place() -> None:
    command = sent()
    for value, name in (
        (command, "state"),
        (command.request, "operation"),
        (command.request.radio, "physical_id"),
        (command.dispatch, "generation"),
        (evidence(EvidenceKind.REPLY), "origin_id"),
        (pacing(), "last_send_at"),
    ):
        with pytest.raises(FrozenInstanceError):
            setattr(value, name, None)


# Pacing


@pytest.mark.parametrize(
    ("previous", "following", "seconds", "limit"),
    [
        (Operation.TRACEROUTE, Operation.TRACEROUTE, 30, PacingLimit.TRACEROUTE),
        (Operation.TRACEROUTE, Operation.REQUEST_POSITION, 10, PacingLimit.RADIO),
        (Operation.REQUEST_POSITION, Operation.TRACEROUTE, 10, PacingLimit.RADIO),
        (Operation.REQUEST_POSITION, Operation.REQUEST_POSITION, 10, PacingLimit.RADIO),
        (Operation.REQUEST_NODE_INFO, Operation.REQUEST_NODE_INFO, 10, PacingLimit.RADIO),
        (Operation.REQUEST_TELEMETRY, Operation.REQUEST_TELEMETRY, 10, PacingLimit.RADIO),
        # Changing the kind of request does not avoid the radio's limit.
        (Operation.REQUEST_TELEMETRY, Operation.REQUEST_NODE_INFO, 10, PacingLimit.RADIO),
        (
            Operation.REQUEST_NEIGHBOR_INFO,
            Operation.REQUEST_NEIGHBOR_INFO,
            180,
            PacingLimit.NEIGHBOR_TARGET,
        ),
        (Operation.REQUEST_NEIGHBOR_INFO, Operation.REQUEST_TELEMETRY, 10, PacingLimit.RADIO),
    ],
)
def test_minimum_intervals_hold_to_the_last_microsecond(
    previous: Operation, following: Operation, seconds: int, limit: PacingLimit
) -> None:
    history = record_send(pacing(), previous, NOW)
    early = next_send(history, following, after(seconds) - timedelta(microseconds=1))
    assert (early.allowed, early.earliest_at, early.limit) == (False, after(seconds), limit)
    on_time = next_send(history, following, after(seconds))
    assert (on_time.allowed, on_time.earliest_at) == (True, after(seconds))


def test_a_first_send_does_not_wait() -> None:
    decision = next_send(pacing(), Operation.TRACEROUTE, NOW)
    assert (decision.allowed, decision.earliest_at, decision.limit) == (True, NOW, None)


def test_a_neighbor_wait_belongs_to_the_target_and_not_to_the_radio() -> None:
    # Another radio sent the earlier request, so this radio has no send of its own.
    shared = pacing(physical_id=OTHER_ID, last_neighbor_request_at=NOW)
    assert next_send(shared, Operation.REQUEST_NEIGHBOR_INFO, after(60)).earliest_at == after(180)
    assert next_send(shared, Operation.REQUEST_POSITION, after(60)).allowed
    # The same radio can ask a different target after its own shorter wait.
    different = pacing(target_id=OTHER_ID, last_send_at=NOW)
    assert next_send(different, Operation.REQUEST_NEIGHBOR_INFO, after(10)).allowed


def test_a_mixed_queue_never_breaks_any_limit() -> None:
    """Replay a greedy caller through stored values, then check the limits independently."""
    now, radio_times = NOW, pacing()
    neighbor_times: dict[str, datetime | None] = {}
    log: list[tuple[datetime, Operation, str]] = []
    for index in range(60):
        operation = list(Operation)[index % 5]
        native_id = (TARGET_ID, OTHER_ID)[index // 5 % 2]
        # Each step loads fresh values, as a replacement process would.
        stored = replace(
            radio_times,
            target_id=native_id,
            last_neighbor_request_at=neighbor_times.get(native_id),
        )
        loaded = Pacing(**asdict(stored))
        now = next_send(loaded, operation, now).earliest_at
        radio_times = record_send(loaded, operation, now)
        neighbor_times[native_id] = radio_times.last_neighbor_request_at
        log.append((now, operation, native_id))

    def gaps(times: list[datetime]) -> list[float]:
        return [(later - earlier).total_seconds() for earlier, later in pairwise(times)]

    assert min(gaps([at for at, _, _ in log])) >= 10
    assert min(gaps([at for at, name, _ in log if name is Operation.TRACEROUTE])) >= 30
    for native_id in (TARGET_ID, OTHER_ID):
        requests = [
            at
            for at, name, asked in log
            if name is Operation.REQUEST_NEIGHBOR_INFO and asked == native_id
        ]
        assert len(requests) == 6 and min(gaps(requests)) >= 180


def test_a_clock_step_or_late_record_never_shortens_a_wait() -> None:
    history = record_send(pacing(), Operation.TRACEROUTE, NOW)
    assert record_send(history, Operation.TRACEROUTE, after(-300)) == history
    # The clock moved back an hour. The earlier send still counts.
    assert next_send(history, Operation.TRACEROUTE, after(-3600)).earliest_at == after(30)


def test_pacing_times_must_be_utc() -> None:
    for name in ("last_send_at", "last_traceroute_at", "last_neighbor_request_at"):
        for value in (NAIVE, OFFSET):
            with refused("timestamp_not_utc"):
                pacing(**{name: value})
    with refused("timestamp_not_utc"):
        next_send(pacing(), Operation.TRACEROUTE, NAIVE)
    with refused("timestamp_not_utc"):
        record_send(pacing(), Operation.TRACEROUTE, OFFSET)


# Queue and dispatch


def test_a_command_moves_from_accepted_to_dispatched_with_its_pacing() -> None:
    accepted = accept(request())
    assert (accepted.state, accepted.changed_at) == (CommandState.ACCEPTED, after(-60))
    waiting = queue(accepted, earliest_send_at=after(20), at=after(-30))
    assert (waiting.state, waiting.earliest_send_at) == (CommandState.QUEUED, after(20))
    # The time that the operator sees is the earliest time that applies.
    with refused("command_not_due"):
        send(waiting, at=after(19))
    command, history = send(waiting, at=after(20))
    assert (command.state, command.changed_at) == (CommandState.DISPATCHED, after(20))
    assert command.dispatch == Dispatch(PACKET, GENERATION, 3, after(20))
    assert not command.terminal
    assert history == pacing(last_send_at=after(20), last_traceroute_at=after(20))


def test_an_early_dispatch_is_refused_with_the_next_permitted_time() -> None:
    command = queued()
    with pytest.raises(PacingRefused) as raised:
        send(command, pacing=pacing(last_send_at=NOW, last_traceroute_at=NOW), at=after(29))
    assert (raised.value.code, raised.value.status) == ("pacing_not_elapsed", 429)
    assert raised.value.decision.earliest_at == after(30)
    assert raised.value.decision.limit is PacingLimit.TRACEROUTE
    assert command.state is CommandState.QUEUED


def test_a_second_source_for_the_same_radio_shares_its_pacing() -> None:
    _, history = send(queued())
    alias = radio(source_id="second-source", generation=1)
    second = queued(request(id="command-2", radio=alias))
    with refused("pacing_not_elapsed"):
        send(second, current_generation=1, pacing=history, at=after(29))
    assert send(second, current_generation=1, pacing=history, at=after(30))[0].dispatch


@pytest.mark.parametrize(
    "changes", [{"physical_id": OTHER_ID}, {"network_id": "net-b"}, {"target_id": OTHER_ID}]
)
def test_pacing_of_another_radio_or_target_cannot_authorize_a_send(changes: dict[str, str]) -> None:
    with refused("pacing_mismatch"):
        send(queued(), pacing=pacing(**changes))


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"radio": radio(physical_id=OTHER_ID)}, "different_radio"),
        ({"radio": radio(source_id="second-source")}, "different_radio"),
        ({"radio": radio(network_id="net-b")}, "different_radio"),
        # Storage recorded a new owner while this process still held the command.
        ({"current_generation": 4}, "source_ownership_lost"),
        ({"radio": radio(generation=2), "current_generation": 2}, "source_ownership_lost"),
        ({"at": after(600)}, "command_expired"),
        ({"at": NAIVE}, "timestamp_not_utc"),
        ({"packet_id": 0}, "invalid_packet_id"),
        ({"packet_id": 2**32}, "invalid_packet_id"),
        ({"radio": radio(configured_hop_limit=None)}, "configured_hop_limit_unknown"),
    ],
)
def test_dispatch_is_fenced(changes: dict[str, Any], code: str) -> None:
    with refused(code):
        send(queued(), **changes)


def test_a_reconnected_radio_can_send_what_still_waits() -> None:
    later = radio(generation=5)
    command, _ = send(queued(), radio=later, current_generation=5)
    assert command.dispatch is not None and command.dispatch.generation == 5
    # Evidence belongs to the generation that sent it, not the one that accepted it.
    reply = evidence(EvidenceKind.REPLY)
    assert record_evidence(command, reply).refusal is EvidenceRefusal.WRONG_GENERATION
    assert applied(command, replace(reply, generation=5)).state is CommandState.COMPLETED


def test_radio_settings_are_checked_again_at_dispatch() -> None:
    lowered = radio(configured_hop_limit=1)
    with refused("hop_limit_above_configured"):
        send(queued(request(hop_limit=3)), radio=lowered)
    handoff = send(queued(), radio=lowered)[0].dispatch
    assert handoff is not None and handoff.hop_limit == 1
    with refused("no_command_radio_selected"):
        send(queued(mqtt_request()), radio=radio(selected_for_mqtt=False))


def test_only_a_queued_command_can_be_dispatched() -> None:
    with refused("command_not_queued"):
        send(accept(request()))


def test_waiting_commands_can_be_canceled_expired_or_refused() -> None:
    for command in (accept(request()), queued()):
        assert cancel(command, NOW).state is CommandState.CANCELED
        with refused("command_not_expired"):
            expire(command, after(599))
        assert expire(command, after(600)).state is CommandState.EXPIRED
        refusal = reject(command, "source_disabled", NOW)
        assert (refusal.state, refusal.reason) == (CommandState.REJECTED, "source_disabled")
        assert not refusal.rate_limited
        with refused("invalid_identifier"):
            reject(command, "free text is not a code", NOW)


@pytest.mark.parametrize("state", list(in_flight_commands()))
def test_nothing_recalls_or_repeats_a_dispatched_command(state: CommandState) -> None:
    command = in_flight_commands()[state]
    assert command.state is state
    for attempt in (
        lambda: cancel(command, after(5)),
        lambda: expire(command, after(700)),
        lambda: reject(command, "operator_request", after(5)),
        lambda: queue(command, earliest_send_at=after(60), at=after(5)),
        lambda: send(command, at=after(60)),
    ):
        with refused("command_already_dispatched"):
            attempt()


@pytest.mark.parametrize("state", list(terminal_commands()))
def test_a_terminal_command_never_changes(state: CommandState) -> None:
    command = terminal_commands()[state]
    assert command.state is state and command.terminal
    for attempt in (
        lambda: cancel(command, after(700)),
        lambda: expire(command, after(700)),
        lambda: reject(command, "operator_request", after(700)),
        lambda: queue(command, earliest_send_at=after(700), at=after(700)),
        lambda: send(command, at=after(500)),
        lambda: close_response_period(command, after(700)),
    ):
        with refused("command_is_terminal"):
            attempt()
    for kind in EvidenceKind:
        result = record_evidence(command, evidence(kind))
        assert result.command is command and result.refusal is EvidenceRefusal.TERMINAL
    assert settle_lost_dispatch(command, lost_generation=99, at=after(700)) is command


def test_the_order_of_changes_survives_a_clock_step() -> None:
    assert cancel(queued(), after(-3600)).changed_at == after(-30)


# Evidence


@pytest.mark.parametrize(
    ("operation", "packet_type"),
    [
        (Operation.TRACEROUTE, "traceroute"),
        (Operation.REQUEST_NODE_INFO, "nodeinfo"),
        (Operation.REQUEST_POSITION, "position"),
        (Operation.REQUEST_TELEMETRY, "telemetry"),
        (Operation.REQUEST_NEIGHBOR_INFO, "neighborinfo"),
    ],
)
def test_only_the_requested_kind_of_reply_completes_a_command(
    operation: Operation, packet_type: str
) -> None:
    command = sent(request(operation=operation))
    known = {"traceroute", "nodeinfo", "position", "telemetry", "neighborinfo", "routing"}
    for other in known - {packet_type}:
        result = record_evidence(command, evidence(EvidenceKind.REPLY, packet_type=other))
        assert result.command is command
        assert result.refusal is EvidenceRefusal.WRONG_REPLY_TYPE
    completed = applied(command, evidence(EvidenceKind.REPLY, packet_type=packet_type))
    assert (completed.state, completed.changed_at) == (CommandState.COMPLETED, after(5))
    # The stored observation keeps the provenance and the content.
    assert completed.evidence[0].receipt_id == "receipt-1"


@pytest.mark.parametrize(
    ("changes", "refusal"),
    [
        ({"ingest_class": "cache_snapshot"}, EvidenceRefusal.NOT_LIVE),
        ({"ingest_class": "retained"}, EvidenceRefusal.NOT_LIVE),
        ({"network_id": "net-b"}, EvidenceRefusal.WRONG_NETWORK),
        ({"source_id": "second-source"}, EvidenceRefusal.WRONG_SOURCE),
        # An observing subscription can report a copy, but never a reply.
        ({"source_id": "mqtt-feed"}, EvidenceRefusal.WRONG_SOURCE),
        ({"generation": 2}, EvidenceRefusal.WRONG_GENERATION),
        ({"generation": 4}, EvidenceRefusal.WRONG_GENERATION),
        ({"request_packet_id": 78}, EvidenceRefusal.WRONG_REQUEST),
        ({"origin_id": OTHER_ID}, EvidenceRefusal.WRONG_NODES),
        ({"destination_id": OTHER_ID}, EvidenceRefusal.WRONG_NODES),
        ({"origin_id": RADIO_ID}, EvidenceRefusal.WRONG_NODES),
        ({"origin_id": RADIO_ID, "destination_id": TARGET_ID}, EvidenceRefusal.WRONG_NODES),
        ({"observed_at": after(-0.001)}, EvidenceRefusal.OUTSIDE_RESPONSE_PERIOD),
        ({"observed_at": after(60)}, EvidenceRefusal.OUTSIDE_RESPONSE_PERIOD),
        # A failed decode still names its packet type.
        ({"payload_decoded": False}, EvidenceRefusal.UNREADABLE_REPLY),
    ],
)
def test_a_reply_that_differs_in_one_field_changes_nothing(
    changes: dict[str, Any], refusal: EvidenceRefusal
) -> None:
    command = sent()
    result = record_evidence(command, evidence(EvidenceKind.REPLY, **changes))
    assert result.command is command and result.refusal is refusal


def test_a_reply_before_dispatch_changes_nothing() -> None:
    for command in (accept(request()), queued()):
        result = record_evidence(command, evidence(EvidenceKind.REPLY))
        assert result.command is command and result.refusal is EvidenceRefusal.NOT_DISPATCHED


def test_broker_evidence_and_self_acknowledgment_never_complete_a_command() -> None:
    command = applied(
        sent(mqtt_request()),
        evidence(EvidenceKind.BROKER_ACK),
        self_ack(),
        evidence(EvidenceKind.BROKER_COPY, gateway_id=RADIO_ID),
    )
    assert command.state is CommandState.BROKER_ACCEPTED
    assert close_response_period(command, after(60)).state is CommandState.NO_RESPONSE


def test_a_self_acknowledgment_supports_a_stage_only_on_the_mqtt_path() -> None:
    assert applied(sent(mqtt_request()), self_ack()).state is CommandState.BROKER_ACCEPTED
    # Without that path, nothing says that a broker was involved.
    command = applied(sent(), self_ack())
    assert (command.state, len(command.evidence)) == (CommandState.DISPATCHED, 1)


def test_a_target_acknowledgment_is_kept_but_is_not_the_requested_answer() -> None:
    command = applied(sent(), self_ack(), evidence(EvidenceKind.ROUTING_ACK))
    assert (command.state, len(command.evidence)) == (CommandState.DISPATCHED, 2)
    assert applied(command, evidence(EvidenceKind.REPLY)).state is CommandState.COMPLETED


@pytest.mark.parametrize(
    ("changes", "state"),
    [
        ({}, CommandState.GATEWAY_HANDLED),
        ({"gateway_id": RADIO_ID}, CommandState.BROKER_ACCEPTED),
        # A gateway that took the packet from MQTT did not hear the radio.
        ({"via_mqtt": True}, CommandState.BROKER_ACCEPTED),
    ],
)
def test_a_broker_copy_proves_reception_only_by_another_gateway(
    changes: dict[str, Any], state: CommandState
) -> None:
    assert applied(sent(), evidence(EvidenceKind.BROKER_COPY, **changes)).state is state


@pytest.mark.parametrize(
    ("kind", "changes", "refusal"),
    [
        (EvidenceKind.BROKER_COPY, {"source_id": "unlisted"}, EvidenceRefusal.WRONG_SOURCE),
        (EvidenceKind.BROKER_COPY, {"origin_id": OTHER_ID}, EvidenceRefusal.WRONG_NODES),
        (EvidenceKind.BROKER_ACK, {"source_id": "mqtt-feed"}, EvidenceRefusal.WRONG_SOURCE),
        (EvidenceKind.BROKER_ACK, {"destination_id": OTHER_ID}, EvidenceRefusal.WRONG_NODES),
        (EvidenceKind.TRANSMIT_REPORT, {"source_id": "mqtt-feed"}, EvidenceRefusal.WRONG_SOURCE),
        (EvidenceKind.ROUTING_ACK, {"origin_id": OTHER_ID}, EvidenceRefusal.WRONG_NODES),
        (EvidenceKind.ROUTING_ERROR, {"origin_id": OTHER_ID}, EvidenceRefusal.WRONG_NODES),
        (EvidenceKind.ROUTING_ERROR, {"request_packet_id": 78}, EvidenceRefusal.WRONG_REQUEST),
        (EvidenceKind.ROUTING_ERROR, {"source_id": "mqtt-feed"}, EvidenceRefusal.WRONG_SOURCE),
    ],
)
def test_other_evidence_must_match_the_command_too(
    kind: EvidenceKind, changes: dict[str, Any], refusal: EvidenceRefusal
) -> None:
    command = sent()
    result = record_evidence(command, evidence(kind, **changes))
    assert result.command is command and result.refusal is refusal


def test_late_broker_evidence_does_not_move_a_stage_back() -> None:
    command = applied(
        sent(), evidence(EvidenceKind.TRANSMIT_REPORT), evidence(EvidenceKind.BROKER_ACK)
    )
    assert command.state is CommandState.TRANSMITTED
    # The missing gateway stage stays missing.
    assert {item.kind for item in command.evidence} == {
        EvidenceKind.TRANSMIT_REPORT,
        EvidenceKind.BROKER_ACK,
    }


def test_repeated_copies_do_not_grow_the_evidence() -> None:
    command = applied(sent(), evidence(EvidenceKind.BROKER_COPY))
    for number in range(20):
        repeated = evidence(EvidenceKind.BROKER_COPY, gateway_id=f"!0000{number + 1:04x}")
        result = record_evidence(command, repeated)
        assert result.command is command and result.refusal is EvidenceRefusal.DUPLICATE
    # A different stage from the same kind of evidence is still new information.
    own_copy = evidence(EvidenceKind.BROKER_COPY, gateway_id=RADIO_ID)
    assert len(applied(command, own_copy).evidence) == 2


@pytest.mark.parametrize("origin_id", [RADIO_ID, TARGET_ID])
def test_a_routing_error_rejects_with_its_reason(origin_id: str) -> None:
    command = applied(sent(), evidence(EvidenceKind.ROUTING_ERROR, origin_id=origin_id))
    assert (command.state, command.reason) == (CommandState.REJECTED, "no_channel")
    assert not command.rate_limited


@pytest.mark.parametrize("code", ["rate_limit_exceeded", "duty_cycle_limit"])
def test_a_rate_refusal_is_final_and_restarts_the_wait(code: str) -> None:
    command, history = send(queued())
    error = evidence(EvidenceKind.ROUTING_ERROR, origin_id=RADIO_ID, error_code=code)
    command = applied(command, error)
    assert command.terminal and command.rate_limited
    restarted = record_send(history, command.request.operation, error.observed_at)
    # A new command waits for the full interval from the refusal, not from the send.
    assert next_send(restarted, Operation.TRACEROUTE, after(30)).earliest_at == after(35)


@pytest.mark.parametrize("code", ["max_retransmit", "timeout"])
def test_a_radio_that_stops_waiting_does_not_decide_the_outcome(code: str) -> None:
    error = evidence(EvidenceKind.ROUTING_ERROR, origin_id=RADIO_ID, error_code=code)
    command = applied(sent(), error)
    assert (command.state, command.reason) == (CommandState.DISPATCHED, None)
    assert applied(command, evidence(EvidenceKind.REPLY)).state is CommandState.COMPLETED


@pytest.mark.parametrize(
    ("kind", "changes", "code"),
    [
        (EvidenceKind.REPLY, {"observed_at": NAIVE}, "timestamp_not_utc"),
        (EvidenceKind.REPLY, {"request_packet_id": 0}, "invalid_packet_id"),
        (EvidenceKind.REPLY, {"origin_id": "!ffffffff"}, "invalid_native_node"),
        (EvidenceKind.REPLY, {"packet_type": None}, "invalid_evidence_fields"),
        (EvidenceKind.REPLY, {"error_code": "no_route"}, "invalid_evidence_fields"),
        (EvidenceKind.REPLY, {"receipt_id": "two words"}, "invalid_identifier"),
        (EvidenceKind.BROKER_COPY, {"gateway_id": None}, "invalid_evidence_fields"),
        (EvidenceKind.ROUTING_ACK, {"packet_type": "routing"}, "invalid_evidence_fields"),
        (EvidenceKind.ROUTING_ERROR, {"error_code": None}, "invalid_evidence_fields"),
        # The protocol sends "none" for an acknowledgment.
        (EvidenceKind.ROUTING_ERROR, {"error_code": "none"}, "invalid_error_code"),
        (EvidenceKind.ROUTING_ERROR, {"error_code": "Free text"}, "invalid_error_code"),
        (EvidenceKind.ROUTING_ERROR, {"error_code": "a" * 65}, "invalid_error_code"),
    ],
)
def test_malformed_evidence_is_refused(
    kind: EvidenceKind, changes: dict[str, Any], code: str
) -> None:
    with refused(code):
        evidence(kind, **changes)


# Silence, loss, and stored rows


def test_silence_ends_as_no_response_without_blaming_a_link() -> None:
    with refused("response_period_open"):
        close_response_period(sent(), after(59.999))
    for command in in_flight_commands().values():
        closed = close_response_period(command, after(60))
        assert (closed.state, closed.reason) == (CommandState.NO_RESPONSE, None)
        # Whatever was observed stays visible, and nothing is added to it.
        assert closed.evidence == command.evidence
    with refused("command_not_dispatched"):
        close_response_period(queued(), after(60))


def test_a_lost_owner_leaves_an_unknown_outcome_that_is_never_sent_again() -> None:
    for command in in_flight_commands().values():
        lost = settle_lost_dispatch(command, lost_generation=GENERATION, at=after(5))
        assert (lost.state, lost.evidence) == (CommandState.OUTCOME_UNKNOWN, command.evidence)
        with refused("command_is_terminal"):
            send(lost, radio=radio(generation=4), current_generation=4, at=after(60))


def test_a_lost_owner_does_not_affect_waiting_commands_or_a_later_owner() -> None:
    waiting = queued()
    assert settle_lost_dispatch(waiting, lost_generation=GENERATION, at=NOW) is waiting
    current = sent()
    assert settle_lost_dispatch(current, lost_generation=GENERATION - 1, at=after(5)) is current
    with refused("invalid_source_generation"):
        settle_lost_dispatch(current, lost_generation=0, at=after(5))


def test_every_stored_state_loads_back_unchanged() -> None:
    commands = [accept(request()), queued()]
    commands += [*in_flight_commands().values(), *terminal_commands().values()]
    assert {command.state for command in commands} == set(CommandState)
    for command in commands:
        assert replace(command) == command


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"state": CommandState.COMPLETED}, "state_without_evidence"),
        ({"state": CommandState.TRANSMITTED}, "state_without_evidence"),
        ({"state": CommandState.REJECTED, "reason": "no_channel"}, "state_without_evidence"),
        # Cancellation, expiry, and queueing cannot follow a dispatch.
        ({"state": CommandState.CANCELED}, "state_without_evidence"),
        ({"state": CommandState.EXPIRED}, "state_without_evidence"),
        ({"state": CommandState.QUEUED}, "state_without_evidence"),
        ({"dispatch": None}, "state_without_evidence"),
        ({"reason": "no_channel"}, "invalid_rejection_reason"),
        ({"changed_at": NAIVE}, "timestamp_not_utc"),
        (
            {"dispatch": None, "evidence": (evidence(EvidenceKind.REPLY),)},
            "evidence_before_dispatch",
        ),
        (
            {
                "state": CommandState.COMPLETED,
                "evidence": (evidence(EvidenceKind.REPLY, request_packet_id=78),),
            },
            "evidence_does_not_match",
        ),
        # Nothing can follow the reply that completed the command.
        (
            {
                "state": CommandState.REJECTED,
                "reason": "no_channel",
                "evidence": (evidence(EvidenceKind.REPLY), evidence(EvidenceKind.ROUTING_ERROR)),
            },
            "evidence_does_not_match",
        ),
    ],
)
def test_a_stored_row_cannot_claim_what_its_evidence_does_not_show(
    changes: dict[str, Any], code: str
) -> None:
    with refused(code):
        replace(sent(), **changes)


def test_a_queued_or_rejected_row_needs_its_visible_detail() -> None:
    with refused("queued_without_send_time"):
        replace(queued(), earliest_send_at=None)
    with refused("invalid_rejection_reason"):
        replace(queued(), state=CommandState.REJECTED)
