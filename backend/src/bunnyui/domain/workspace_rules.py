"""Workspace rules that work on one narrow record or group at a time.

A storage adapter counts records in its database and applies these rules to ordered
streams, so that no rule needs a complete history in memory.
"""

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from bunnyui.domain.positions import WIRE_UNITS, precision_cell
from bunnyui.domain.workspace import (
    FRESHNESS_THRESHOLDS,
    MQTT_HOP,
    NEIGHBOR_CACHE_SECONDS,
    Freshness,
    HeardVia,
    Position,
    PositionBounds,
    PositionRecord,
    TimeRange,
)

TIMELINE_BUCKETS = 48
REPORTED_NEIGHBOR = "reported_neighbor"

# Transmitter, receiver, reporter, source, and evidence.
type LinkKey = tuple[str, str, str, str, str]


def freshness(at: datetime | None, until: datetime, seconds: int) -> Freshness:
    if at is None:
        return "unknown"
    return "fresh" if timedelta(0) <= until - at <= timedelta(seconds=seconds) else "stale"


def heard_via(
    heard_at: datetime | None, direct_at: datetime | None, radio_at: datetime | None
) -> HeardVia | None:
    """Say how a node was last heard, from the newest reception of each kind.

    Copies of one packet arrive in several ways, so a direct reception counts while it is
    as fresh as the newest one, and not only when it is the newest one itself.
    """
    if heard_at is None:
        return None
    window = FRESHNESS_THRESHOLDS["node_seconds"]
    if freshness(direct_at, heard_at, window) == "fresh":
        return "direct"
    return "indirect" if freshness(radio_at, heard_at, window) == "fresh" else "internet"


def position(row: PositionRecord, until: datetime) -> Position:
    cell = precision_cell(row) if row.origin != "operator_override" else None
    return Position(
        row.longitude,
        row.latitude,
        row.precision_m,
        row.observed_at,
        row.origin,
        "unknown"
        if row.age_unknown
        else freshness(row.observed_at, until, FRESHNESS_THRESHOLDS["position_seconds"]),
        row.precision_bits,
        row.received_at,
        row.fix_time,
        PositionBounds(
            cell.west_i / WIRE_UNITS,
            cell.south_i / WIRE_UNITS,
            cell.east_i / WIRE_UNITS,
            cell.north_i / WIRE_UNITS,
        )
        if cell is not None
        else None,
    )


def timeline_edges(period: TimeRange) -> tuple[datetime, ...]:
    """Return the ascending bucket limits, from the range's start to its end."""
    duration_us = (period.until - period.since) // timedelta(microseconds=1)
    count = min(TIMELINE_BUCKETS, duration_us)
    return tuple(
        period.since + timedelta(microseconds=duration_us * index // count)
        for index in range(count + 1)
    )


def link_freshness_seconds(evidence: str, report_interval_seconds: int | None) -> int:
    """Allow a neighbor reporter two of its declared intervals, plus one hour."""
    if evidence == REPORTED_NEIGHBOR and report_interval_seconds:
        return 2 * report_interval_seconds + 3600
    if evidence == MQTT_HOP:
        evidence = "traceroute"
    return FRESHNESS_THRESHOLDS.get(f"{evidence}_seconds", 7200)


def link_identity(key: LinkKey) -> str:
    """Derive a group's ID. Clients keep these IDs, so the salt never changes."""
    return str(
        uuid5(NAMESPACE_URL, json.dumps(("hoptrellis.link.v1", *key), separators=(",", ":")))
    )


def cache_horizon(report_interval_seconds: int | None) -> timedelta:
    """Return how long a reporter can repeat one cached value."""
    return timedelta(
        seconds=2 * report_interval_seconds if report_interval_seconds else NEIGHBOR_CACHE_SECONDS
    )


@dataclass
class SampleFold:
    """Count independent signal samples from one neighbor direction, in time order.

    An identical SNR inside the reporter's cache horizon does not prove another
    reception. The horizon starts at the last independent sample and never slides,
    because a cached entry expires even when every report repeats it.
    """

    count: int = 0
    total: float = 0.0
    _anchor: tuple[datetime, float] | None = None

    def add(self, observed_at: datetime, snr_db: float, interval_seconds: int | None) -> bool:
        if self._anchor is not None:
            anchored_at, value = self._anchor
            if value == snr_db and observed_at - anchored_at <= cache_horizon(interval_seconds):
                return False
        self._anchor = (observed_at, snr_db)
        self.count += 1
        self.total += snr_db
        return True


@dataclass
class NodeBudget:
    """Choose nodes for a bounded response, and admit only links that it can complete."""

    limit: int
    included: set[str] = field(default_factory=set[str])

    def fill(self, nodes: Iterable[str]) -> None:
        """Add nodes in order until the response is full."""
        for node in nodes:
            if len(self.included) >= self.limit:
                return
            self.included.add(node)

    def fit(self, endpoints: Iterable[str]) -> bool:
        """Add a link's missing endpoints when they all fit."""
        missing = set(endpoints) - self.included
        if len(self.included) + len(missing) > self.limit:
            return False
        self.included.update(missing)
        return True

    def admit(self, endpoints: Iterable[str]) -> bool:
        """Add a link's missing endpoints when it touches this response and they all fit."""
        needed = set(endpoints)
        return not needed.isdisjoint(self.included) and self.fit(needed)


def workspace_limitations(fixture: bool) -> tuple[str, ...]:
    """State what the evidence cannot establish."""
    notes = (
        (
            "Synthetic replay; logical identities and origin classes are preassigned.",
            "Fixture coverage only; absent observations do not prove an RF outage.",
        )
        if fixture
        else (
            "Source coverage describes configured observers, not the entire RF mesh.",
            "Identity verification is shown per observation; "
            "gateway attribution remains source-reported.",
        )
    )
    return (
        *notes,
        "Workspace previews restart on refresh; "
        "supported detail pages retain their query interval.",
    )
