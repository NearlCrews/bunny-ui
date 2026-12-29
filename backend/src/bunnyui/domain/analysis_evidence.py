"""The evidence of one run: every fact that a model saw, under a short local name.

The model receives aliases, numbers, times, and closed labels. BunnyUI keeps the complete
fact under the same name, so that an answer can only refer to something that was calculated.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from bunnyui.domain.analysis import (
    LIMITATION_TEXT,
    METRICS,
    AnalysisResult,
    ChangeEvent,
    ChangeKind,
    Exclusion,
    ExclusionReason,
    Fact,
    Limitation,
    Metric,
    Point,
    Series,
    SourceCoverage,
    Subject,
    Tool,
    Unit,
    WeatherOrigin,
    cycle_slot,
)
from bunnyui.domain.command_routing import Operation
from bunnyui.domain.outbound import Aliases, OutboundRefused, word_list
from bunnyui.domain.workspace import EVIDENCE_TYPES, TimeRange

MAX_EVIDENCE = 400
# What one tool result shows the model. The complete result stays in the evidence.
MODEL_FACTS, MODEL_EVENTS, MODEL_EXCLUSIONS, MODEL_SOURCES = 60, 40, 12, 20
MODEL_SERIES, MODEL_POINTS, REPEATED_POINTS = 4, 48, 200
# Facts of one family compete only with each other for a place in a long result.
_TOTALS = frozenset(
    {
        Metric.NODES_HEARD,
        Metric.LOGICAL_PACKETS,
        Metric.RECEPTIONS,
        Metric.EXCLUDED_OBSERVATIONS,
        Metric.LINK_DIRECTIONS,
        Metric.OBSERVATIONS_LOST,
    }
)
_COLLECTION = frozenset(
    {Metric.COLLECTION_SHARE, Metric.RECEPTION_RATE, Metric.RECEPTION_RATE_CHANGE}
)
_SIGNAL = frozenset({Metric.LINK_SAMPLES, Metric.SNR_MEDIAN, Metric.SNR_CHANGE})
# The preset names that a radio session reports. A custom configuration has none.
PRESETS = frozenset(
    word_list(
        """
    LongFast LongSlow LongMod LongTurbo MediumSlow MediumFast MediumTurbo ShortSlow ShortFast
    ShortTurbo LiteFast LiteSlow NarrowFast NarrowSlow TinyFast TinySlow unknown
    """
    )
)
OTHER = "other"
_SUBJECT_KEYS = ("node", "transmitter", "receiver", "reporter", "source", "network", "site")
VOCABULARY = frozenset(
    (
        *(definition.label for definition in METRICS.values()),
        *(unit.value for unit in Unit),
        *(kind.value for kind in ChangeKind),
        *(reason.value for reason in ExclusionReason),
        *(tool.value for tool in Tool),
        *LIMITATION_TEXT.values(),
        *EVIDENCE_TYPES,
        *PRESETS,
        *(operation.value for operation in Operation),
        OTHER,
        "observed",
        "forecast",
        "reanalysis",
    )
)
SLOTS = frozenset(
    (
        *(cycle_slot(place, "day") for place in range(24)),
        *(cycle_slot(place, "week") for place in range(168)),
    )
)

type Item = Fact | ChangeEvent | Series


@dataclass(frozen=True)
class ToolSummary:
    """What a result states about itself, for the reader of the finished answer."""

    tool: Tool
    window: TimeRange
    baseline: TimeRange | None
    limitations: tuple[Limitation, ...]
    coverage: tuple[SourceCoverage, ...]
    truncated: bool
    # The names of the facts, events, and series that this result added or repeated.
    evidence: tuple[str, ...] = ()
    baseline_coverage: tuple[SourceCoverage, ...] = ()
    # The only node that it was calculated for. A rate or a pattern does not name it itself.
    node: str | None = None


@dataclass
class Evidence:
    items: dict[str, Item] = field(default_factory=dict[str, "Item"])
    results: list[ToolSummary] = field(default_factory=list[ToolSummary])
    attributions: tuple[str, ...] = ()
    # How many of the last points of each series the model has received.
    exposed: dict[str, int] = field(default_factory=dict[str, int])

    def points(self, name: str) -> tuple[Point, ...]:
        """Return the points of a series that the model has received."""
        item = self.items[name]
        count = self.exposed.get(name, 0)
        return item.points[-count:] if isinstance(item, Series) and count else ()

    def add(self, result: AnalysisResult, aliases: Aliases) -> dict[str, Any]:
        """Keep a result, and return what the model may see of it."""
        names = {item.id: key for key, item in self.items.items()}
        facts = _share_of_facts(result.facts)
        events, series = result.events[:MODEL_EVENTS], result.series[:MODEL_SERIES]
        shown = (*facts, *events, *series)
        not_listed = {
            "facts": len(result.facts) - len(facts),
            "events": len(result.events) - len(events),
            "series": len(result.series) - len(series),
            "left_out": max(0, len(result.exclusions) - MODEL_EXCLUSIONS),
            "collection": max(0, len(result.coverage) - MODEL_SOURCES),
            "earlier_collection": max(0, len(result.baseline_coverage) - MODEL_SOURCES),
        }
        not_listed = {section: count for section, count in not_listed.items() if count}
        for item in shown:
            if item.id not in names:
                if len(self.items) >= MAX_EVIDENCE:
                    raise OutboundRefused("too_much_evidence")
                names[item.id] = f"E{len(self.items) + 1}"
                self.items[names[item.id]] = item
        for item in series:
            self._expose(names[item.id], item, MODEL_POINTS)
        self.results.append(
            ToolSummary(
                result.tool,
                result.window,
                result.baseline,
                result.limitations,
                result.coverage,
                result.truncated or bool(not_listed),
                tuple(names[item.id] for item in shown),
                result.baseline_coverage,
                result.filters.node,
            )
        )
        self.attributions = tuple(dict.fromkeys((*self.attributions, *result.attributions)))
        return _without_empty(
            {
                "tool": result.tool.value,
                "window": _window(result.window),
                "earlier_window": _window(result.baseline) if result.baseline else None,
                "facts": [_fact(names[item.id], item, aliases, names) for item in facts],
                "events": [_event(names[item.id], item, aliases) for item in events],
                "series": [_series(names[item.id], item, aliases) for item in series],
                "left_out": [
                    _exclusion(item, aliases) for item in result.exclusions[:MODEL_EXCLUSIONS]
                ],
                "collection": _coverage(result.coverage, aliases),
                "earlier_collection": _coverage(result.baseline_coverage, aliases),
                "limits": [LIMITATION_TEXT[item] for item in result.limitations],
                "not_listed": not_listed,
                # The calculation itself left something out, and does not say how much.
                "list_was_cut": result.truncated or None,
            }
        )

    def again(self, wanted: Iterable[str], aliases: Aliases) -> dict[str, Any]:
        """Repeat evidence that the model has seen, with more of the points of a series."""
        names = {item.id: key for key, item in self.items.items()}
        found = [(name, self.items[name]) for name in dict.fromkeys(wanted)]
        series = [(name, item) for name, item in found if isinstance(item, Series)]
        for name, item in series[:MODEL_SERIES]:
            self._expose(name, item, REPEATED_POINTS)
        return _without_empty(
            {
                "tool": Tool.EVIDENCE.value,
                "facts": [
                    _fact(name, item, aliases, names)
                    for name, item in found
                    if isinstance(item, Fact)
                ],
                "events": [
                    _event(name, item, aliases)
                    for name, item in found
                    if isinstance(item, ChangeEvent)
                ],
                "series": [
                    _series(name, item, aliases, REPEATED_POINTS)
                    for name, item in series[:MODEL_SERIES]
                ],
                "not_listed": {"series": len(series) - MODEL_SERIES}
                if len(series) > MODEL_SERIES
                else None,
            }
        )

    def _expose(self, name: str, item: Series, limit: int) -> None:
        self.exposed[name] = max(self.exposed.get(name, 0), len(_sent_points(item, limit)))


def _share_of_facts(facts: Sequence[Fact]) -> tuple[Fact, ...]:
    """Choose the facts of a long result: each family in turn, and a change with its values."""
    if len(facts) <= MODEL_FACTS:
        return tuple(facts)
    by_id = {item.id: item for item in facts}
    parents = {id for item in facts for id in item.parents}
    families: dict[int, list[tuple[Fact, ...]]] = {}
    for item in facts:
        if item.id not in parents:
            group = (*(by_id[id] for id in item.parents if id in by_id), item)
            families.setdefault(_family(item), []).append(group)
    chosen: set[str] = set()
    for place in range(len(facts)):
        for groups in families.values():
            ids = {item.id for item in groups[place]} if place < len(groups) else set[str]()
            if len(chosen | ids) <= MODEL_FACTS:
                chosen |= ids
    return tuple(item for item in facts if item.id in chosen)


def _family(item: Fact) -> int:
    for number, metrics in enumerate((_TOTALS, _COLLECTION, _SIGNAL)):
        if item.metric in metrics:
            # The totals of the whole mesh come before the counts of single nodes.
            return number if item.subject.node_id is None else -1
    return 3


def _without_empty(values: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in values.items() if value not in (None, [], {})}


def moment(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%MZ")


def _window(window: TimeRange) -> dict[str, str]:
    return {"since": moment(window.since), "until": moment(window.until)}


def vocabulary(value: str | None) -> str | None:
    return value if value is None or value in VOCABULARY else OTHER


def _subject(subject: Subject, aliases: Aliases) -> dict[str, Any]:
    kinds = {
        "node": ("node", subject.node_id),
        "transmitter": ("node", subject.transmitter),
        "receiver": ("node", subject.receiver),
        "reporter": ("node", subject.reporter),
        "source": ("source", subject.source_id),
        "network": ("network", subject.network_id),
        "site": ("site", subject.site_id),
    }
    named: dict[str, Any] = {}
    for key in _SUBJECT_KEYS:
        kind, id = kinds[key]
        if id is not None and not (key == "reporter" and id == subject.receiver):
            named[key] = aliases.of(kind, id)  # pyright: ignore[reportArgumentType]
    named["evidence"] = vocabulary(subject.evidence)
    named["settings"] = vocabulary(subject.settings)
    named["setup"] = subject.setup
    return _without_empty(named)


def basis_of(item: Fact) -> dict[str, tuple[float, Unit]]:
    """List what a value was calculated from, under the names that a model reads and writes.

    Each name has one meaning. The length of the period is not among them, because a model took
    it for the time with collection.
    """
    if item.metric is Metric.COLLECTION_SHARE:
        return {"hours_collecting": (_hours(item.sample_count), Unit.HOURS)}
    basis = {"samples": (float(item.sample_count), Unit.COUNT)}
    if item.denominator is None:
        return basis
    if item.metric is Metric.RESPONSE_RATE:
        return basis | {"out_of": (float(item.denominator), Unit.COUNT)}
    return basis | {"hours_collecting": (_hours(item.denominator), Unit.HOURS)}


def quantity(item: Item, part: str | None = None) -> tuple[float, Unit] | None:
    """Return one number of an item, as a placeholder names it. A series has no single one."""
    if isinstance(item, Fact):
        return (
            (item.value, item.unit) if part in {None, "value"} else basis_of(item).get(part or "")
        )
    if isinstance(item, ChangeEvent) and part in {None, "amount"}:
        return (item.amount, item.unit) if item.amount is not None and item.unit else None
    return None


def time_of(item: Item, part: str) -> datetime | None:
    """Return one time of an item, as a placeholder names it."""
    if part in {"issued", "last_issued"}:
        weather = None if isinstance(item, ChangeEvent) else item.weather
        first = weather.issued_at if weather is not None else None
        if weather is None or part == "issued":
            return first
        return weather.last_issued_at or first
    if part == "at" and not isinstance(item, ChangeEvent):
        return None
    if part not in {"at", "time", "until"} or (
        # A typical day stands for four weeks. The dates of its points would mislead.
        not isinstance(item, ChangeEvent) and item.metric is Metric.TYPICAL_PACKETS
    ):
        return None
    window = window_of(item)
    return window.until if part == "until" else window.since


def window_of(item: Item) -> TimeRange:
    if isinstance(item, Fact):
        return item.window
    if isinstance(item, ChangeEvent):
        return TimeRange(item.at, item.until or item.at)
    return TimeRange(item.points[0].since, item.points[-1].until)


def _hours(seconds: float) -> float:
    return round(seconds / 3600, 1)


def _fact(name: str, item: Fact, aliases: Aliases, names: Mapping[str, str]) -> dict[str, Any]:
    return _without_empty(
        {
            "id": name,
            "metric": METRICS[item.metric].label,
            "value": item.value,
            "unit": item.unit.value,
            "about": _subject(item.subject, aliases),
            "window": _window(item.window),
            **{name: _plain(amount) for name, (amount, _) in basis_of(item).items()},
            "middle_half": list(item.spread) if item.spread else None,
            "from": [names[parent] for parent in item.parents if parent in names],
            "utc_hour": item.slot if item.slot in SLOTS else None,
            "kind": item.basis if item.basis != "observed" else None,
            **_issued(item.weather),
        }
    )


def _plain(amount: float) -> float:
    return int(amount) if amount.is_integer() else amount


def _issued(weather: WeatherOrigin | None) -> dict[str, str]:
    """State when a forecast was issued, and the last time when it combines several."""
    if weather is None or weather.issued_at is None:
        return {}
    first, last = moment(weather.issued_at), moment(weather.last_issued_at or weather.issued_at)
    return {"issued": first} if first == last else {"issued": first, "last_issued": last}


def _event(name: str, item: ChangeEvent, aliases: Aliases) -> dict[str, Any]:
    return _without_empty(
        {
            "id": name,
            "event": item.kind.value,
            "at": moment(item.at),
            "until": moment(item.until) if item.until is not None else None,
            "about": _subject(item.subject, aliases),
            "before": vocabulary(item.before),
            "after": vocabulary(item.after),
            "amount": item.amount,
            "unit": item.unit.value if item.unit is not None else None,
        }
    )


def _sent_points(item: Series, limit: int) -> tuple[Point, ...]:
    # The points of a typical day or week stand for its hours. Their dates would mislead.
    return item.points if item.metric is Metric.TYPICAL_PACKETS else item.points[-limit:]


def _series(name: str, item: Series, aliases: Aliases, limit: int = MODEL_POINTS) -> dict[str, Any]:
    cyclic = item.metric is Metric.TYPICAL_PACKETS
    points = _sent_points(item, limit)
    return _without_empty(
        {
            "id": name,
            "metric": METRICS[item.metric].label,
            "unit": item.unit.value,
            "about": _subject(item.subject, aliases),
            "kind": item.basis if item.basis != "observed" else None,
            # The points have equal lengths, so their starts and values are enough.
            "first_point_since": moment(points[0].since) if points and not cyclic else None,
            "first_utc_hour": cycle_slot(0, "day" if len(points) == 24 else "week")
            if cyclic
            else None,
            "point_hours": round((points[0].until - points[0].since).total_seconds() / 3600, 2)
            if points
            else None,
            "earlier_points": len(item.points) - len(points) or None,
            "values": [point.value for point in points],
        }
    )


def _exclusion(item: Exclusion, aliases: Aliases) -> dict[str, Any]:
    return _without_empty(
        {
            "reason": item.reason.value,
            "about": _subject(item.subject, aliases),
            "metric": METRICS[item.metric].label if item.metric is not None else None,
        }
    )


def _coverage(rows: Iterable[SourceCoverage], aliases: Aliases) -> list[dict[str, Any]]:
    return [
        {
            "source": aliases.of("source", row.source_id),
            "hours_collecting": round(row.collecting_seconds / 3600, 1),
            "hours_stopped": round(row.gap_seconds / 3600, 1),
            "hours_unknown": round(row.unknown_seconds / 3600, 1),
            "lost": row.dropped,
        }
        for row in tuple(rows)[:MODEL_SOURCES]
    ]
