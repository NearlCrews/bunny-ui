"""Public summary pages carry dimensions, completeness, and aggregation semantics."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from bunnyui.domain.identity_views import LinkedIdentityScope
from bunnyui.domain.rollups import Grain, RollupFamily
from bunnyui.domain.workspace import TimeRange

type SummaryValue = int | float | str | tuple[int, ...] | None


@dataclass(frozen=True)
class SummaryMeasure:
    name: str
    combination: Literal["sum", "bins", "minimum", "maximum", "distinct", "attribute"]
    additive: bool


@dataclass(frozen=True)
class SummaryRecord:
    bucket_start: datetime
    dimensions: dict[str, str]
    measures: dict[str, SummaryValue]


@dataclass(frozen=True)
class SummaryBucket:
    since: datetime
    until: datetime
    state: str
    completeness: str
    current: bool
    computed_at: datetime | None
    finalized_at: datetime | None
    late_changes: int


@dataclass(frozen=True)
class SummaryPage:
    cursor: str
    interpretation_version: int
    family: RollupFamily
    grain: Grain
    scope: str | None
    range: TimeRange
    dimensions: tuple[str, ...]
    measures: tuple[SummaryMeasure, ...]
    items: tuple[SummaryRecord, ...]
    buckets: tuple[SummaryBucket, ...]
    next_cursor: str | None
    changed_since_start: bool
    note: str
    linked_identities: tuple[LinkedIdentityScope, ...] = ()
