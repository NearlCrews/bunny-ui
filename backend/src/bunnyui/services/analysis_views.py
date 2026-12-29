"""What a person sees of a thread, a run, and a preview, with the present names in place."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from bunnyui.domain.analysis import (
    LIMITATION_TEXT,
    METHOD_LIMITS,
    ChangeEvent,
    Fact,
    Series,
)
from bunnyui.domain.analysis_answers import PROBLEM_TEXT, FindingKind
from bunnyui.domain.analysis_display import Part, parts
from bunnyui.domain.analysis_evidence import ToolSummary
from bunnyui.domain.analysis_runs import (
    MODELS,
    PREVIEW_LIFETIME,
    ProviderSettings,
    Run,
    RunScope,
    RunState,
    Spending,
    Thread,
    Turn,
    TurnState,
)
from bunnyui.domain.auth import Permission, Principal
from bunnyui.domain.outbound import AliasKind
from bunnyui.ports.analysis import Standing

type Labels = Mapping[tuple[AliasKind, str], str]
PROVIDER, SCRIPTED = "OpenRouter", "Scripted demonstration"
_ENDED = {RunState.COMPLETED, RunState.INCOMPLETE, RunState.CANCELED, RunState.FAILED}


@dataclass(frozen=True)
class AliasView:
    alias: str
    kind: AliasKind
    id: str
    # Unset for a subject that no longer has a name here.
    name: str | None


@dataclass(frozen=True)
class FindingView:
    kind: FindingKind
    text: tuple[Part, ...]
    evidence: tuple[str, ...]
    limits: tuple[Part, ...]
    would_help: tuple[Part, ...]


@dataclass(frozen=True)
class AnswerView:
    summary: tuple[Part, ...]
    evidence: tuple[str, ...]
    findings: tuple[FindingView, ...]
    cannot_conclude: tuple[Part, ...]
    next_steps: tuple[tuple[Part, ...], ...]
    rule_template: str | None
    rule_node_id: str | None


@dataclass(frozen=True)
class EvidenceView:
    """One cited or available item. Exactly one of the three values is set."""

    name: str
    fact: Fact | None = None
    event: ChangeEvent | None = None
    series: Series | None = None


@dataclass(frozen=True)
class TurnView:
    number: int
    state: TurnState
    code: str | None
    bytes: int
    cost: int | None
    input_tokens: int | None
    output_tokens: int | None
    served_by: str | None
    # Unset for a request that did not leave. With the code `model_outcome_unknown`, nobody knows.
    sent_at: datetime | None
    answered_at: datetime | None


@dataclass(frozen=True)
class RunView:
    id: str
    thread_id: str
    position: int
    state: RunState
    code: str | None
    question: str
    # How many values the filter removed, because they have no alias.
    removed: int
    scope: RunScope
    model: str
    model_name: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    # Whole seconds since the start, by the clock of BunnyUI. Unset for a run that ended.
    elapsed: int | None
    # Millionths of a US dollar. The cost of a request without a report is its highest one.
    reserved: int
    cost: int
    tool_calls: int
    turns: tuple[TurnView, ...]
    answer: AnswerView | None
    evidence: tuple[EvidenceView, ...]
    results: tuple[ToolSummary, ...]
    limitations: tuple[str, ...]
    attributions: tuple[str, ...]
    problems: tuple[str, ...]


@dataclass(frozen=True)
class ThreadView:
    id: str
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
    aliases: tuple[AliasView, ...]
    runs: tuple[RunView, ...]


@dataclass(frozen=True)
class Payload:
    """The exact text of one request, and whether it left."""

    number: int
    bytes: int
    text: str
    state: TurnState
    code: str | None
    # Unset for a request that did not leave. With the code `model_outcome_unknown`, nobody knows.
    sent_at: datetime | None


def payload(turn: Turn) -> Payload:
    return Payload(
        turn.number, len(turn.payload.encode()), turn.payload, turn.state, turn.code, turn.sent_at
    )


@dataclass(frozen=True)
class PreviewView:
    run_id: str
    thread_id: str
    # Exactly this text leaves when the question starts.
    payload: Payload
    provider: str
    model: str
    model_name: str
    question: str
    asked: str
    removed: int
    scope: RunScope
    aliases: tuple[AliasView, ...]
    # The highest cost of this request, and of the whole question.
    request_ceiling: int
    run_limit: int
    expires_at: datetime
    # Why the question cannot start now, or None.
    blocked: str | None


@dataclass(frozen=True)
class ModelOption:
    id: str
    name: str
    input_price: int
    output_price: int
    checked: str


@dataclass(frozen=True)
class AvailabilityView:
    """Whether a question can start, for a caller who does not administer the provider."""

    provider: str
    model: str
    model_name: str
    blocked: str | None
    run_limit: int
    day_limit: int
    month_limit: int
    spent: Spending
    # The authored replay asks a scripted model, and nothing leaves.
    fixture_mode: bool
    # The clock of the records. A caller counts a period back from it, not from its own clock.
    now: datetime


@dataclass(frozen=True)
class SettingsView:
    settings: ProviderSettings
    spent: Spending
    fixture_mode: bool
    models: tuple[ModelOption, ...] = field(
        default_factory=lambda: tuple(
            ModelOption(item.id, item.name, item.input_price, item.output_price, item.checked)
            for item in MODELS.values()
        )
    )


def _aliases(thread: Thread, labels: Labels) -> tuple[AliasView, ...]:
    return tuple(
        AliasView(alias, kind, id, labels.get((kind, id)))
        for (kind, id), alias in thread.aliases.given.items()
    )


def _reason(standing: Standing, principal: Principal | None = None) -> str | None:
    if principal is not None and Permission.CLOUD.value not in principal.permissions:
        return "permission_denied"
    return standing.blocked


def _provider(standing: Standing) -> str:
    return SCRIPTED if standing.fixture_mode else PROVIDER


def availability(principal: Principal, standing: Standing, now: datetime) -> AvailabilityView:
    settings = standing.settings
    return AvailabilityView(
        _provider(standing),
        settings.model,
        settings.profile.name,
        _reason(standing, principal),
        settings.budgets.run,
        settings.budgets.day,
        settings.budgets.month,
        standing.spending,
        standing.fixture_mode,
        now,
    )


def preview_view(
    principal: Principal, standing: Standing, thread: Thread, run: Run, labels: Labels
) -> PreviewView:
    first = run.turns[0]
    return PreviewView(
        run.id,
        thread.id,
        payload(first),
        _provider(standing),
        run.model,
        MODELS[run.model].name,
        run.question,
        run.asked,
        run.removed,
        run.scope,
        # Only what this text contains. An earlier question of the thread can have more.
        tuple(item for item in _aliases(thread, labels) if _mentions(first.payload, item.alias)),
        first.worst_case,
        standing.settings.budgets.run,
        run.created_at + PREVIEW_LIFETIME,
        _reason(standing, principal),
    )


def _mentions(text: str, alias: str) -> bool:
    start = text.find(alias)
    while start >= 0:
        if not text[start + len(alias) : start + len(alias) + 1].isdigit():
            return True
        start = text.find(alias, start + 1)
    return False


def thread_view(thread: Thread, labels: Labels, now: datetime) -> ThreadView:
    return ThreadView(
        thread.id,
        thread.created_at,
        thread.updated_at,
        thread.expires_at,
        _aliases(thread, labels),
        tuple(run_view(thread, run, labels, now) for run in thread.runs),
    )


def run_view(thread: Thread, run: Run, labels: Labels, now: datetime) -> RunView:
    """Show the evidence only when the run has ended, so that nothing changes under a reader."""
    ended = run.state in _ENDED
    results = tuple(run.evidence.results) if ended else ()
    found = dict.fromkeys(limit for result in results for limit in result.limitations)
    limits = sorted(found, key=METHOD_LIMITS.__contains__)
    return RunView(
        run.id,
        run.thread_id,
        run.position,
        run.state,
        run.code,
        run.question,
        run.removed,
        run.scope,
        run.model,
        MODELS[run.model].name if run.model in MODELS else run.model,
        run.created_at,
        run.started_at,
        run.finished_at,
        None if ended else max(0, int((now - (run.started_at or run.created_at)).total_seconds())),
        run.reserved,
        run.cost,
        run.tool_calls,
        tuple(
            TurnView(
                turn.number,
                turn.state,
                turn.code,
                len(turn.payload.encode()),
                turn.cost,
                turn.input_tokens,
                turn.output_tokens,
                turn.served_by,
                turn.sent_at,
                turn.answered_at,
            )
            for turn in run.turns
        ),
        _answer(thread, run, labels) if run.state is RunState.COMPLETED else None,
        tuple(_evidence(name, item) for name, item in run.evidence.items.items()) if ended else (),
        results,
        tuple(LIMITATION_TEXT[limit] for limit in limits),
        run.evidence.attributions if ended else (),
        tuple(PROBLEM_TEXT[code] for code in run.problems if code in PROBLEM_TEXT),
    )


def _evidence(name: str, item: Fact | ChangeEvent | Series) -> EvidenceView:
    if isinstance(item, Fact):
        return EvidenceView(name, fact=item)
    if isinstance(item, ChangeEvent):
        return EvidenceView(name, event=item)
    return EvidenceView(name, series=item)


def _answer(thread: Thread, run: Run, labels: Labels) -> AnswerView | None:
    answer = run.answer
    if answer is None:
        return None

    def shown(text: str) -> tuple[Part, ...]:
        return parts(text, run.evidence, thread.aliases, labels)

    node = thread.aliases.find(answer.rule_node) if answer.rule_node is not None else None
    return AnswerView(
        shown(answer.summary),
        answer.evidence,
        tuple(
            FindingView(
                item.kind,
                shown(item.text),
                item.evidence,
                shown(item.limits),
                shown(item.would_help),
            )
            for item in answer.findings
        ),
        shown(answer.cannot_conclude),
        tuple(shown(step) for step in answer.next_steps),
        answer.rule_template,
        node[1] if node is not None else None,
    )
