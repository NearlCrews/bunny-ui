"""Bounded public views of rules, their runs, their settings, and the Attention list."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from bunnyui.domain.rule_definition import RuleDefinition, RuleIssue
from bunnyui.domain.rule_events import World
from bunnyui.domain.rule_planning import DailyEstimate

MAX_RULES = 100
MAX_RUN_PAGE = 100

type RuleStatus = Literal["disabled", "enabled", "paused"]
type RunFilter = Literal["all", "acted", "skipped"]
type RuleOrigin = Literal["custom", "template", "generated"]


@dataclass(frozen=True)
class RunBrief:
    id: str
    outcome: str
    reason: str | None
    started_at: datetime
    target_name: str | None
    operation: str | None


@dataclass(frozen=True)
class RuleSummary:
    id: str
    revision: int
    origin: RuleOrigin
    status: RuleStatus
    # What runs, or the draft of a rule that was never enabled.
    name: str
    network_id: str
    trigger_kind: str
    transmits: bool
    active_version: int | None
    # The saved draft differs from the version that runs.
    draft_changed: bool
    next_run_at: datetime | None
    last_run: RunBrief | None
    runs_in_window: int
    # Evaluations whose conditions did not match. They have no run record of their own.
    unmatched: int
    unmatched_at: datetime | None
    unmatched_reason: str | None
    updated_at: datetime


@dataclass(frozen=True)
class StoredRule:
    """A rule as storage holds it, before the service adds what enabling it needs."""

    summary: RuleSummary
    draft: RuleDefinition
    active: RuleDefinition | None


@dataclass(frozen=True)
class RuleCheck:
    """Whether a definition can be enabled, and what enabling it allows it to do."""

    issues: tuple[RuleIssue, ...]
    permissions: tuple[str, ...]
    missing_permissions: tuple[str, ...]
    estimate: DailyEstimate


@dataclass(frozen=True)
class RuleDetail:
    summary: RuleSummary
    draft: RuleDefinition
    active: RuleDefinition | None
    check: RuleCheck


@dataclass(frozen=True)
class RuleVersion:
    rule_id: str
    version: int
    definition: RuleDefinition
    enabled_at: datetime
    enabled_by: str


@dataclass(frozen=True)
class RuleAttempt:
    """One action of a run. `outcome` is the final state of its command, when it has one."""

    id: str
    position: int
    number: int
    kind: str
    decision: str
    reason: str | None
    next_at: datetime | None
    at: datetime
    operation: str | None
    source_id: str | None
    source_name: str | None
    target_id: str | None
    target_name: str | None
    target_native_id: str | None
    channel_index: int | None
    airtime_ms: int
    command_id: str | None
    outcome: str | None
    outcome_reason: str | None
    retry_at: datetime | None


@dataclass(frozen=True)
class RuleRun:
    id: str
    rule_id: str
    version: int
    trigger_kind: str
    occurred_at: datetime
    started_at: datetime
    outcome: str
    reason: str | None
    next_at: datetime | None
    # More than 1 only for a summary of runs that were not recorded one by one.
    repeated: int
    facts: Mapping[str, Any]
    attempts: tuple[RuleAttempt, ...]


@dataclass(frozen=True)
class RunPage:
    """Runs from newest to oldest. Pass `next_after` back to continue."""

    runs: tuple[RuleRun, ...]
    next_after: str | None
    acted_24h: int
    skipped_24h: int
    # An older or partially overlapping summary makes both counts lower bounds.
    counts_incomplete: bool


@dataclass(frozen=True)
class BudgetUse:
    """Estimated automated airtime of one radio or network in the last hour."""

    kind: Literal["radio", "network"]
    id: str
    used_ms: int
    budget_ms: int
    name: str | None = None


@dataclass(frozen=True)
class AutomationSettings:
    revision: int
    automation_paused: bool
    transmissions_paused: bool
    source_budget_ms: int
    network_budget_ms: int
    # Set while schedules wait because the system clock moved back.
    clock_paused_at: datetime | None
    latest_seen_at: datetime | None
    # The last completed step of the engine.
    ticked_at: datetime | None
    dropped_signals: int
    usage: tuple[BudgetUse, ...]


@dataclass(frozen=True)
class SettingsChange:
    automation_paused: bool
    source_budget_ms: int
    network_budget_ms: int
    # Continue schedules from the present clock, although it is behind an earlier time.
    accept_clock: bool = False


@dataclass(frozen=True)
class AttentionItem:
    """A notice that a person can acknowledge, or a problem that ends by itself."""

    id: str
    kind: str
    severity: Literal["info", "warning", "critical"]
    title: str
    # A stable reason for a present problem. The interface explains it.
    reason: str | None
    first_at: datetime | None
    latest_at: datetime | None
    count: int
    can_acknowledge: bool
    rule_id: str | None = None
    rule_name: str | None = None
    node_id: str | None = None
    node_name: str | None = None
    source_id: str | None = None
    source_name: str | None = None


@dataclass(frozen=True)
class Attention:
    items: tuple[AttentionItem, ...]
    total: int
    # An upgrade added the default alerts switched off, and nobody answered yet.
    alerts_offer: bool = False


@dataclass(frozen=True)
class RuleContext:
    """The stored facts that a check or a preview of one definition needs."""

    issues: tuple[RuleIssue, ...]
    world: World
