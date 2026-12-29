"""Questions to a model: their states, their fixed limits, and what they can cost at most.

Amounts are whole millionths of a US dollar. A price that is unknown, or a use that nobody
reported, always counts as the highest possible amount.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.analysis_answers import Answer
from bunnyui.domain.analysis_evidence import Evidence
from bunnyui.domain.outbound import Aliases, plain
from bunnyui.domain.workspace import TimeRange, WorkspaceFilters

MICRO = 1_000_000
MAX_QUESTION = 1_000
MAX_TURNS, MAX_TOOL_CALLS, MAX_REPAIRS = 6, 12, 1
# A token has at least one byte, so this also limits the input to fewer than 100,000 tokens.
# Some models are more expensive above that.
MAX_PAYLOAD_BYTES = 96_000
# What a provider adds to a request by itself, such as the instructions for tools.
OVERHEAD_TOKENS = 2_000
MAX_OUTPUT_TOKENS = 6_000
RUN_TIME = timedelta(minutes=5)
# One request to the provider can take this long.
REQUEST_TIME = timedelta(seconds=100)
PREVIEW_LIFETIME = timedelta(minutes=30)
THREAD_LIFETIME = timedelta(days=90)
MAX_ACTIVE_RUNS, MAX_OWN_ACTIVE_RUNS = 6, 2
MAX_THREADS, MAX_THREAD_RUNS, MAX_DRAFTS = 200, 20, 5
# How many earlier questions of a thread go along with a new one.
CONTEXT_RUNS = 3
OWNER = "owner"


class RunState(StrEnum):
    # A preview that nobody has sent.
    DRAFT = "draft"
    # A request waits for the process that holds the key.
    QUEUED = "queued"
    # The model has the request.
    ASKING = "asking"
    # A reply arrived. BunnyUI calculates, or checks the answer.
    WORKING = "working"
    COMPLETED = "completed"
    # It ended without a usable answer. The calculated facts remain.
    INCOMPLETE = "incomplete"
    CANCELED = "canceled"
    FAILED = "failed"


ACTIVE = (RunState.QUEUED, RunState.ASKING, RunState.WORKING)


class TurnState(StrEnum):
    READY = "ready"
    SENT = "sent"
    ANSWERED = "answered"
    FAILED = "failed"


class SpendingPurpose(StrEnum):
    QUESTION = "question"
    SUMMARY = "summary"


class KeyState(StrEnum):
    MISSING = "missing"
    UNCHECKED = "unchecked"
    USABLE = "usable"
    REFUSED = "refused"
    # A key without a spending limit is refused, because it is the second control of the cost.
    NO_LIMIT = "no_limit"
    EXHAUSTED = "exhausted"
    UNREACHABLE = "unreachable"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class ModelProfile:
    """One checked model. Its prices are upper limits that each request also states."""

    id: str
    name: str
    # Millionths of a dollar for a million tokens.
    input_price: int
    output_price: int
    # The highest price of an input token, which includes writing it to a cache.
    input_ceiling: int
    checked: str

    def worst_case(self, payload_bytes: int, output_tokens: int = MAX_OUTPUT_TOKENS) -> int:
        tokens = payload_bytes + OVERHEAD_TOKENS
        return _up(tokens * self.input_ceiling + output_tokens * self.output_price)


def _up(value: int) -> int:
    return -(-value // MICRO)


def _profile(id: str, name: str, prompt: float, completion: float) -> ModelProfile:
    return ModelProfile(
        id,
        name,
        round(prompt * MICRO),
        round(completion * MICRO),
        round(prompt * 1.25 * MICRO),
        "2026-12-25",
    )


# Checked against the public catalog and the endpoints of each model on December 25, 2026.
# A model stays here only while its answers pass scripts/evaluate_analysis.py and a person has read
# them. Claude Haiku 5.5 left the list: it wrote false statements that no check can recognize.
MODELS: Mapping[str, ModelProfile] = {
    profile.id: profile
    for profile in (
        _profile("anthropic/claude-sonnet-5.6", "Claude Sonnet 5.6", 2.0, 10.0),
        _profile("openai/gpt-6.2-sol", "GPT-6.2 Sol", 2.0, 10.0),
    )
}
DEFAULT_MODEL = "anthropic/claude-sonnet-5.6"
_KEY = re.compile(r"sk-or-v1-[A-Za-z0-9]{32,128}")
MAX_KEY = 200


def provider_key(value: str) -> str:
    """Validate the form of the key, and never repeat its value in an error."""
    key = value.strip()
    if len(key) > MAX_KEY or _KEY.fullmatch(key) is None:
        raise AnalysisError("invalid_provider_key")
    return key


@dataclass(frozen=True)
class Budgets:
    """The most that one question, one day, and one month (UTC) can cost."""

    run: int = MICRO
    day: int = 5 * MICRO
    month: int = 25 * MICRO

    def __post_init__(self) -> None:
        if not 10_000 <= self.run <= self.day <= self.month <= 1_000 * MICRO:
            raise AnalysisError("invalid_budget")


@dataclass(frozen=True)
class KeyStatus:
    """What the provider says about the key. It never contains the key or a part of it."""

    state: KeyState = KeyState.MISSING
    limit: int | None = None
    remaining: int | None = None
    # How often the limit starts again, such as "monthly".
    resets: str | None = None
    expires_at: datetime | None = None
    # Whether the account itself permits only endpoints without retention.
    retention_enforced: bool | None = None
    checked_at: datetime | None = None

    def at(self, now: datetime) -> KeyStatus:
        """Return the status at this moment. A key can expire between two checks."""
        expired = self.expires_at is not None and self.expires_at <= now
        return replace(self, state=KeyState.REFUSED) if expired and self.usable else self

    @property
    def usable(self) -> bool:
        return self.state is KeyState.USABLE


@dataclass(frozen=True)
class ProviderSettings:
    revision: int = 0
    enabled: bool = False
    model: str = DEFAULT_MODEL
    budgets: Budgets = field(default_factory=Budgets)
    key: KeyStatus = field(default_factory=KeyStatus)

    def __post_init__(self) -> None:
        if self.model not in MODELS:
            raise AnalysisError("unknown_model")

    @property
    def profile(self) -> ModelProfile:
        return MODELS[self.model]


@dataclass(frozen=True)
class Spending:
    """What the questions of this day and month cost, or can still cost."""

    day: int = 0
    month: int = 0


def blocked(
    settings: ProviderSettings, spending: Spending, now: datetime, *, fixture_mode: bool
) -> str | None:
    """Return why no question can start now. The authored replay asks a scripted model."""
    if reason := provider_blocked(settings, now, fixture_mode=fixture_mode):
        return reason
    if (
        spending.day + settings.budgets.run > settings.budgets.day
        or spending.month + settings.budgets.run > settings.budgets.month
    ):
        return "analysis_budget_exhausted"
    return None


def provider_blocked(
    settings: ProviderSettings, now: datetime, *, fixture_mode: bool
) -> str | None:
    """The provider policy shared by questions and scheduled summaries."""
    if not fixture_mode:
        if settings.key.state is KeyState.MISSING:
            return "provider_not_configured"
        if not settings.enabled:
            return "analysis_disabled"
        if not settings.key.at(now).usable:
            return "provider_key_unusable"
    return None


def question(value: str) -> str:
    text = plain(value)
    if not 1 <= len(text) <= MAX_QUESTION:
        raise AnalysisError("invalid_question")
    return text


@dataclass(frozen=True)
class RunScope:
    """What a question is about. The cutoff never moves while a run works."""

    window: TimeRange
    cutoff: datetime
    filters: WorkspaceFilters = field(default_factory=WorkspaceFilters)
    transmitter: str | None = None
    receiver: str | None = None

    def __post_init__(self) -> None:
        if (self.transmitter is None) != (self.receiver is None):
            raise AnalysisError("invalid_link")


@dataclass(frozen=True)
class Turn:
    number: int
    state: TurnState
    # The exact text that leaves, or left.
    payload: str
    worst_case: int
    cost: int | None = None
    code: str | None = None
    reply: dict[str, Any] | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    # The provider that served the request, as the reply names it.
    served_by: str | None = None
    generation_id: str | None = None
    # When it left. Unset for a request that was stopped before that.
    sent_at: datetime | None = None
    answered_at: datetime | None = None


@dataclass(frozen=True)
class Run:
    id: str
    thread_id: str
    position: int
    state: RunState
    code: str | None
    actor_id: str
    # As the person typed it, and as it left.
    question: str
    asked: str
    # How many values without an alias the filter took out of the question.
    removed: int
    scope: RunScope
    model: str
    reserved: int
    created_at: datetime
    started_at: datetime | None = None
    deadline_at: datetime | None = None
    finished_at: datetime | None = None
    evidence: Evidence = field(default_factory=Evidence)
    answer: Answer | None = None
    # Why the last answer was refused.
    problems: tuple[str, ...] = ()
    tool_calls: int = 0
    repairs: int = 0
    # How often a runner took the present reply. Only the latest one can store its result.
    attempts: int = 0
    turns: tuple[Turn, ...] = ()

    @property
    def cost(self) -> int:
        """What the run has cost so far. A request without a reported cost counts in full."""
        return sum(
            turn.worst_case if turn.cost is None else turn.cost
            for turn in self.turns
            if turn.state is not TurnState.READY
        )


@dataclass(frozen=True)
class Thread:
    id: str
    owner: str
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
    aliases: Aliases
    runs: tuple[Run, ...] = ()


@dataclass(frozen=True)
class ThreadSummary:
    id: str
    question: str
    state: RunState
    runs: int
    created_at: datetime
    updated_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class Reply:
    """What a provider returned for one request."""

    message: dict[str, Any]
    # Unknown when the provider reports no usable amount.
    cost: int | None
    input_tokens: int | None = None
    output_tokens: int | None = None
    model: str | None = None
    served_by: str | None = None
    generation_id: str | None = None
    finish_reason: str | None = None


class ModelError(Exception):
    """A request failed. The code is stable, and contains neither the key nor an answer."""

    def __init__(
        self,
        code: str,
        *,
        charged: bool,
        retry: bool = False,
        after: float = 0.0,
        sent: bool = True,
    ) -> None:
        super().__init__(code)
        self.code = code
        # Whether the provider can still charge for it.
        self.charged = charged
        # Whether it can be sent again, and after how many seconds.
        self.retry, self.after = retry, after
        # Whether any part of it can have left.
        self.sent = sent


@dataclass(frozen=True)
class NextStep:
    """What follows a reply: another request, or the end of the run."""

    state: RunState
    evidence: Evidence
    aliases: Aliases
    tool_calls: int
    repairs: int
    payload: str | None = None
    worst_case: int = 0
    code: str | None = None
    answer: Answer | None = None
    problems: tuple[str, ...] = ()
