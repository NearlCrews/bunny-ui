"""The reported battery level of a node, from the telemetry that it sent."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from bunnyui.domain.analysis import Fact, Metric, Series, Subject, fact, series
from bunnyui.domain.analysis_series import bucket_points
from bunnyui.domain.workspace import TimeRange

BATTERY_RULE = (
    "Average of the levels that the node reported, one for each packet. "
    "A report on external power has no level."
)


@dataclass(frozen=True)
class Level:
    """One report, as a ratio from 0 to 1."""

    at: datetime
    value: float


def battery(
    node: str, reports: Sequence[Level], window: TimeRange, source: str | None = None
) -> tuple[Fact, Series] | None:
    if not reports:
        return None
    subject = Subject(node_id=node, source_id=source)
    values: dict[datetime, list[float]] = defaultdict(list)
    for report in reports:
        values[report.at].append(report.value)
    return (
        fact(
            Metric.BATTERY_LEVEL,
            _average(tuple(report.value for report in reports)),
            window,
            subject,
            samples=len(reports),
            derivation=BATTERY_RULE,
        ),
        series(
            Metric.BATTERY_LEVEL,
            bucket_points(window, values, _average),
            subject,
            derivation=BATTERY_RULE,
        ),
    )


def _average(values: tuple[float, ...]) -> float:
    return round(100 * sum(values) / len(values), 1)
