"""Automated sends obey every limit, share one queue, and never repeat an unknown outcome."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.command_routing import CommandRequest, CommandTarget, Operation
from bunnyui.domain.commands import (
    IN_FLIGHT_STATES,
    Command,
    CommandEvidence,
    CommandState,
    EvidenceKind,
)
from bunnyui.domain.ingestion import TelemetryValue
from bunnyui.domain.observations import Protocol
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.command_tables import CommandRadioPacingRow, CommandRow, CommandTextRow
from bunnyui.storage.rule_tables import RuleAttemptRow
from sqlalchemy import update
from sqlalchemy.orm import Session

from backend.tests.rules.bench import (
    ACTOR,
    NETWORK,
    RADIO_A,
    RADIO_B,
    RADIO_NODES,
    SENDER,
    SENDER_ID,
    RuleBench,
)
from backend.tests.rules.bench import bench as bench
from backend.tests.rules.support import message_rule, policy, request, rule, scheduled

pytestmark = pytest.mark.integration
OTHERS = tuple(0x0B000010 + index for index in range(6))


def tracer(seconds: int = 60, **changes: Any) -> dict[str, Any]:
    policies = changes.pop("policy", {})
    return scheduled(
        scope={"network_id": NETWORK, "source_ids": changes.pop("source_ids", [RADIO_A])},
        trigger={"kind": "interval", "every_seconds": seconds},
        actions=[request("heard", heard_within_seconds=604_800, **changes)],
        policy=policy(**policies),
    )


def manual(bench: RuleBench, source_id: str = RADIO_A, target: int = SENDER) -> Command:
    """Queue a request, as a person does from the interface."""
    value = CommandRequest(
        id=str(uuid4()),
        operation=Operation.REQUEST_NODE_INFO,
        radio=bench.radio(source_id),
        target=CommandTarget(NETWORK, Protocol.MESHTASTIC, f"!{target:08x}", False),
        created_at=bench.clock.now,
        expires_at=bench.clock.now + timedelta(hours=1),
    )
    return bench.commands.submit(value, ACTOR, str(uuid4()), bench.epoch)


def sent(bench: RuleBench, source_id: str = RADIO_A) -> Command:
    command = bench.claim(source_id)
    assert command is not None
    return command


def test_traceroutes_faster_than_the_limit_explain_each_skip(bench: RuleBench) -> None:
    bench.introduce(*OTHERS)
    stored = bench.enable(tracer(60))
    bench.run_for(360, every=60)
    runs = bench.runs(stored)
    # One radio can trace every 3 minutes, whatever the schedule asks for.
    assert [run.outcome for run in runs] == ["acted", "skipped", "skipped"] * 2
    first, second = runs[0], runs[1]
    assert second.reason == "source_interval"
    assert second.next_at == first.started_at + timedelta(minutes=3)
    targets = [run.attempts[0].target_id for run in runs if run.outcome == "acted"]
    assert len(set(targets)) == 2


def test_a_rule_can_ask_a_node_for_its_neighbors(bench: RuleBench) -> None:
    bench.introduce(SENDER)
    value = tracer(300)
    value["actions"][0]["operation"] = "request_neighbor_info"
    stored = bench.enable(value)
    bench.run_for(300, every=60)
    assert [run.outcome for run in bench.runs(stored)] == ["acted"]
    assert sent(bench).request.operation is Operation.REQUEST_NEIGHBOR_INFO


def test_one_target_waits_for_its_own_interval_on_every_radio(bench: RuleBench) -> None:
    value = tracer(240, source_ids=[])
    value["actions"][0]["target"] = {
        "select": "nodes",
        "node_ids": [SENDER_ID],
        "heard_within_seconds": 604_800,
    }
    stored = bench.enable(value)
    bench.run_for(720, every=60)
    runs = bench.runs(stored)
    assert [run.outcome for run in runs] == ["acted", "skipped", "skipped"]
    assert runs[1].reason == "target_interval"
    assert runs[1].next_at == runs[0].started_at + timedelta(hours=3)


def test_a_manual_command_goes_before_automated_ones(bench: RuleBench) -> None:
    bench.introduce(*OTHERS)
    bench.enable(tracer(60))
    bench.run_for(60)
    assert len(bench.queued()) == 1
    person = manual(bench)
    assert sent(bench).request.id == person.request.id
    # The rule's command still waits, and follows after the radio's pause.
    assert bench.claim() is None
    bench.clock.advance(11)
    bench.report()
    assert sent(bench).request.operation is Operation.TRACEROUTE


def test_automation_cannot_fill_the_queue(bench: RuleBench) -> None:
    bench.introduce(*OTHERS, *(0x0B000100 + index for index in range(20)))
    values = [
        tracer(60, operation=name, policy={"max_targets": 10})
        for name in ("request_node_info", "request_position", "request_telemetry")
    ]
    bench.configure(source_budget_ms=108_000, network_budget_ms=216_000)
    for value in values:
        bench.enable(value)
    bench.run_for(60)
    waiting = [row for row in bench.queued() if row.rule_id is not None]
    assert len(waiting) == 10
    refused = bench.count(RuleAttemptRow, RuleAttemptRow.reason == "automation_queue_full")
    assert refused > 0
    manual(bench)


def reported(bench: RuleBench, value: float) -> dict[str, Any]:
    """Return the health of a radio that just reported its channel utilization."""
    return {
        "radio_channel_utilization": value,
        "radio_channel_utilization_at": bench.clock.now.isoformat(),
    }


def test_high_utilization_holds_new_and_waiting_automated_commands(bench: RuleBench) -> None:
    bench.introduce(*OTHERS)
    stored = bench.enable(tracer(240))
    bench.run_for(240, every=60)
    assert bench.states() == [CommandState.QUEUED]
    bench.report(RADIO_A, **reported(bench, 0.3))
    assert bench.claim() is None
    assert bench.states() == [CommandState.QUEUED]
    # Someone else sends a low value in the radio's name, and another radio receives it.
    own = RADIO_NODES[RADIO_A]
    bench.introduce(own, source_id=RADIO_B)
    bench.observe(
        RADIO_B,
        sender=own,
        text=None,
        port=67,
        packet_type="telemetry",
        telemetry=(TelemetryValue("channel_utilization", 0.01, "1"),),
    )
    bench.project()
    assert bench.claim() is None
    bench.clock.advance(240)
    bench.report(RADIO_A, **reported(bench, 0.3))
    bench.step()
    assert bench.outcomes(stored)[-1] == ("skipped", "channel_utilization_high")
    # A person's command keeps its earlier behavior.
    person = manual(bench)
    assert sent(bench).request.id == person.request.id


def test_an_old_utilization_report_holds_nothing(bench: RuleBench) -> None:
    old = reported(bench, 0.9)
    bench.clock.advance(3600)
    bench.report()
    bench.enable(tracer(240))
    bench.run_for(240, every=60)
    bench.report(RADIO_A, **old)
    assert sent(bench).request.operation is Operation.TRACEROUTE


def test_a_duty_cycle_hold_keeps_automated_commands_waiting(bench: RuleBench) -> None:
    bench.enable(tracer(240))
    bench.run_for(240, every=60)
    until = bench.clock.now + timedelta(minutes=5)
    physical_id = bench.radio().physical_id

    def hold(session: Session) -> None:
        session.merge(CommandRadioPacingRow(physical_id=physical_id, held_until=until))

    bench.edit(hold)
    assert bench.claim() is None and bench.states() == [CommandState.QUEUED]
    bench.clock.now = until
    bench.report()
    assert sent(bench).request.operation is Operation.TRACEROUTE


def test_traceroutes_released_together_keep_their_interval(bench: RuleBench) -> None:
    bench.introduce(*OTHERS)
    bench.enable(tracer(180))
    # A busy channel holds two traceroutes that were planned three minutes apart.
    for _ in range(6):
        bench.clock.advance(60)
        bench.report(RADIO_A, **reported(bench, 0.2))
        bench.step()
        bench.report(RADIO_A, **reported(bench, 0.9))
        assert bench.claim() is None
    assert bench.states() == [CommandState.QUEUED] * 2
    bench.report(RADIO_A, **reported(bench, 0.1))
    first = sent(bench)
    assert first.dispatch is not None
    for _ in range(17):
        bench.clock.advance(10)
        bench.report()
        assert bench.claim() is None
    # The interface can show when the second one leaves.
    waiting = bench.queued()[1]
    assert waiting.earliest_send_at == first.dispatch.at + timedelta(minutes=3)
    bench.clock.advance(10)
    bench.report()
    assert sent(bench).request.id == waiting.id


def test_a_radio_that_changes_networks_keeps_its_airtime(bench: RuleBench) -> None:
    bench.introduce(*OTHERS)
    bench.enable(tracer(60))
    bench.run_for(60)
    (attempt,) = bench.rules.settings().usage[:1]
    assert attempt.used_ms > 0

    def move(session: Any) -> None:
        # The same send, as it would be recorded before the radio joined this network.
        session.execute(update(RuleAttemptRow).values(network_id="network-before"))

    bench.edit(move)
    bench.run_for(60)
    assert bench.count(RuleAttemptRow, RuleAttemptRow.reason == "source_interval") == 1
    assert len(bench.queued()) == 1


def test_pausing_automation_stops_waiting_commands_and_new_runs(bench: RuleBench) -> None:
    bench.introduce(*OTHERS)
    stored = bench.enable(tracer(240))
    bench.run_for(240, every=60)
    person = manual(bench)
    bench.configure(automation_paused=True)
    assert bench.states() == [CommandState.CANCELED, CommandState.QUEUED]
    bench.run_for(240, every=60)
    assert bench.outcomes(stored)[-1] == ("skipped", "automation_paused")
    assert sent(bench).request.id == person.request.id


def test_changing_a_rule_cancels_what_still_waits(bench: RuleBench) -> None:
    bench.introduce(*OTHERS)
    stored = bench.enable(tracer(240))
    bench.run_for(240, every=60)
    replaced = bench.rules.enable(stored.summary.id, 2, ACTOR, str(uuid4()), checked=True)
    assert bench.states() == [CommandState.CANCELED]
    bench.run_for(240, every=60)
    bench.rules.disable(stored.summary.id, replaced.summary.revision, ACTOR, str(uuid4()))
    assert CommandState.QUEUED not in bench.states()


def test_a_tapback_is_one_channel_command_with_its_own_text(bench: RuleBench) -> None:
    stored = bench.enable()
    bench.observe(RADIO_A, packet_id=900)
    bench.settle()
    assert bench.count(CommandTextRow) == 1
    command = sent(bench)
    request_ = command.request
    assert request_.operation is Operation.CHANNEL_TAPBACK and request_.target.broadcast
    assert request_.message is not None
    assert (request_.message.reply_to, request_.message.text) == (900, "👍")
    assert bench.count(CommandTextRow) == 0
    # No evidence can complete it, and it is never sent again.
    bench.end_period(command)
    bench.step()
    bench.run_for(3600, every=600)
    assert bench.states() == [CommandState.NO_RESPONSE]
    (run,) = bench.runs(stored)
    assert run.attempts[0].outcome == "no_response"
    assert run.attempts[0].retry_at is None
    # Run history is the record of an automated send, so the audit log has only the owner's.
    actors = {row.actor_id for row in _audit(bench)}
    assert actors == {ACTOR}


def test_no_evidence_completes_a_channel_message(bench: RuleBench) -> None:
    stored = bench.enable()
    bench.observe(RADIO_A)
    bench.settle()
    command = sent(bench)
    assert command.dispatch is not None
    radio, target = command.request.radio, command.request.target
    for kind, origin, destination in (
        (EvidenceKind.BROKER_ACK, radio.physical_id, target.native_id),
        (EvidenceKind.BROKER_COPY, radio.physical_id, target.native_id),
        (EvidenceKind.ROUTING_ACK, radio.physical_id, radio.physical_id),
        (EvidenceKind.REPLY, f"!{SENDER:08x}", radio.physical_id),
    ):
        evidence = CommandEvidence(
            kind=kind,
            source_id=radio.source_id,
            generation=command.dispatch.generation,
            network_id=NETWORK,
            request_packet_id=command.dispatch.packet_id,
            origin_id=origin,
            destination_id=destination,
            observed_at=bench.clock.now,
            ingest_class="live",
            gateway_id="!0c000001" if kind is EvidenceKind.BROKER_COPY else None,
            packet_type="text" if kind is EvidenceKind.REPLY else None,
        )
        bench.commands.add_evidence(command.request.id, evidence, bench.epoch)
    (state,) = bench.states()
    assert state is not CommandState.COMPLETED and state in IN_FLIGHT_STATES
    bench.end_period(command)
    bench.step()
    (run,) = bench.runs(stored)
    assert run.attempts[0].outcome == "no_response" and run.attempts[0].retry_at is None


def _audit(bench: RuleBench) -> list[Any]:
    from sqlalchemy import select

    with bench.session() as session:
        return list(session.scalars(select(AuditRow)))


def test_only_no_response_is_retried_and_only_within_the_limits(bench: RuleBench) -> None:
    value = tracer(
        86_400,
        operation="request_node_info",
        policy={"max_attempts": 2, "retry_delay_seconds": 300},
    )
    value["trigger"]["every_seconds"] = 86_400
    stored = bench.enable(value)
    bench.run_for(86_400, every=21_600)
    command = sent(bench)
    bench.end_period(command)
    bench.step()
    run = bench.runs(stored)[-1]
    # A retry before the target's own interval would only be refused.
    assert run.attempts[0].retry_at == run.attempts[0].at + timedelta(hours=1)
    bench.run_for(3600, every=60)
    second = bench.runs(stored)[-1].attempts[1]
    assert (second.number, second.decision) == (2, "send")
    bench.end_period(sent(bench))
    bench.run_for(7200, every=600)
    assert len(bench.runs(stored)[-1].attempts) == 2
    assert bench.count(CommandRow) == 2


def test_an_unknown_outcome_is_never_sent_again(bench: RuleBench) -> None:
    value = tracer(86_400, operation="request_node_info", policy={"max_attempts": 3})
    stored = bench.enable(value)
    bench.run_for(86_400, every=21_600)
    command = sent(bench)
    # The source process stops after the dispatch.
    bench.commands.fail_dispatch(command.request.id, bench.radio(), bench.epoch)
    bench.run_for(43_200, every=3600)
    assert bench.states() == [CommandState.OUTCOME_UNKNOWN]
    attempt = bench.runs(stored)[-1].attempts[0]
    assert attempt.outcome == "outcome_unknown" and attempt.retry_at is None


def test_an_in_flight_attempt_cannot_retry_after_a_rule_pauses(bench: RuleBench) -> None:
    value = tracer(86_400, operation="request_node_info", policy={"max_attempts": 2})
    stored = bench.enable(value)
    bench.run_for(86_400, every=21_600)
    command = sent(bench)
    bench.clock.advance(1)
    paused = bench.rules.pause(stored.summary.id, stored.summary.revision, ACTOR, str(uuid4()))
    bench.rules.resume(
        paused.summary.id, paused.summary.revision, ACTOR, str(uuid4()), checked=True
    )
    bench.end_period(command)
    bench.step()
    [attempt] = bench.runs(stored)[-1].attempts
    assert attempt.outcome == "no_response" and attempt.retry_at is None


def test_a_conflicted_node_is_not_a_target(bench: RuleBench) -> None:
    bench.set_identity(SENDER_ID, identity_state="conflicted")
    tracing, answering = bench.enable(tracer(60)), bench.enable()
    bench.run_for(60)
    bench.observe(RADIO_A)
    bench.settle()
    assert bench.outcomes(tracing)[0] == ("skipped", "target_identity_conflict")
    assert bench.outcomes(answering) == [("skipped", "target_identity_conflict")]
    assert not bench.queued()


def test_a_command_outcome_rule_never_answers_automation(bench: RuleBench) -> None:
    trigger = {"kind": "command_outcome", "outcomes": ["no_response"], "operations": []}
    watch = bench.enable(
        rule(
            name="Tell me about silence",
            trigger=trigger,
            conditions={"kind": "group", "match": "all", "items": []},
            actions=[{"kind": "notify", "title": "No response", "severity": "warning"}],
            policy=policy(),
        )
    )
    chain = bench.enable(
        rule(
            name="Ask again",
            trigger=trigger,
            conditions={"kind": "group", "match": "all", "items": []},
            actions=[request("trigger_node", heard_within_seconds=604_800)],
            policy=policy(),
        )
    )
    tracing = bench.enable(tracer(240, operation="request_node_info"))
    bench.run_for(240, every=60)
    bench.end_period(sent(bench))
    bench.step()
    assert bench.outcomes(tracing)[0] == ("acted", None)
    assert bench.outcomes(watch) == [("acted", None)]
    assert bench.outcomes(chain) == [("skipped", "automation_loop")]
    # The outcome of a person's own request can start a rule.
    manual(bench)
    bench.clock.advance(20)
    bench.report()
    bench.end_period(sent(bench))
    bench.step()
    assert bench.outcomes(chain)[-1] == ("acted", None)


def test_a_cooldown_limits_answers_and_names_its_end(bench: RuleBench) -> None:
    stored = bench.enable(message_rule(cooldown_seconds=300))
    for _ in range(2):
        bench.observe(RADIO_A)
        bench.settle()
    runs = bench.runs(stored)
    assert [(run.outcome, run.reason) for run in runs] == [("acted", None), ("skipped", "cooldown")]
    assert runs[1].next_at == runs[0].started_at + timedelta(seconds=300)


def test_transmissions_paused_by_the_owner_stop_rules_too(bench: RuleBench) -> None:
    bench.restore(paused=True)
    bench.step()
    stored = bench.enable()
    bench.observe(RADIO_A)
    bench.settle()
    assert bench.outcomes(stored) == [("skipped", "transmissions_paused")]
