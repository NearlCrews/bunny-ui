"""Exact link totals, and a bounded list of links that is consistent with its nodes.

PostgreSQL groups and orders every selected link. The application reads groups until the
response is full, and streams only narrow neighbor signals, because deciding whether one
repeats a cached value depends on the independent sample before it.
"""

from collections.abc import Callable, Collection, Generator, Iterable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime

from bunnyui.domain.workspace import (
    LINK_LIMIT,
    MQTT_HOP,
    TimeRange,
    WorkspaceLink,
    WorkspaceQueryTooLarge,
)
from bunnyui.domain.workspace_rules import (
    REPORTED_NEIGHBOR,
    LinkKey,
    NodeBudget,
    SampleFold,
    freshness,
    link_freshness_seconds,
    link_identity,
)
from bunnyui.storage.sql_workspace import among, code_point, stream
from bunnyui.storage.workspace_selection import EvidenceSelection
from sqlalchemy import ColumnElement, Subquery, and_, func, literal, or_, select, tuple_
from sqlalchemy.orm import Session

NEIGHBOR_SAMPLE_LIMIT = 2_000_000
KEY_FIELDS = ("transmitter", "receiver", "reporter", "source_id", "evidence")


@dataclass(frozen=True)
class LinkTotals:
    links: int
    # Samples that are independent by definition, and those that can repeat a cached value.
    plain_samples: int
    neighbor_samples: int


@dataclass(frozen=True)
class LinkGroup:
    """One aggregate link before cached neighbor values are separated."""

    key: LinkKey
    observed_at: datetime
    provenance: str
    report_interval_seconds: int | None
    samples: int
    known_signals: int
    signal_total: float

    @property
    def endpoints(self) -> tuple[str, str, str]:
        transmitter, receiver, reporter, _source, _evidence = self.key
        return transmitter, receiver, reporter


@dataclass(frozen=True)
class NeighborSamples:
    # Independent across sources. Each source's own link can count one more.
    independent: int
    folds: dict[LinkKey, SampleFold]


@dataclass(frozen=True)
class LinkPage:
    links: tuple[WorkspaceLink, ...]
    total: int
    independent_samples: int


def read_links(
    session: Session,
    selection: EvidenceSelection,
    totals: LinkTotals,
    nodes: NodeBudget,
    matching: Iterable[str],
    own: Collection[str],
) -> LinkPage:
    """Choose links and nodes that complete each other, and list the links in key order.

    Links with one of the `own` radios at an end come first, and need only room. A selector
    may match just their other end. The matching nodes then fill the budget, and every other
    link must touch a chosen node. Pass no own radios when the whole answer fits.
    """
    if totals.neighbor_samples > NEIGHBOR_SAMPLE_LIMIT:
        raise WorkspaceQueryTooLarge("workspace links exceed the neighbor sample budget")
    chosen: dict[LinkKey, LinkGroup] = {}

    def choose(groups: Generator[LinkGroup], admits: Callable[[Iterable[str]], bool]) -> None:
        with closing(groups):
            while len(chosen) < LINK_LIMIT and (group := next(groups, None)) is not None:
                if group.key not in chosen and admits(group.endpoints):
                    chosen[group.key] = group

    if totals.links and own:
        choose(link_groups(session, selection, ends=own), nodes.fit)
    nodes.fill(matching)
    if totals.links:
        choose(link_groups(session, selection), nodes.admit)
    neighbors = (
        neighbor_samples(session, selection, chosen.keys())
        if totals.neighbor_samples
        else NeighborSamples(0, {})
    )
    period = selection.query.range
    return LinkPage(
        tuple(link_view(chosen[key], neighbors.folds.get(key), period) for key in sorted(chosen)),
        totals.links,
        totals.plain_samples + neighbors.independent,
    )


def link_totals(session: Session, selection: EvidenceSelection) -> LinkTotals:
    rows = selection.links
    groups = (
        select(
            func.count().filter(rows.c.evidence != MQTT_HOP).label("samples"),
            func.count().filter(_can_repeat(rows)).label("neighbor_samples"),
        )
        .group_by(*(rows.c[name] for name in KEY_FIELDS))
        .subquery("link_group")
    )
    links, samples, neighbor_samples = session.execute(
        select(
            func.count(),
            func.coalesce(func.sum(groups.c.samples), 0),
            func.coalesce(func.sum(groups.c.neighbor_samples), 0),
        )
    ).one()
    return LinkTotals(links, int(samples) - int(neighbor_samples), int(neighbor_samples))


def link_groups(
    session: Session,
    selection: EvidenceSelection,
    *,
    after: LinkKey | None = None,
    ends: Collection[str] | None = None,
) -> Generator[LinkGroup]:
    """Stream aggregate links in key order, optionally after the last key of a page.

    `ends` keeps only links that one of these nodes transmitted or received.

    A caller that stops early must close the generator. Radios report signals in
    quarter-decibel steps, which a double holds exactly, so the order in which
    PostgreSQL adds them does not change a mean.
    """
    rows = selection.links
    key = [code_point(rows.c[name]) for name in KEY_FIELDS]
    ranked = select(
        *(rows.c[name] for name in KEY_FIELDS),
        rows.c.observed_at,
        rows.c.provenance,
        rows.c.report_interval_seconds,
        func.row_number()
        .over(
            partition_by=key,
            order_by=[rows.c.observed_at.desc(), code_point(rows.c.id).desc()],
        )
        .label("place"),
        func.count().over(partition_by=key).label("samples"),
        func.count(rows.c.snr_db).over(partition_by=key).label("known_signals"),
        func.sum(rows.c.snr_db).over(partition_by=key).label("signal_total"),
    )
    if after is not None:
        ranked = ranked.where(tuple_(*key) > tuple_(*(literal(value) for value in after)))
    if ends is not None:
        ranked = ranked.where(or_(among(rows.c.transmitter, ends), among(rows.c.receiver, ends)))
    newest = ranked.subquery("ranked_link")
    statement = (
        select(newest)
        .where(newest.c.place == 1)
        .order_by(*(code_point(newest.c[name]) for name in KEY_FIELDS))
    )
    with stream(session, statement) as result:
        for row in result:
            yield LinkGroup(
                (row.transmitter, row.receiver, row.reporter, row.source_id, row.evidence),
                row.observed_at,
                row.provenance,
                row.report_interval_seconds,
                row.samples,
                row.known_signals,
                row.signal_total or 0.0,
            )


def neighbor_samples(
    session: Session, selection: EvidenceSelection, wanted: Collection[LinkKey]
) -> NeighborSamples:
    """Fold every selected neighbor signal, and keep results only for the wanted links.

    The total is counted across sources, because a cached value is no more independent
    when another source delivers it first.
    """
    rows = selection.links
    statement = (
        select(
            rows.c.transmitter,
            rows.c.receiver,
            rows.c.reporter,
            rows.c.source_id,
            rows.c.observed_at,
            rows.c.snr_db,
            rows.c.report_interval_seconds,
        )
        .where(_can_repeat(rows))
        .order_by(
            *(code_point(rows.c[name]) for name in ("transmitter", "receiver", "reporter")),
            rows.c.observed_at,
            code_point(rows.c.id),
        )
    )
    independent = 0
    direction: tuple[str, str, str] | None = None
    across_sources = SampleFold()
    folds: dict[LinkKey, SampleFold] = {}
    with stream(session, statement) as result:
        for transmitter, receiver, reporter, source, at, snr, interval in result:
            if direction != (transmitter, receiver, reporter):
                direction = (transmitter, receiver, reporter)
                independent += across_sources.count
                across_sources = SampleFold()
            across_sources.add(at, snr, interval)
            key = (transmitter, receiver, reporter, source, REPORTED_NEIGHBOR)
            if key in wanted:
                folds.setdefault(key, SampleFold()).add(at, snr, interval)
    return NeighborSamples(independent + across_sources.count, folds)


def link_view(group: LinkGroup, fold: SampleFold | None, period: TimeRange) -> WorkspaceLink:
    """Present a group. A fold replaces its known signals with the independent ones."""
    known = fold.count if fold is not None else group.known_signals
    total = fold.total if fold is not None else group.signal_total
    repeats = group.known_signals - known
    threshold = link_freshness_seconds(group.key[4], group.report_interval_seconds)
    return WorkspaceLink(
        link_identity(group.key),
        *group.key,
        total / known if known else None,
        group.observed_at,
        group.samples - repeats,
        known,
        freshness(group.observed_at, period.until, threshold),
        group.provenance,
        repeats,
        threshold,
    )


def _can_repeat(rows: Subquery) -> ColumnElement[bool]:
    return and_(rows.c.evidence == REPORTED_NEIGHBOR, rows.c.snr_db.is_not(None))
