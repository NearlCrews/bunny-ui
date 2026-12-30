"""A preview uses the engine's planner and shows why each sample would or would not act."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from bunnyui.domain.rule_definition import RuleError
from bunnyui.domain.rule_events import Budgets
from bunnyui.domain.rule_preview import (
    PreviewSample,
    SampleReception,
    check_samples,
    preview_rule,
)

from backend.tests.rules.support import (
    NOW,
    PATTERNS,
    compare,
    definition,
    message_rule,
    node,
    policy,
    rule,
    scheduled,
    world,
)


def sample(label: str = "", **changes: Any) -> PreviewSample:
    values: dict[str, Any] = {
        "node_id": "node-1",
        "text": "ping",
        "receptions": (SampleReception("source-1", snr_db=5.0),),
        **changes,
    }
    return PreviewSample(label, **values)


def outcomes(value: dict[str, Any], *samples: PreviewSample, **changes: Any) -> list[Any]:
    result = preview_rule(definition(value), samples, world(**changes), PATTERNS.matches)
    return [(step.outcome, step.reason) for step in result.steps]


def test_each_kind_of_ignored_input_names_its_reason() -> None:
    assert outcomes(
        message_rule(),
        sample(),
        sample(),
        sample(packet_id=2, ingest_class="retained"),
        sample(packet_id=3, ingest_class="device_cache"),
        sample(packet_id=4, ingest_class="delayed"),
        sample(packet_id=5, possible_replay=True),
        sample(packet_id=6, receptions=(SampleReception("source-1", channel_index=1),)),
        sample(packet_id=7),
        sample(packet_id=8, after_seconds=61),
        sample(packet_id=9, text="hello", after_seconds=200),
    ) == [
        ("acted", None),
        ("ignored", "duplicate_input"),
        ("ignored", "retained_input"),
        ("ignored", "cached_input"),
        ("ignored", "delayed_input"),
        ("ignored", "replay_suppressed"),
        ("ignored", "outside_rule_scope"),
        ("skipped", "cooldown"),
        ("acted", None),
        ("no_match", "no_match"),
    ]


def test_forged_senders_reach_the_budget() -> None:
    samples = tuple(
        sample(node_id=f"node-{index}", packet_id=index, after_seconds=index * 10)
        for index in range(1, 11)
    )
    result = preview_rule(
        definition(message_rule(cooldown_scope="node")),
        samples,
        world(budgets=Budgets(2_000, 4_000)),
        PATTERNS.matches,
    )
    sent = [step for step in result.steps if step.outcome == "acted"]
    assert 0 < len(sent) < 10
    assert result.steps[-1].reason == "source_airtime_budget"
    assert result.airtime_before_ms == 0 and 0 < result.airtime_after_ms <= 2_000
    assert "node-10" in result.unknown_nodes and "node-1" not in result.unknown_nodes


def test_a_schedule_previews_its_next_occurrences() -> None:
    value = scheduled(trigger={"kind": "interval", "every_seconds": 60})
    state = world(nodes=(node(1, watched=True), node(2, watched=True)))
    result = preview_rule(definition(value), (), state, PATTERNS.matches)
    reasons = [step.reason for step in result.steps]
    assert reasons == [None, "source_interval", "source_interval", None, "target_interval"]
    assert (result.steps[1].at - result.steps[0].at).total_seconds() == 60


def test_clock_preview_evaluates_at_the_exact_scheduled_minute() -> None:
    value = scheduled(
        trigger={"kind": "clock", "at": "13:00", "timezone": "UTC", "days": list(range(7))},
        conditions={
            "kind": "group",
            "match": "all",
            "items": [compare("local_time", "between", start="13:00", end="13:01", timezone="UTC")],
        },
        actions=[{"kind": "notify", "title": "Time to check", "severity": "info"}],
    )
    result = preview_rule(
        definition(value), (), world(now=NOW.replace(microsecond=500_000)), PATTERNS.matches
    )
    assert result.steps[0].at == NOW.replace(hour=13)
    assert all(step.outcome == "acted" for step in result.steps)


def test_preview_counts_real_and_simulated_acts_and_ignores_other_samples() -> None:
    value = rule(
        actions=[{"kind": "notify", "title": "Heard a ping", "severity": "info"}],
        policy=policy(max_runs=2, max_runs_window_seconds=3600),
    )
    samples = (
        sample(packet_id=1, text="hello"),
        sample(packet_id=2),
        sample(packet_id=2),
        sample(packet_id=3, after_seconds=60),
        sample(packet_id=4, after_seconds=120),
        sample(packet_id=5, after_seconds=1800),
    )
    assert outcomes(value, *samples, acted_at=(NOW - timedelta(minutes=30),)) == [
        ("no_match", "no_match"),
        ("acted", None),
        ("ignored", "duplicate_input"),
        ("skipped", "rule_rate_limit"),
        ("skipped", "rule_rate_limit"),
        ("acted", None),
    ]


@pytest.mark.parametrize(
    "bad",
    [
        sample(text="x" * 241),
        sample(packet_id=0),
        sample(after_seconds=86_401),
        sample(label="x" * 121),
    ],
)
def test_samples_are_bounded(bad: PreviewSample) -> None:
    with pytest.raises(RuleError, match="invalid_sample"):
        check_samples((bad,))
    with pytest.raises(RuleError, match="too_many_samples"):
        check_samples((replace(bad),) * 21)
