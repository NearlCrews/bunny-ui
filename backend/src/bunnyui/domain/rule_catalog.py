"""What a rule can contain, for editors that must not repeat these limits themselves."""

from dataclasses import dataclass

from bunnyui.domain.command_routing import DIAGNOSTICS, MAX_TEXT_BYTES
from bunnyui.domain.rule_checks import MIN_INTERVAL, MIN_MESSAGE_COOLDOWN, MIN_RETRY_DELAY
from bunnyui.domain.rule_definition import (
    COMMAND_OUTCOMES,
    FIELD_OPERATORS,
    MAX_ACTIONS,
    MAX_CONDITION_DEPTH,
    MAX_CONDITIONS,
    MAX_NAME,
    MAX_PATTERN,
    MAX_RUNS,
    MAX_TITLE,
    MESSAGE_FIELDS,
    METRICS,
)
from bunnyui.domain.rule_limits import (
    MAX_NETWORK_BUDGET_MS,
    MAX_SOURCE_BUDGET_MS,
    MIN_BUDGET_MS,
)
from bunnyui.domain.rule_templates import TEMPLATES, RuleTemplate


@dataclass(frozen=True)
class FieldOption:
    field: str
    operators: tuple[str, ...]
    needs_message: bool


@dataclass(frozen=True)
class MetricOption:
    name: str
    unit: str


@dataclass(frozen=True)
class Unsupported:
    """A feature that people expect here, and the stable reason why it is absent."""

    feature: str
    reason: str


@dataclass(frozen=True)
class RuleLimits:
    name_characters: int
    pattern_characters: int
    reply_bytes: int
    title_characters: int
    conditions: int
    condition_depth: int
    actions: int
    interval_seconds: int
    message_cooldown_seconds: int
    retry_delay_seconds: int
    min_budget_ms: int
    max_source_budget_ms: int
    max_network_budget_ms: int
    max_runs: int


@dataclass(frozen=True)
class ChannelOption:
    """The name that a connected radio gives a channel. Two radios can name one differently."""

    network_id: str
    index: int
    name: str


@dataclass(frozen=True)
class RuleRadio:
    """An enabled direct Meshtastic radio and its reported setting, when known."""

    id: str
    network_id: str
    hop_limit: int | None


@dataclass(frozen=True)
class RuleCatalog:
    fields: tuple[FieldOption, ...]
    metrics: tuple[MetricOption, ...]
    operations: tuple[str, ...]
    outcomes: tuple[str, ...]
    limits: RuleLimits
    templates: tuple[RuleTemplate, ...]
    unsupported: tuple[Unsupported, ...]
    channels: tuple[ChannelOption, ...] = ()
    radios: tuple[RuleRadio, ...] = ()


CATALOG = RuleCatalog(
    fields=tuple(
        FieldOption(field.value, operators, field in MESSAGE_FIELDS)
        for field, operators in FIELD_OPERATORS.items()
    ),
    metrics=tuple(MetricOption(name, unit) for name, unit in METRICS.items()),
    operations=tuple(sorted(item.value for item in DIAGNOSTICS)),
    outcomes=COMMAND_OUTCOMES,
    limits=RuleLimits(
        name_characters=MAX_NAME,
        pattern_characters=MAX_PATTERN,
        reply_bytes=MAX_TEXT_BYTES,
        title_characters=MAX_TITLE,
        conditions=MAX_CONDITIONS,
        condition_depth=MAX_CONDITION_DEPTH,
        actions=MAX_ACTIONS,
        interval_seconds=int(MIN_INTERVAL.total_seconds()),
        message_cooldown_seconds=int(MIN_MESSAGE_COOLDOWN.total_seconds()),
        retry_delay_seconds=int(MIN_RETRY_DELAY.total_seconds()),
        min_budget_ms=MIN_BUDGET_MS,
        max_source_budget_ms=MAX_SOURCE_BUDGET_MS,
        max_network_budget_ms=MAX_NETWORK_BUDGET_MS,
        max_runs=MAX_RUNS,
    ),
    templates=TEMPLATES,
    unsupported=(
        Unsupported("time_synchronization", "remote_administration_unavailable"),
        Unsupported("key_maintenance", "remote_administration_unavailable"),
        Unsupported("remote_administration", "remote_administration_unavailable"),
        Unsupported("node_deletion", "node_deletion_unavailable"),
        Unsupported("external_enrichment", "external_provider_unavailable"),
        Unsupported("meshcore_transmission", "meshcore_operation_unproven"),
        Unsupported("meshcore_message_trigger", "meshcore_input_unavailable"),
        Unsupported("reception_rules", "logical_events_only"),
        Unsupported("direct_message", "direct_messages_unavailable"),
    ),
)
