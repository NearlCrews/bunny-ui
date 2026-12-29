"""One planner decides matches, limits, responders, and targets for engine and preview."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from bunnyui.domain.airtime import operation_airtime_ms
from bunnyui.domain.command_routing import BROADCAST_ID, Operation
from bunnyui.domain.rule_events import (
    Budgets,
    InputRefusal,
    Measurement,
    RuleEvent,
    Transmission,
    World,
    input_refusal,
)
from bunnyui.domain.rule_planning import (
    RunPlan,
    estimate_daily,
    plan_retry,
    plan_run,
    record_send,
)

from backend.tests.rules.support import (
    NETWORK,
    NOW,
    PATTERNS,
    compare,
    definition,
    message,
    node,
    policy,
    reception,
    request,
    rule,
    scheduled,
    source,
    tick,
    world,
)


def run(value: dict[str, Any], event: RuleEvent, state: World | None = None) -> RunPlan:
    plan = plan_run(definition(value), event, state or world(), PATTERNS.matches)
    assert plan is not None
    return plan


def conditions(*items: dict[str, Any], match: str = "all") -> dict[str, Any]:
    return {"kind": "group", "match": match, "items": list(items)}


def sent(operation: Operation, minutes: float, *, target: int = 9, ms: int = 1) -> Transmission:
    return Transmission(
        operation, "!aaaaaa01", NETWORK, f"!{target:08x}", NOW - timedelta(minutes=minutes), ms
    )


@pytest.mark.parametrize(
    ("ingest_class", "replay", "counts", "expected"),
    [
        ("live", False, True, None),
        ("retained", False, False, InputRefusal.RETAINED),
        ("device_cache", False, False, InputRefusal.CACHED),
        ("delayed", False, True, InputRefusal.DELAYED),
        ("map_report", False, False, InputRefusal.NOT_LIVE),
        ("local_report", False, False, InputRefusal.NOT_LIVE),
        ("something_new", False, True, InputRefusal.NOT_LIVE),
        ("live", True, False, InputRefusal.REPLAY),
        ("live", False, False, InputRefusal.NOT_TRAFFIC),
    ],
)
def test_only_new_live_traffic_is_input(
    ingest_class: str, replay: bool, counts: bool, expected: InputRefusal | None
) -> None:
    assert input_refusal(ingest_class, possible_replay=replay, counts_as_traffic=counts) is expected


def test_four_receptions_make_one_tapback_from_the_best_radio() -> None:
    heard = tuple(reception(f"source-{index}", snr_db=float(index)) for index in range(1, 5))
    for order in (heard, heard[::-1]):
        plan = run(rule(), message(*order), world(sources=4))
        assert [(item.decision, item.source_id) for item in plan.actions] == [("send", "source-4")]
        assert plan.actions[0].target_native_id == BROADCAST_ID


def test_more_responders_answer_only_when_the_rule_says_so() -> None:
    heard = tuple(reception(f"source-{index}", snr_db=float(index)) for index in range(1, 5))
    value = rule(policy=policy(cooldown_seconds=60, max_responders=2))
    plan = run(value, message(*heard), world(sources=4))
    assert [item.source_id for item in plan.actions] == ["source-4", "source-3"]


def test_a_busy_radio_leaves_the_answer_to_another() -> None:
    radios = (source(1), source(2, channel_utilization=0.26))
    heard = (reception("source-1", snr_db=1.0), reception("source-2", snr_db=9.0))
    assert run(rule(), message(*heard), world(sources=radios)).actions[0].source_id == "source-1"


def test_a_message_outside_the_rule_is_not_a_run() -> None:
    other = message(reception(channel_index=3))
    assert plan_run(definition(), other, world(), PATTERNS.matches) is None
    scoped = rule(scope={"network_id": NETWORK, "source_ids": ["source-2"]})
    assert plan_run(definition(scoped), message(), world(), PATTERNS.matches) is None
    elsewhere = replace(message(), network_id="network-two")
    assert plan_run(definition(), elsewhere, world(), PATTERNS.matches) is None


def test_missing_text_is_unknown_and_never_matches() -> None:
    plan = run(rule(), message(text=None))
    assert (plan.outcome, plan.reason) == ("no_match", "condition_unknown")
    negated = {"kind": "not", "item": compare("message_text", "matches", text="ping")}
    assert run(rule(conditions=conditions(negated)), message(text=None)).outcome == "no_match"


def test_an_old_measurement_is_unknown() -> None:
    value = rule(
        conditions=conditions(
            compare("metric", "at_most", metric="battery_level", number=0.2, max_age_seconds=600)
        )
    )
    fresh = node(metrics={"battery_level": Measurement(0.1, NOW - timedelta(minutes=5))})
    old = node(metrics={"battery_level": Measurement(0.1, NOW - timedelta(minutes=11))})
    assert run(value, message(), world(nodes=(fresh,))).outcome == "acted"
    assert run(value, message(), world(nodes=(old,))).reason == "condition_unknown"


def test_a_late_event_is_not_acted_on() -> None:
    late = message(at=NOW - timedelta(minutes=3))
    plan = run(rule(), late)
    assert (plan.outcome, plan.reason) == ("skipped", "stale_event")


def test_mqtt_only_input_needs_the_opt_in() -> None:
    event = message(reception(via_mqtt=True))
    assert run(rule(), event).reason == "mqtt_only_input"
    allowed = rule(policy=policy(cooldown_seconds=60, allow_mqtt_input=True))
    assert run(allowed, event).outcome == "acted"
    # A radio that heard the message only through MQTT does not answer beside an RF copy.
    mixed = message(reception("source-1", via_mqtt=True, snr_db=20.0), reception("source-2"))
    radios = (source(1), source(2, channel_utilization=0.9))
    assert run(rule(), mixed, world(sources=radios)).reason == "channel_utilization_high"


def test_mqtt_only_evidence_still_permits_a_notification() -> None:
    value = rule(
        trigger={"kind": "node_first_heard"},
        conditions=conditions(),
        actions=[
            {"kind": "notify", "title": "New node", "severity": "info"},
            request("trigger_node", operation="request_node_info"),
        ],
        policy=policy(),
    )
    event = RuleEvent("node_first_heard", "n", NETWORK, NOW, node_id="node-1", mqtt_only=True)
    plan = run(value, event)
    assert [(item.decision, item.reason) for item in plan.actions] == [
        ("apply", None),
        ("skip", "mqtt_only_input"),
    ]


def test_a_rule_result_never_starts_another_transmission() -> None:
    value = rule(
        trigger={"kind": "command_outcome", "outcomes": ["no_response"], "operations": []},
        conditions=conditions(),
        actions=[request("trigger_node")],
        policy=policy(),
    )
    event = RuleEvent("command_outcome", "c", NETWORK, NOW, node_id="node-1")
    assert run(value, event).outcome == "acted"
    assert run(value, replace(event, automated=True)).reason == "automation_loop"


def test_a_cooldown_names_its_end() -> None:
    until = NOW + timedelta(seconds=30)
    plan = run(rule(), message(), world(cooldowns={"rule": until}))
    assert (plan.outcome, plan.reason, plan.next_at) == ("skipped", "cooldown", until)
    expired = run(rule(), message(), world(cooldowns={"rule": NOW}))
    assert expired.cooldown_until == NOW + timedelta(seconds=60)


def test_a_lower_rate_limit_waits_for_enough_runs_to_leave_the_window() -> None:
    value = rule(policy=policy(cooldown_seconds=60, max_runs=2, max_runs_window_seconds=3600))
    state = world(acted_at=tuple(NOW - timedelta(minutes=age) for age in (50, 40, 20)))
    plan = run(value, message(), state)
    assert (plan.outcome, plan.reason, plan.next_at) == (
        "skipped",
        "rule_rate_limit",
        NOW + timedelta(minutes=20),
    )
    assert plan.actions == ()
    later = NOW + timedelta(minutes=20)
    assert run(value, message(at=later), replace(state, now=later)).outcome == "acted"
    cooling = replace(state, cooldowns={"rule": NOW + timedelta(seconds=30)})
    assert run(value, message(), cooling).reason == "cooldown"
    assert run(value, message(text="hello"), state).outcome == "no_match"


def test_forged_senders_cannot_avoid_the_airtime_budget() -> None:
    value = rule(policy=policy(cooldown_seconds=60, cooldown_scope="node"))
    state = world(budgets=Budgets(3_000, 36_000))
    reasons: list[str | None] = []
    for index in range(1, 200):
        state = replace(state, now=NOW + timedelta(seconds=10 * index))
        forged = message(node_id=f"node-forged-{index}", packet_id=index, at=state.now)
        plan = run(value, forged, state)
        reasons.append(plan.reason)
        for action in plan.actions:
            state = record_send(state, action)
        # A sent command leaves the queue again before the next message.
        state = replace(state, sources=(source(1),))
    airtime = operation_airtime_ms(Operation.CHANNEL_TAPBACK, "LongFast", 4)
    assert reasons.count(None) == 3_000 // airtime
    assert reasons[-1] == "source_airtime_budget"


def test_the_network_budget_covers_every_radio_together() -> None:
    airtime = operation_airtime_ms(Operation.CHANNEL_TAPBACK, "LongFast", 4)
    earlier = replace(
        sent(Operation.TRACEROUTE, 30, ms=36_000 - airtime + 1), physical_id="!bbbbbb01"
    )
    plan = run(rule(), message(), world(recent=(earlier,)))
    assert (plan.reason, plan.next_at) == (
        "network_airtime_budget",
        NOW + timedelta(minutes=30),
    )


def test_traceroutes_above_the_limit_show_the_reason_and_the_next_time() -> None:
    nodes = tuple(node(index) for index in range(1, 4))
    value = scheduled(policy=policy(max_targets=3))
    plan = run(value, tick(), world(nodes=nodes))
    assert [(item.decision, item.reason) for item in plan.actions] == [
        ("send", None),
        ("skip", "source_interval"),
    ]
    assert plan.actions[1].next_at == NOW + timedelta(minutes=3)
    soon = run(value, tick(), world(nodes=nodes, recent=(sent(Operation.TRACEROUTE, 1),)))
    assert (soon.outcome, soon.reason) == ("skipped", "source_interval")
    assert soon.next_at == NOW + timedelta(minutes=2)


def test_each_target_keeps_its_own_interval() -> None:
    nodes = (node(1), node(2))
    recent = (sent(Operation.TRACEROUTE, 60, target=1),)
    plan = run(scheduled(), tick(), world(nodes=nodes, recent=recent))
    assert [item.target_id for item in plan.actions if item.decision == "send"] == ["node-2"]
    alone = run(scheduled(), tick(), world(recent=recent))
    assert (alone.reason, alone.next_at) == ("target_interval", NOW + timedelta(hours=2))


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"conflicted": True}, "target_identity_conflict"),
        ({"protocol": "meshcore"}, "meshcore_operation_unproven"),
        ({"last_heard_at": NOW - timedelta(days=2)}, "target_not_heard_recently"),
        ({"last_heard_at": None}, "target_not_heard_recently"),
        ({"mqtt_only": True}, "no_command_radio_selected"),
    ],
)
def test_an_unsuitable_target_is_not_asked(change: dict[str, Any], reason: str) -> None:
    plan = run(scheduled(), tick(), world(nodes=(node(1, **change),)))
    assert (plan.outcome, plan.reason) == ("skipped", reason)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"reason": "no_verified_radio_session"}, "no_verified_radio_session"),
        ({"channels": (1,)}, "radio_channel_disabled"),
        ({"hop_limit": None}, "configured_hop_limit_unknown"),
        ({"channel_utilization": 0.2501}, "channel_utilization_high"),
        ({"held_until": NOW + timedelta(minutes=1)}, "duty_cycle_hold"),
        ({"waiting_automated": 10}, "automation_queue_full"),
    ],
)
def test_a_radio_that_cannot_send_explains_why(change: dict[str, Any], reason: str) -> None:
    assert run(scheduled(), tick(), world(sources=(source(1, **change),))).reason == reason


def test_a_hop_limit_never_exceeds_the_radio() -> None:
    value = scheduled(actions=[request(hop_limit=4)])
    assert run(value, tick()).reason == "hop_limit_above_configured"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"automation_paused": True}, "automation_paused"),
        ({"transmissions_paused": True}, "transmissions_paused"),
        ({"fixture_mode": True}, "fixture_source_active"),
    ],
)
def test_a_pause_stops_every_transmission(change: dict[str, Any], reason: str) -> None:
    assert run(scheduled(), tick(), world(**change)).reason == reason
    assert run(rule(), message(), world(**change)).reason == reason


def test_a_channel_limit_of_exactly_one_quarter_is_allowed() -> None:
    state = world(sources=(source(1, channel_utilization=0.25),))
    assert run(scheduled(), tick(), state).outcome == "acted"


def test_a_retry_passes_the_same_limits() -> None:
    parsed = definition(scheduled(policy=policy(max_attempts=2)))
    recent = (sent(Operation.TRACEROUTE, 15, target=1),)
    planned = plan_retry(parsed, 0, "node-1", world(recent=recent))
    assert planned is not None
    assert (planned.decision, planned.reason) == ("skip", "target_interval")
    assert plan_retry(definition(rule()), 0, "node-1", world()) is None


def test_an_unknown_preset_is_charged_as_the_slowest() -> None:
    known = [
        operation_airtime_ms(Operation.TRACEROUTE, name)
        for name in ("ShortTurbo", "LongFast", "LongSlow")
    ]
    unknown = operation_airtime_ms(Operation.TRACEROUTE, None)
    assert known == sorted(known) and known[-1] < unknown
    assert operation_airtime_ms(Operation.TRACEROUTE, "Custom") == unknown


def test_the_airtime_formula_matches_a_published_example() -> None:
    from bunnyui.domain.airtime import Modem, packet_airtime_ms

    # 16 header bytes and 4 payload bytes at SF7, 125 kHz, and 4/5. A calculator gives
    # 56.6 ms with an 8-symbol preamble. Eight more symbols add 8.2 ms.
    assert packet_airtime_ms(4, Modem(7, 125_000, 5)) in range(64, 67)


def test_the_daily_estimate_is_the_smallest_limit() -> None:
    budgets = Budgets(18_000, 36_000)
    hourly = scheduled(trigger={"kind": "interval", "every_seconds": 3600})
    estimate = estimate_daily(definition(hourly), budgets, ("LongFast",))
    assert (estimate.sends, estimate.limited_by) == (24, "schedule")
    fast = scheduled(trigger={"kind": "interval", "every_seconds": 60})
    limited = estimate_daily(definition(fast), budgets, ("LongFast",))
    assert limited.sends < 480 and limited.limited_by == "budget"
    by_node = rule(policy=policy(cooldown_seconds=60, cooldown_scope="node"))
    assert estimate_daily(definition(by_node), budgets, ("LongFast",)).limited_by == "budget"
    notify = rule(actions=[{"kind": "notify", "title": "Heard", "severity": "info"}])
    assert estimate_daily(definition(notify), budgets, ("LongFast",)).sends == 0


@pytest.mark.parametrize(("window", "runs"), [(3600, 48), (86_400, 2)])
def test_a_rate_limit_bounds_events_without_a_whole_rule_cooldown(window: int, runs: int) -> None:
    value = rule(
        policy=policy(
            cooldown_seconds=60, cooldown_scope="node", max_runs=2, max_runs_window_seconds=window
        )
    )
    estimate = estimate_daily(definition(value), Budgets(18_000, 36_000), ("LongFast",))
    assert (estimate.sends, estimate.limited_by) == (runs, "rate_limit")


def test_daily_budget_uses_the_smaller_network_or_combined_radio_limit() -> None:
    budgets = Budgets(18000, 36000)
    for radios in (1, 2, 3):
        estimate = estimate_daily(definition(), budgets, ("LongFast",) * radios)
        assert estimate.daily_budget_ms == 432000 * min(radios, 2)
