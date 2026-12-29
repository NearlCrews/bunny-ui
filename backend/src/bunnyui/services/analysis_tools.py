"""Run the tools that a model may ask for. Each request is validated as untrusted input."""

import re
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

from bunnyui.domain.analysis import (
    AnalysisError,
    AnalysisResult,
    AnalysisScope,
    ComparisonRequest,
    LinkRequest,
    PatternRequest,
    Tool,
)
from bunnyui.domain.analysis_evidence import MODEL_FACTS, Evidence
from bunnyui.domain.analysis_prompt import ERRORS, Call, arguments_of
from bunnyui.domain.analysis_runs import RunScope
from bunnyui.domain.auth import Principal
from bunnyui.domain.outbound import Aliases, AliasKind
from bunnyui.domain.weather import WeatherRequest
from bunnyui.domain.workspace import (
    DetailHistoryExpired,
    InvalidWorkspaceFilter,
    TimeRange,
    WorkspaceFilters,
    WorkspaceQueryTooLarge,
)
from bunnyui.services.analytics import AnalyticsService

_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|\+00:00)")


class ToolError(Exception):
    """A request that the model can correct. The code has a fixed text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code if code in ERRORS else "not_available"


class Toolbox:
    """The tools of one run, limited to its scope, its cutoff, and the caller's rights."""

    def __init__(
        self,
        analytics: AnalyticsService,
        principal: Principal,
        scope: RunScope,
        evidence: Evidence,
        aliases: Aliases,
    ) -> None:
        self._analytics, self._principal, self._scope = analytics, principal, scope
        self._evidence, self._aliases = evidence, aliases
        self._tools: Mapping[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            Tool.SNAPSHOT.value: self._snapshot,
            Tool.LINK_HISTORY.value: self._link,
            Tool.COMPARE.value: self._compare,
            Tool.CHANGES.value: self._changes,
            Tool.PATTERNS.value: self._patterns,
            Tool.WEATHER.value: self._weather,
            Tool.EVIDENCE.value: self._again,
        }

    def overview(self) -> list[dict[str, Any]]:
        """What every question starts with, and more about a link that the person selected."""
        found = [self._add(self._analytics.snapshot(self._principal, self._area(None)))]
        if self._scope.transmitter is not None and self._scope.receiver is not None:
            request = LinkRequest(self._area(None), self._scope.transmitter, self._scope.receiver)
            found.append(self._add(self._analytics.link(self._principal, request)))
        return found

    def run(self, call: Call) -> dict[str, Any]:
        try:
            if call.name not in self._tools:
                raise ToolError("unknown_tool")
            if call.arguments is None or frozenset(call.arguments) != arguments_of(call.name):
                raise ToolError("invalid_arguments")
            return self._tools[call.name](call.arguments)
        except AnalysisError as error:
            return _refusal(error.code)
        except DetailHistoryExpired:
            return _refusal("detail_history_expired")
        except WorkspaceQueryTooLarge:
            return _refusal("too_much_data")
        except InvalidWorkspaceFilter:
            return _refusal("unknown_name")
        except ToolError as error:
            return _refusal(error.code)

    def _add(self, result: AnalysisResult) -> dict[str, Any]:
        return self._evidence.add(result, self._aliases)

    # Arguments

    def _area(self, node: str | None, window: TimeRange | None = None) -> AnalysisScope:
        """The person's filters always stay. A node can only narrow them."""
        filters: WorkspaceFilters = self._scope.filters
        if node is not None:
            id = self._named("node", node)
            if filters.node not in {None, id}:
                raise ToolError("unknown_name")
            filters = replace(filters, node=id)
        return AnalysisScope(window or self._scope.window, filters, self._scope.cutoff)

    def _named(self, kind: AliasKind, alias: object) -> str:
        found = self._aliases.find(alias) if isinstance(alias, str) else None
        if found is None or found[0] != kind:
            raise ToolError("unknown_name")
        return found[1]

    def _node(self, values: dict[str, Any]) -> str | None:
        node = values["node"]
        if node is not None and not isinstance(node, str):
            raise ToolError("invalid_arguments")
        return node

    def _window(
        self, values: dict[str, Any], since: str = "since", until: str = "until"
    ) -> TimeRange | None:
        start, end = _time(values[since]), _time(values[until])
        if start is None and end is None:
            return None
        window = self._scope.window
        # The cutoff belongs to the run. A later time means the cutoff.
        found = TimeRange(start or window.since, min(end or window.until, self._scope.cutoff))
        if found.since >= found.until:
            raise ToolError("invalid_time_range")
        return found

    # Tools

    def _snapshot(self, values: dict[str, Any]) -> dict[str, Any]:
        scope = self._area(self._node(values), self._window(values))
        return self._add(self._analytics.snapshot(self._principal, scope))

    def _link(self, values: dict[str, Any]) -> dict[str, Any]:
        request = LinkRequest(
            self._area(None, self._window(values)),
            self._named("node", values["transmitter"]),
            self._named("node", values["receiver"]),
        )
        return self._add(self._analytics.link(self._principal, request))

    def _compare(self, values: dict[str, Any]) -> dict[str, Any]:
        scope = self._area(self._node(values), self._window(values))
        if (values["earlier_since"] is None) != (values["earlier_until"] is None):
            raise ToolError("invalid_arguments")
        baseline = self._window(values, "earlier_since", "earlier_until")
        return self._add(
            self._analytics.compare(self._principal, ComparisonRequest(scope, baseline))
        )

    def _changes(self, values: dict[str, Any]) -> dict[str, Any]:
        scope = self._area(self._node(values), self._window(values))
        return self._add(self._analytics.changes(self._principal, scope))

    def _patterns(self, values: dict[str, Any]) -> dict[str, Any]:
        cycle = values["cycle"]
        if cycle != "day" and cycle != "week":
            raise ToolError("invalid_arguments")
        # The weeks that end with the person's period, which can lie before the cutoff.
        until = min(self._scope.window.until, self._scope.cutoff)
        scope = replace(self._area(self._node(values)), window=None, cutoff=until)
        return self._add(self._analytics.patterns(self._principal, PatternRequest(scope, cycle)))

    def _weather(self, values: dict[str, Any]) -> dict[str, Any]:
        place, window = values["place"], self._window(values)
        scope = self._area(None, window)
        found = self._aliases.find(place) if isinstance(place, str) else None
        if place is None:
            request = WeatherRequest(
                scope, transmitter=self._scope.transmitter, receiver=self._scope.receiver
            )
        elif found is not None and found[0] == "node":
            request = WeatherRequest(self._area(cast(str, place), window))
        else:
            if scope.filters.node is not None:
                raise ToolError("unknown_name")
            request = WeatherRequest(scope, site=self._named("site", place))
        return self._add(self._analytics.weather(self._principal, request))

    def _again(self, values: dict[str, Any]) -> dict[str, Any]:
        listed = values["ids"]
        if not isinstance(listed, list) or not 1 <= len(cast(list[Any], listed)) <= MODEL_FACTS:
            raise ToolError("invalid_arguments")
        names = cast(list[Any], listed)
        if any(not isinstance(name, str) or name not in self._evidence.items for name in names):
            raise ToolError("unknown_name")
        return self._evidence.again(names, self._aliases)


def too_many_calls() -> dict[str, Any]:
    return _refusal("too_many_tool_calls")


def _refusal(code: str) -> dict[str, Any]:
    return {"error": ERRORS.get(code, ERRORS["not_available"])}


def _time(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or _TIME.fullmatch(value) is None:
        raise ToolError("invalid_arguments")
    try:
        return datetime.fromisoformat(value).astimezone(UTC)
    except ValueError:
        raise ToolError("invalid_arguments") from None
