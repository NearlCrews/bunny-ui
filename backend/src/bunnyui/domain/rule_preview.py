"""Evaluate a definition against sample events, with the planner that the engine uses.

A preview reads the present state and changes nothing. It follows the engine's order: the
rules for input, one evaluation for each logical event, and then the limits. Each planned
send counts toward the limits of the samples after it, so a flood shows where it stops.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Literal

from bunnyui.domain.rule_codec import storable_text
from bunnyui.domain.rule_conditions import TextMatcher
from bunnyui.domain.rule_definition import (
    ClockTrigger,
    IntervalTrigger,
    MessageTrigger,
    RuleDefinition,
    RuleError,
)
from bunnyui.domain.rule_events import (
    MAX_RECEPTIONS,
    MessageFacts,
    Reception,
    RuleEvent,
    World,
    input_refusal,
)
from bunnyui.domain.rule_limits import airtime_used
from bunnyui.domain.rule_planning import RunPlan, plan_run, record_send
from bunnyui.domain.rule_schedule import next_occurrence

MAX_SAMPLES = 20
MAX_SAMPLE_TEXT = 240
type SampleClass = Literal["live", "retained", "device_cache", "delayed", "import"]


@dataclass(frozen=True)
class SampleReception:
    source_id: str
    channel_index: int = 0
    via_mqtt: bool = False
    snr_db: float | None = None
    rssi_dbm: float | None = None
    hops_away: int | None = None


@dataclass(frozen=True)
class PreviewSample:
    """One fictional event. A second sample with the same node and packet is a duplicate."""

    label: str = ""
    # The node that sends, or whose state changes.
    node_id: str | None = None
    source_id: str | None = None
    packet_id: int = 1
    text: str | None = field(default=None, repr=False)
    receptions: tuple[SampleReception, ...] = ()
    ingest_class: SampleClass = "live"
    possible_replay: bool = False
    mqtt_only: bool = False
    # Seconds after the preview starts, to see when a cooldown or limit ends.
    after_seconds: int = 0


@dataclass(frozen=True)
class PreviewStep:
    label: str
    at: datetime
    # `ignored` means that ingestion would not give this event to any rule.
    outcome: Literal["acted", "skipped", "no_match", "ignored"]
    reason: str | None
    plan: RunPlan | None


@dataclass(frozen=True)
class RulePreview:
    steps: tuple[PreviewStep, ...]
    # Estimated airtime in the last hour, before and after the samples.
    airtime_before_ms: int
    airtime_after_ms: int
    # Nodes that the samples name but no source knows.
    unknown_nodes: tuple[str, ...]


def _texts(sample: PreviewSample) -> list[str]:
    values = (sample.label, sample.text, sample.node_id, sample.source_id)
    heard = [item.source_id for item in sample.receptions]
    return [*(value for value in values if value is not None), *heard]


def check_samples(samples: tuple[PreviewSample, ...]) -> None:
    if len(samples) > MAX_SAMPLES:
        raise RuleError("too_many_samples")
    for sample in samples:
        if (
            len(sample.label) > 120
            or not all(map(storable_text, _texts(sample)))
            or len((sample.text or "").encode()) > MAX_SAMPLE_TEXT
            or len(sample.receptions) > MAX_RECEPTIONS
            or not 0 <= sample.after_seconds <= 86_400
            or not 0 < sample.packet_id < 2**32
        ):
            raise RuleError("invalid_sample")


def _event(definition: RuleDefinition, sample: PreviewSample, at: datetime) -> RuleEvent:
    network, kind = definition.scope.network_id, definition.trigger.kind
    if not isinstance(definition.trigger, MessageTrigger):
        key = f"{kind}:{sample.node_id or sample.source_id or ''}:{sample.packet_id}"
        return RuleEvent(
            kind,
            key,
            network,
            at,
            node_id=sample.node_id,
            source_id=sample.source_id,
            mqtt_only=sample.mqtt_only,
        )
    receptions = tuple(
        Reception(
            item.source_id,
            item.channel_index,
            item.via_mqtt,
            item.snr_db,
            item.rssi_dbm,
            item.hops_away,
            sample.text,
        )
        for item in sample.receptions
    )
    return RuleEvent(
        kind,
        f"message:{sample.node_id or ''}:{sample.packet_id}",
        network,
        at,
        node_id=sample.node_id,
        message=MessageFacts(sample.packet_id, receptions),
    )


def _scheduled(definition: RuleDefinition, world: World, count: int) -> list[PreviewSample]:
    """Use the next occurrences of a schedule as its samples."""
    trigger = definition.trigger
    if not isinstance(trigger, IntervalTrigger | ClockTrigger):
        return []
    samples: list[PreviewSample] = []
    at = next_occurrence(trigger, world.now, previous=None)
    for index in range(count):
        seconds = int((at - world.now).total_seconds())
        samples.append(PreviewSample(packet_id=index + 1, after_seconds=seconds))
        at = next_occurrence(trigger, at, previous=at)
    return samples


def preview_rule(
    definition: RuleDefinition,
    samples: tuple[PreviewSample, ...],
    world: World,
    matches: TextMatcher,
    *,
    occurrences: int = 5,
) -> RulePreview:
    start, before = world.now, airtime_used(world.recent, world.now)
    chosen = _scheduled(definition, world, occurrences) or sorted(
        samples, key=lambda item: item.after_seconds
    )
    seen: set[str] = set()
    steps: list[PreviewStep] = []
    for sample in chosen:
        at = start + timedelta(seconds=sample.after_seconds)
        world = replace(world, now=at)
        event = _event(definition, sample, at)
        refusal = input_refusal(
            sample.ingest_class,
            possible_replay=sample.possible_replay,
            counts_as_traffic=True,
        )
        if refusal is not None or event.key in seen:
            reason = refusal.value if refusal is not None else "duplicate_input"
            steps.append(PreviewStep(sample.label, at, "ignored", reason, None))
            continue
        seen.add(event.key)
        plan = plan_run(definition, event, world, matches)
        if plan is None:
            steps.append(PreviewStep(sample.label, at, "ignored", "outside_rule_scope", None))
            continue
        for action in plan.actions:
            world = record_send(world, action)
        if plan.outcome == "acted" and definition.policy.max_runs:
            world = replace(world, acted_at=(*world.acted_at, at))
        if plan.cooldown_key is not None and plan.cooldown_until is not None:
            cooldowns: Mapping[str, datetime] = {
                **world.cooldowns,
                plan.cooldown_key: plan.cooldown_until,
            }
            world = replace(world, cooldowns=cooldowns)
        steps.append(PreviewStep(sample.label, at, plan.outcome, plan.reason, plan))
    named = {sample.node_id for sample in chosen if sample.node_id is not None}
    return RulePreview(
        tuple(steps),
        before,
        airtime_used(world.recent, world.now),
        tuple(sorted(named - set(world.nodes))),
    )
