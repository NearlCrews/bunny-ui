"""Definitions, periods, and durable outcomes for scheduled summaries."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.analysis_runs import MICRO
from bunnyui.domain.outbound import plain
from bunnyui.domain.rule_definition import IntervalTrigger, local_time, time_zone
from bunnyui.domain.rule_schedule import Schedule, next_occurrence

DEFAULT_SUMMARY_LIMIT = 5 * MICRO
SUMMARY_HISTORY = timedelta(days=90)
MAX_PERIOD = timedelta(days=7)
SOURCE_RECOVERY = timedelta(minutes=10)
MAX_CONVERSATIONS = 20
MAX_REQUESTS = 6


class SummaryKind(StrEnum):
    HEALTH = "health"
    CHANNELS = "channels"
    DIRECT = "direct"


CONVERSATION_SUMMARIES = (SummaryKind.CHANNELS, SummaryKind.DIRECT)


class SummaryState(StrEnum):
    PREPARING = "preparing"
    QUEUED = "queued"
    ASKING = "asking"
    WORKING = "working"
    COMPLETED = "completed"
    EMPTY = "nothing_new"
    INCOMPLETE = "incomplete"
    WAITING = "waiting"
    STOPPED = "stopped"
    FAILED = "failed"
    DELETED = "deleted"
    EXPIRED = "expired"


ACTIVE_SUMMARIES = (
    SummaryState.PREPARING,
    SummaryState.QUEUED,
    SummaryState.ASKING,
    SummaryState.WORKING,
)


def summary_scopes(kind: SummaryKind, *, sending: bool = True) -> frozenset[str]:
    scopes = {"observe:read", "analysis:use"}
    if sending:
        scopes.add("analysis:cloud")
    if kind is not SummaryKind.HEALTH:
        scopes.add("messages:read")
    return frozenset(scopes)


@dataclass(frozen=True)
class SummaryDefinition:
    name: str
    kind: SummaryKind
    trigger: Schedule
    conversations: tuple[str, ...] = ()
    open_questions_only: bool = False

    def __post_init__(self) -> None:
        name = plain(self.name).strip()
        if not 1 <= len(name) <= 100:
            raise AnalysisError("invalid_summary_name")
        object.__setattr__(self, "name", name)
        if (
            len(self.conversations) > MAX_CONVERSATIONS
            or len(set(self.conversations)) != len(self.conversations)
            or any(not 1 <= len(id) <= 36 for id in self.conversations)
        ):
            raise AnalysisError("invalid_summary_conversations")
        if self.kind is SummaryKind.CHANNELS and not self.conversations:
            raise AnalysisError("summary_channels_required")
        if self.kind is SummaryKind.HEALTH and (self.conversations or self.open_questions_only):
            raise AnalysisError("invalid_health_summary_scope")
        self._check_trigger()

    def _check_trigger(self) -> None:
        trigger = self.trigger
        if isinstance(trigger, IntervalTrigger):
            if not 3600 <= trigger.every_seconds <= int(MAX_PERIOD.total_seconds()):
                raise AnalysisError("invalid_summary_interval")
            return
        local_time(trigger.at)
        time_zone(trigger.timezone)
        if (
            not trigger.days
            or any(not 0 <= day <= 6 for day in trigger.days)
            or len(set(trigger.days)) != len(trigger.days)
        ):
            raise AnalysisError("invalid_summary_days")


def first_period(trigger: Schedule, scheduled_at: datetime) -> datetime:
    """One actual occurrence back, including a short or long local day."""
    if isinstance(trigger, IntervalTrigger):
        return scheduled_at - timedelta(seconds=trigger.every_seconds)
    previous = scheduled_at - MAX_PERIOD - timedelta(days=1)
    for _ in range(9):
        candidate = next_occurrence(trigger, previous, previous=None)
        if candidate >= scheduled_at:
            return previous
        previous = candidate
    raise AnalysisError("invalid_summary_period")


@dataclass(frozen=True)
class SummarySchedule:
    id: str
    owner: str
    revision: int
    definition: SummaryDefinition
    next_at: datetime | None
    reached_at: datetime | None
    sequences: dict[str, int]
    stopped_because: str | None
    failures: int

    @property
    def enabled(self) -> bool:
        return self.next_at is not None


@dataclass(frozen=True)
class SummaryPeriod:
    since: datetime
    until: datetime
    sequences: dict[str, int]


@dataclass(frozen=True)
class SummaryRun:
    id: str
    schedule_id: str
    since: datetime
    until: datetime
    state: SummaryState
    code: str | None
    covered: int
    not_stored: int
    too_many: int
    unsafe: int
    created_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class SummaryWork:
    run_id: str
    schedule: SummarySchedule
    period: SummaryPeriod
    model: str


@dataclass(frozen=True)
class PreparedSummaryRequest:
    payload: str = field(repr=False)
    worst_case: int
    # Message IDs in label order. An empty tuple is used for mesh health.
    messages: tuple[str, ...] = ()
    text_versions: tuple[str, ...] = ()


@dataclass(frozen=True)
class PreparedSummary:
    requests: tuple[PreparedSummaryRequest, ...] = ()
    sequences: dict[str, int] | None = None
    not_stored: int = 0
    too_many: int = 0
    unsafe: int = 0
    expires_at: datetime | None = None
