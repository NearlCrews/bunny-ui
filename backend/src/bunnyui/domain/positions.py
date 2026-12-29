"""Position precedence without changing samples or replacing receive-time history.

Meshtastic's signed, 1e-7-degree grid is defined by PositionPrecision.cpp at
https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/src/mesh/PositionPrecision.cpp
The cell width is 2**(32 - precision_bits) wire units; transmitted coordinates
are cell centers. Precision meters are metadata, never a containment radius.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite
from typing import Literal

from bunnyui.domain.workspace import PositionRecord

WIRE_UNITS = 10_000_000
LONGITUDE_LIMIT = 180 * WIRE_UNITS
LATITUDE_LIMIT = 90 * WIRE_UNITS
SelectionReason = Literal["none", "latest", "retained_finer", "operator_override"]
FALLBACK_CLASSES = frozenset({"retained", "backlog", "device_cache", "cache", "import", "imported"})


@dataclass(frozen=True)
class OverrideRemoval:
    """An explicit host-time removal, not a missing or zero-coordinate sample."""

    id: str
    node: str
    observed_at: datetime


@dataclass(frozen=True)
class PositionSelection:
    """Effective evidence and the latest automatic report retain independent ages.

    History includes all records received before the exclusive cutoff, including
    invalid locations. Neither selection nor override removal erases evidence.
    observed_at remains the supplied position-age timestamp; received_at, when
    present, governs visibility and ordering. fix_time is an untrusted claim and
    is preserved without affecting ordering or refreshing either timestamp.
    """

    effective: PositionRecord | None
    latest_automatic: PositionRecord | None
    history: tuple[PositionRecord, ...]
    reason: SelectionReason


@dataclass(frozen=True)
class QuantizedCell:
    """Wire-grid bounds clipped to Earth, with half-open interior boundaries.

    The geographic +180 and -180 meridians are equivalent. Earth's positive
    outer longitude and latitude endpoints are included after clipping; all
    interior north/east boundaries belong to the adjacent quantization cell.
    """

    west_i: int
    east_i: int
    south_i: int
    north_i: int

    def contains(self, longitude: float | None, latitude: float | None) -> bool:
        if not valid_coordinates(longitude, latitude):
            return False
        assert longitude is not None and latitude is not None
        lon, lat = _wire(longitude), _wire(latitude)
        longitudes = (lon, -lon) if abs(lon) == LONGITUDE_LIMIT else (lon,)
        return _within(lat, self.south_i, self.north_i, LATITUDE_LIMIT) and any(
            _within(value, self.west_i, self.east_i, LONGITUDE_LIMIT) for value in longitudes
        )


def valid_coordinates(longitude: float | None, latitude: float | None) -> bool:
    """Only 0,0 is unset; single zero coordinates and Earth boundaries are valid."""
    return (
        longitude is not None
        and latitude is not None
        and not isinstance(longitude, bool)
        and not isinstance(latitude, bool)
        and isfinite(longitude)
        and isfinite(latitude)
        and -180 <= longitude <= 180
        and -90 <= latitude <= 90
        and (_wire(longitude) != 0 or _wire(latitude) != 0)
    )


def valid_position(row: PositionRecord) -> bool:
    """Reject invalid locations and precision metadata without dropping history."""
    return (
        valid_coordinates(row.longitude, row.latitude)
        and _valid_precision(row.precision_bits)
        and (row.precision_m is None or (isfinite(row.precision_m) and row.precision_m >= 0))
    )


def precision_cell(row: PositionRecord) -> QuantizedCell | None:
    """Return an exact reduced-precision cell, never infer one from meters.

    Missing/zero precision bits are unknown in a received protobuf. Full 32-bit
    precision is a point. Neither case supplies a reduced-precision area.
    """
    bits = row.precision_bits
    if not valid_position(row) or bits is None or not 1 <= bits < 32:
        return None
    step = 1 << (32 - bits)
    west = (_wire(row.longitude) // step) * step
    south = (_wire(row.latitude) // step) * step
    return QuantizedCell(
        max(-LONGITUDE_LIMIT, west),
        min(LONGITUDE_LIMIT, west + step),
        max(-LATITUDE_LIMIT, south),
        min(LATITUDE_LIMIT, south + step),
    )


def select_position(
    records: Iterable[PositionRecord],
    *,
    until: datetime,
    removals: Iterable[OverrideRemoval] = (),
) -> PositionSelection:
    """Select one node as of an exclusive host-receive-time cutoff.

    Automatic reports advance in receive order. A newer known-coarser cell may
    retain the previous known-finer fix, but movement outside it replaces the
    fix. An older fine fix is never resurrected after such movement. Active
    operator overrides win regardless of automatic traffic. A removal cancels
    every override at or before its time; same-time removal wins, and only a
    strictly later override can reactivate it. IDs break equal receipt-time
    sample ties deterministically, independently of input order.
    Retained, cached, backlog, or imported coordinates are fallback evidence:
    they fill an otherwise unknown automatic location, never replace a normal
    live or map report. Possible replays remain in history and never select.
    """
    cutoff = _utc(until)
    samples = tuple(records)
    removed = tuple(removals)
    if len({row.node for row in samples} | {row.node for row in removed}) > 1:
        raise ValueError("position selection requires one node")
    history = tuple(
        sorted(
            (row for row in samples if _received_at(row) < cutoff),
            key=lambda row: (_received_at(row), row.id),
            reverse=True,
        )
    )
    removal_times = tuple(
        _utc(row.observed_at) for row in removed if _utc(row.observed_at) < cutoff
    )
    removed_at = max(removal_times, default=None)
    normal_available = any(
        valid_position(row)
        and row.origin != "operator_override"
        and not _fallback(row)
        and row.ingest_class != "possible_replay"
        for row in history
    )
    automatic: PositionRecord | None = None
    latest: PositionRecord | None = None
    override: PositionRecord | None = None
    for row in reversed(history):
        if not valid_position(row):
            continue
        if row.ingest_class == "possible_replay":
            continue
        if row.origin == "operator_override":
            if removed_at is None or _received_at(row) > removed_at:
                override = row
            continue
        if normal_available and _fallback(row):
            continue
        latest = row
        cell = precision_cell(row)
        if (
            automatic is not None
            and cell is not None
            and automatic.precision_bits is not None
            and row.precision_bits is not None
            and automatic.precision_bits > row.precision_bits
            and cell.contains(automatic.longitude, automatic.latitude)
        ):
            continue
        automatic = row
    if override is not None:
        return PositionSelection(override, latest, history, "operator_override")
    reason: SelectionReason = (
        "none" if automatic is None else "latest" if automatic is latest else "retained_finer"
    )
    return PositionSelection(automatic, latest, history, reason)


def _received_at(row: PositionRecord) -> datetime:
    _utc(row.observed_at)
    return _utc(row.received_at if row.received_at is not None else row.observed_at)


def _fallback(row: PositionRecord) -> bool:
    return row.ingest_class in FALLBACK_CLASSES or row.origin == "device_cache"


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("position times require a UTC offset")
    return value.astimezone(UTC)


def _wire(degrees: float) -> int:
    # Rounding recovers original integer coordinates after the decoder's /1e7.
    return round(degrees * WIRE_UNITS)


def _valid_precision(value: object) -> bool:
    return value is None or (
        isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 32
    )


def _within(value: int, lower: int, upper: int, earth_limit: int) -> bool:
    return lower <= value < upper or value == upper == earth_limit
