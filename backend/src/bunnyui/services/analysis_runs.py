"""Questions about the mesh: a preview, a durable run, and an answer that was checked.

This process reads the mesh and never holds the key. Another process holds the key and sends
only the text that was prepared and stored here. Nothing in this file can send a packet,
change a rule, or widen what a person's filters, permissions, and budgets allow.
"""

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from json import loads
from typing import Any

from bunnyui.domain.analysis import AnalysisError, AnalysisScope
from bunnyui.domain.analysis_answers import PROBLEM_TEXT, asks_for_rule, check, fields
from bunnyui.domain.analysis_display import parts
from bunnyui.domain.analysis_evidence import Evidence, moment
from bunnyui.domain.analysis_prompt import (
    NO_ANSWER,
    REPAIR,
    SUBMIT,
    SUBMIT_NOW,
    TEMPLATE_IDS,
    Call,
    arguments_of,
    first_request,
    next_request,
    offered,
    read_calls,
    seal,
)
from bunnyui.domain.analysis_runs import (
    CONTEXT_RUNS,
    MAX_PAYLOAD_BYTES,
    MAX_REPAIRS,
    MAX_TOOL_CALLS,
    MAX_TURNS,
    MODELS,
    OWNER,
    NextStep,
    Run,
    RunScope,
    RunState,
    Thread,
    ThreadSummary,
    question,
)
from bunnyui.domain.auth import AuthError, Permission, Principal, require_permissions
from bunnyui.domain.observations import utc_now
from bunnyui.domain.outbound import (
    REMOVED,
    Aliases,
    Catalog,
    OutboundRefused,
    filter_text,
)
from bunnyui.domain.workspace import TimeRange, WorkspaceFilters
from bunnyui.ports.analysis import Access, AnalysisRepository, Draft, Standing
from bunnyui.services.analysis_tools import Toolbox, too_many_calls
from bunnyui.services.analytics import AnalyticsService
from bunnyui.services.auth import actor_id

READ = (Permission.ANALYSIS.value, Permission.OBSERVE.value)
SEND = (Permission.CLOUD.value, *READ)


@dataclass(frozen=True)
class Question:
    text: str
    thread_id: str | None = None
    # Without a new scope, a later question keeps the window and the cutoff of the one before.
    keep_scope: bool = False
    window: TimeRange | None = None
    filters: WorkspaceFilters = field(default_factory=WorkspaceFilters)
    transmitter: str | None = None
    receiver: str | None = None


def owner_of(principal: Principal) -> str:
    """A browser session changes with each sign-in, and its threads belong to the owner."""
    return OWNER if principal.kind == "session" else actor_id(principal)


class QuestionService:
    def __init__(
        self,
        repository: AnalysisRepository,
        analytics: AnalyticsService,
        access: Access,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._repository, self._analytics = repository, analytics
        self._access, self.clock = access, clock

    # What a person does

    def standing(self, principal: Principal) -> Standing:
        require_permissions(principal, *READ)
        return self._repository.standing()

    def now(self, principal: Principal) -> datetime:
        """Return the clock of the records, which a question's cutoff would have now."""
        return self._analytics.moment(principal, AnalysisScope()).cutoff

    def preview(self, principal: Principal, asked: Question) -> tuple[Thread, Run]:
        """Prepare and store the exact first request. Nothing leaves."""
        require_permissions(principal, *READ)
        owner, text = owner_of(principal), question(asked.text)
        standing = self._repository.standing()
        if standing.storage_limited:
            # A preview already stores new evidence.
            raise AnalysisError("analysis_storage_limited", 409)
        thread = (
            self._repository.thread(owner, asked.thread_id) if asked.thread_id is not None else None
        )
        aliases = Aliases(dict(thread.aliases.given)) if thread is not None else Aliases()
        known = len(aliases.given)
        scope = self._scope(principal, asked, thread)
        evidence = Evidence()
        toolbox = Toolbox(self._analytics, principal, scope, evidence, aliases)
        profile = standing.settings.profile
        catalog = self._catalog()
        try:
            filtered = filter_text(text, catalog, aliases, typed=True)
            overview = toolbox.overview()
            request = first_request(
                profile,
                {
                    "question": filtered.text,
                    "scope": _scope_text(scope, aliases),
                    "overview": overview,
                },
                _earlier(thread, catalog, aliases),
                weather=standing.weather,
            )
            payload = seal(request, catalog, aliases)
        except OutboundRefused as error:
            raise AnalysisError(error.code) from None
        size = len(payload.encode())
        if size > MAX_PAYLOAD_BYTES:
            raise AnalysisError("analysis_question_too_large")
        run = self._repository.draft(
            owner,
            asked.thread_id,
            Draft(
                actor_id(principal),
                text,
                filtered.text,
                filtered.removed,
                scope,
                profile.id,
                evidence,
                aliases,
                known,
                thread.runs[-1].position if thread is not None and thread.runs else 0,
                payload,
                profile.worst_case(size),
            ),
        )
        return self._repository.run(owner, run.id)

    def _scope(self, principal: Principal, asked: Question, thread: Thread | None) -> RunScope:
        if asked.keep_scope:
            if thread is None or not thread.runs:
                raise AnalysisError("analysis_thread_not_found", 404)
            return thread.runs[-1].scope
        # A cheap calculation fixes the cutoff, and validates the filters and the window.
        found = self._analytics.moment(principal, AnalysisScope(asked.window, asked.filters))
        return RunScope(
            found.window, found.cutoff, asked.filters, asked.transmitter, asked.receiver
        )

    def start(self, principal: Principal, run_id: str) -> tuple[Thread, Run]:
        require_permissions(principal, *SEND)
        owner = owner_of(principal)
        thread, run = self._repository.run(owner, run_id)
        if run.state is RunState.DRAFT:
            try:
                # A name that was learned since the preview must not leave with it.
                seal(loads(run.turns[0].payload), self._catalog(), thread.aliases)
            except OutboundRefused:
                raise AnalysisError("analysis_preview_expired", 409) from None
        self._repository.start(owner, run_id, actor_id(principal))
        return self._repository.run(owner, run_id)

    def cancel(self, principal: Principal, run_id: str) -> tuple[Thread, Run]:
        require_permissions(principal, *READ)
        owner = owner_of(principal)
        self._repository.cancel(owner, run_id, actor_id(principal))
        return self._repository.run(owner, run_id)

    def threads(self, principal: Principal) -> tuple[ThreadSummary, ...]:
        require_permissions(principal, *READ)
        return self._repository.threads(owner_of(principal))

    def thread(self, principal: Principal, thread_id: str) -> Thread:
        require_permissions(principal, *READ)
        return self._repository.thread(owner_of(principal), thread_id)

    def run(self, principal: Principal, run_id: str) -> tuple[Thread, Run]:
        require_permissions(principal, *READ)
        return self._repository.run(owner_of(principal), run_id)

    def delete_thread(self, principal: Principal, thread_id: str) -> None:
        require_permissions(principal, *READ)
        self._repository.delete_thread(owner_of(principal), thread_id, actor_id(principal))

    def labels(self, thread: Thread) -> Mapping[Any, str]:
        return self._repository.labels(thread.aliases)

    # What the runner does

    def expire(self) -> int:
        return self._repository.expire()

    def restore(self) -> None:
        """End everything that a backup left open. Every process is stopped while this runs."""
        self._repository.restore()

    def _catalog(self) -> Catalog:
        return Catalog(self._repository.names())

    def work(self) -> bool:
        """Answer one reply of a model with the next request, or end the run."""
        claimed = self._repository.claim()
        if claimed is None:
            return False
        thread, run = claimed
        self._repository.advance(run, self._next(thread, run))
        return True

    def _next(self, thread: Thread, run: Run) -> NextStep:
        # The evidence and the aliases were read for this step, so it can extend them in place.
        end = _End(run, thread.aliases)
        try:
            # The person can have lost a permission since the last step.
            principal = self._access.standing(run.actor_id)
            require_permissions(principal, *SEND)
        except AuthError:
            return end(RunState.FAILED, "analysis_access_changed")
        if run.deadline_at is None or self.clock() > run.deadline_at:
            return end(RunState.INCOMPLETE, "analysis_timed_out")
        catalog = self._catalog()
        try:
            return _Step(run, thread.aliases, catalog, self._analytics, principal).next()
        except OutboundRefused as error:
            return end(RunState.FAILED, error.code)


def _scope_text(scope: RunScope, aliases: Aliases) -> dict[str, Any]:
    filters = scope.filters
    only = {
        "protocol": filters.protocol,
        "network": aliases.of("network", filters.network) if filters.network else None,
        "source": aliases.of("source", filters.source) if filters.source else None,
        "connection": filters.connection,
        "evidence": filters.evidence,
        "watched": filters.watched,
        "node": aliases.of("node", filters.node) if filters.node else None,
        # What a person searched for can be a name, so only its presence is stated.
        "search": REMOVED if filters.search else None,
    }
    named: dict[str, Any] = {
        "period": {"since": moment(scope.window.since), "until": moment(scope.window.until)},
        "cutoff": moment(scope.cutoff),
        "only": {key: value for key, value in only.items() if value is not None},
    }
    if scope.transmitter is not None and scope.receiver is not None:
        named["link"] = {
            "transmitter": aliases.of("node", scope.transmitter),
            "receiver": aliases.of("node", scope.receiver),
        }
    return named


def _earlier(
    thread: Thread | None, catalog: Catalog, aliases: Aliases
) -> Iterator[tuple[str, str]]:
    """Repeat the latest finished questions. Their values are text now, and no evidence."""
    finished = [
        run for run in (thread.runs if thread is not None else ()) if run.answer is not None
    ]
    for run in finished[-CONTEXT_RUNS:]:
        assert run.answer is not None
        texts = [run.answer.summary, *(finding.text for finding in run.answer.findings)]
        answered = " ".join(
            "".join(part.text for part in parts(text, run.evidence, aliases, {})) for text in texts
        )
        # A name that is known only since then must not leave with an old text.
        yield (
            filter_text(run.asked, catalog, aliases, typed=False).text,
            filter_text(answered, catalog, aliases, typed=False).text,
        )


@dataclass
class _End:
    run: Run
    aliases: Aliases

    def __call__(self, state: RunState, code: str | None, **values: Any) -> NextStep:
        run = self.run
        return NextStep(
            state,
            run.evidence,
            self.aliases,
            values.pop("tool_calls", run.tool_calls),
            values.pop("repairs", run.repairs),
            code=code,
            **values,
        )


class _Step:
    """One reply of a model, and what follows from it within the limits of the run."""

    def __init__(
        self,
        run: Run,
        aliases: Aliases,
        catalog: Catalog,
        analytics: AnalyticsService,
        principal: Principal,
    ) -> None:
        self._run, self._aliases, self._catalog = run, aliases, catalog
        self._end = _End(run, aliases)
        self._toolbox = Toolbox(analytics, principal, run.scope, run.evidence, aliases)
        self._turn = run.turns[-1]
        self._left = MAX_TURNS - len(run.turns)

    def next(self) -> NextStep:
        # Only what this request offered can run. After a refused answer, only an answer counts.
        allowed = offered(self._turn.payload)
        calls = [call for call in read_calls(self._turn.reply or {}) if call.name in allowed]
        submitted = [call for call in calls if call.name == SUBMIT]
        if submitted:
            return self._answered(submitted[-1])
        return self._called(calls) if calls else self._without_answer()

    def _answered(self, call: Call) -> NextStep:
        answer, problems = check(
            call.arguments,
            self._run.evidence,
            self._aliases,
            TEMPLATE_IDS,
            drafts=asks_for_rule(self._run.asked),
        )
        if answer is not None and not problems:
            return self._end(RunState.COMPLETED, None, answer=answer)
        codes = tuple(dict.fromkeys(problem.code for problem in problems))
        if self._run.repairs >= MAX_REPAIRS or self._left < 1:
            return self._end(RunState.INCOMPLETE, "analysis_answer_refused", problems=codes)
        refusal = {
            "refused": REPAIR,
            "problems": [
                {"place": problem.place, "reason": PROBLEM_TEXT[problem.code]}
                for problem in problems
            ],
        }
        # The first structure is unusable without its fields, so it is not repeated.
        repeated = Call(SUBMIT, self._clean(fields(answer)) if answer is not None else {})
        return self._ask(
            next_request(self._turn.payload, [repeated], [refusal], only_answer=True),
            code="analysis_answer_refused",
            problems=codes,
            repairs=self._run.repairs + 1,
        )

    def _without_answer(self) -> NextStep:
        if self._run.repairs >= MAX_REPAIRS or self._left < 1:
            return self._end(RunState.INCOMPLETE, "analysis_no_answer")
        return self._ask(
            next_request(self._turn.payload, [], [], NO_ANSWER, only_answer=True),
            code="analysis_no_answer",
            repairs=self._run.repairs + 1,
        )

    def _called(self, calls: list[Call]) -> NextStep:
        if self._left < 1:
            return self._end(RunState.INCOMPLETE, "analysis_no_answer")
        allowed = MAX_TOOL_CALLS - self._run.tool_calls
        results = [
            self._toolbox.run(call) if index < allowed else too_many_calls()
            for index, call in enumerate(calls)
        ]
        # A field that the tool does not have is refused, and its name does not go back either.
        repeated = [
            Call(
                call.name,
                self._clean(
                    {
                        name: value
                        for name, value in (call.arguments or {}).items()
                        if name in (arguments_of(call.name) or ())
                    }
                ),
            )
            for call in calls
        ]
        request = next_request(self._turn.payload, repeated, results)
        size = len(seal(request, self._catalog, self._aliases).encode())
        profile = MODELS[self._run.model]
        # Keep one request for the answer. Without it, everything before was paid for nothing.
        last = (
            self._left == 1
            or len(calls) >= allowed
            or size > MAX_PAYLOAD_BYTES * 3 // 4
            or self._run.cost + 2 * profile.worst_case(size) > self._run.reserved
        )
        if last:
            request = next_request(
                self._turn.payload, repeated, results, SUBMIT_NOW, only_answer=True
            )
        return self._ask(
            request,
            code="analysis_no_answer",
            tool_calls=self._run.tool_calls + min(len(calls), allowed),
        )

    def _ask(self, request: Mapping[str, Any], *, code: str, **values: Any) -> NextStep:
        """Prepare the next request, or end with this code when it has no room any more."""
        payload = seal(request, self._catalog, self._aliases)
        size = len(payload.encode())
        worst_case = MODELS[self._run.model].worst_case(size)
        if self._run.cost + worst_case > self._run.reserved:
            code = "analysis_run_budget_reached"
        elif size <= MAX_PAYLOAD_BYTES:
            step = self._end(RunState.QUEUED, None, **values)
            return replace(step, payload=payload, worst_case=worst_case)
        return self._end(RunState.INCOMPLETE, code, **values)

    def _clean(self, value: Any) -> Any:
        """A model can repeat or invent a name. What goes back to it passes the filter again."""
        if isinstance(value, str):
            return filter_text(value, self._catalog, self._aliases, typed=False).text
        if isinstance(value, dict):
            return {str(key): self._clean(item) for key, item in value.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if isinstance(value, list):
            return [self._clean(item) for item in value]  # pyright: ignore[reportUnknownVariableType]
        return value
