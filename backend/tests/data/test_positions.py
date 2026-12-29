"""Position selection regressions using synthetic integer-coordinate wire vectors."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest
from bunnyui.domain.positions import (
    OverrideRemoval,
    precision_cell,
    select_position,
    valid_coordinates,
    valid_position,
)
from bunnyui.domain.workspace import PositionBounds, PositionRecord
from bunnyui.domain.workspace_query import position

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)


def sample(
    id: str,
    *,
    longitude: float = 20.0000001,
    latitude: float = 10.0000001,
    bits: int | None = 32,
    at: datetime = NOW - timedelta(hours=2),
    origin: str = "position_packet",
) -> PositionRecord:
    return PositionRecord(
        id, "fictional-node", longitude, latitude, None, at, origin, precision_bits=bits
    )


def coarse(id: str = "public-report", *, moved: bool = False) -> PositionRecord:
    # Independent fixed vectors: 15-bit centered cells, width131072 wire units.
    return sample(
        id,
        longitude=20.0081408 if moved else 19.9950336,
        latitude=9.99424,
        bits=15,
        at=NOW - timedelta(minutes=10),
        origin="map_report",
    )


def test_finer_fix_is_retained_without_refreshing_its_age_or_precision() -> None:
    fine = replace(sample("private-fix"), precision_m=3.0, fix_time=NOW - timedelta(hours=3))
    public = replace(coarse(), precision_m=700.0)
    records = [fine, public]
    result = select_position(iter(records), until=NOW)
    assert result.effective is fine
    assert result.latest_automatic is public
    assert result.effective is not None and result.latest_automatic is not None
    assert result.reason == "retained_finer"
    assert result.effective.observed_at == NOW - timedelta(hours=2)
    assert result.effective.fix_time == NOW - timedelta(hours=3)
    assert result.effective.precision_m == 3.0
    assert result.latest_automatic.precision_m == 700.0
    assert result.latest_automatic.observed_at == NOW - timedelta(minutes=10)
    assert result.history == (public, fine)
    assert records == [fine, public]


def test_new_coarse_cell_outside_fine_fix_moves_instead_of_pinning_old_location() -> None:
    fine, moved = sample("private-fix"), coarse(moved=True)
    result = select_position([moved, fine], until=NOW)
    assert result.effective is moved
    assert result.latest_automatic is moved
    assert result.reason == "latest"


def test_returning_coarse_report_does_not_resurrect_old_fine_fix_after_movement() -> None:
    fine, moved = sample("private-fix"), coarse(moved=True)
    returned = replace(coarse("returned"), observed_at=NOW - timedelta(minutes=1))
    result = select_position([returned, fine, moved], until=NOW)
    assert result.effective is returned
    assert result.reason == "latest"
    assert set(row.id for row in result.history) == {fine.id, moved.id, returned.id}


def test_new_finer_and_equal_precision_samples_update_normally() -> None:
    first = coarse()
    fine = sample("new-fine", at=NOW - timedelta(minutes=2))
    newest = sample("newest-fine", longitude=21, at=NOW - timedelta(minutes=1))
    assert select_position([first, fine], until=NOW).effective is fine
    assert select_position([fine, first, newest], until=NOW).effective is newest


@pytest.mark.parametrize("unknown", [None, 0])
def test_unknown_precision_does_not_invent_finer_or_coarser_geometry(unknown: int | None) -> None:
    unknown_fix = sample("unknown-fix", bits=unknown)
    public = coarse()
    assert valid_position(unknown_fix)
    assert precision_cell(unknown_fix) is None
    assert select_position([unknown_fix, public], until=NOW).effective is public
    unknown_new = replace(public, precision_bits=unknown, precision_m=999_999)
    assert select_position([sample("fine"), unknown_new], until=NOW).effective is unknown_new


def test_meter_estimate_cannot_extend_wire_precision_cell() -> None:
    fine = sample("fine")
    moved = replace(coarse(moved=True), precision_m=999_999)
    assert select_position([fine, moved], until=NOW).effective is moved


def test_upstream_16_bit_integer_vector_has_exact_cell_bounds() -> None:
    # Upstream test_position_precision expects0x12348000/0x22348000 centers.
    row = sample(
        "upstream-vector",
        longitude=0x22348000 / 10_000_000,
        latitude=0x12348000 / 10_000_000,
        bits=16,
    )
    cell = precision_cell(row)
    assert cell is not None
    assert (cell.west_i, cell.east_i) == (0x22340000, 0x22350000)
    assert (cell.south_i, cell.north_i) == (0x12340000, 0x12350000)
    assert cell.contains(0x22345678 / 10_000_000, 0x12345678 / 10_000_000)
    assert not cell.contains(0x22350000 / 10_000_000, row.latitude)


def test_negative_cells_use_signed_floor_and_exclusive_upper_bounds() -> None:
    cell = precision_cell(sample("negative", longitude=-0.0000001, latitude=-0.0000001, bits=15))
    assert cell is not None
    assert (cell.west_i, cell.east_i, cell.south_i, cell.north_i) == (-131072, 0, -131072, 0)
    assert cell.contains(-0.0131072, -0.0131072)
    assert not cell.contains(-0.0131073, -0.0000001)
    assert not cell.contains(0, -0.0000001)
    assert not cell.contains(-0.0000001, 0)


def test_workspace_position_exposes_exact_wire_cell_in_degrees() -> None:
    assert position(coarse(), NOW).precision_bounds == PositionBounds(
        west=19.98848, south=9.9876864, east=20.0015872, north=10.0007936
    )
    negative = sample("negative", longitude=-0.0000001, latitude=-0.0000001, bits=15)
    assert position(negative, NOW).precision_bounds == PositionBounds(
        west=-0.0131072, south=-0.0131072, east=0, north=0
    )


@pytest.mark.parametrize("bits", [None, 0, 32, 33])
def test_workspace_position_does_not_invent_unknown_or_point_precision_bounds(
    bits: int | None,
) -> None:
    assert position(sample("point", bits=bits), NOW).precision_bounds is None


def test_operator_override_does_not_claim_an_automatic_precision_cell() -> None:
    assert position(replace(coarse(), origin="operator_override"), NOW).precision_bounds is None


@pytest.mark.parametrize("longitude", [-179.994624, 179.994624])
def test_antimeridian_cells_clip_earth_and_respect_equivalent_endpoints(longitude: float) -> None:
    cell = precision_cell(sample("meridian", longitude=longitude, bits=15))
    assert cell is not None
    assert -1_800_000_000 <= cell.west_i < cell.east_i <= 1_800_000_000
    assert cell.contains(-180, 10.0000001)
    assert cell.contains(180, 10.0000001)
    # Nearby coordinates across the meridian belong to the other signed cell.
    assert not cell.contains(-179.999 if longitude > 0 else 179.999, 10.0000001)


@pytest.mark.parametrize("latitude", [-90.0, 90.0])
def test_polar_cell_bounds_stay_on_earth(latitude: float) -> None:
    cell = precision_cell(sample("pole", latitude=latitude, bits=15))
    assert cell is not None
    assert -900_000_000 <= cell.south_i < cell.north_i <= 900_000_000
    assert cell.contains(20.0000001, latitude)


@pytest.mark.parametrize(
    ("longitude", "latitude"),
    [
        (None, 1),
        (1, None),
        (0, 0),
        (float("nan"), 1),
        (1, float("inf")),
        (-180.0000001, 1),
        (180.0000001, 1),
        (1, -90.0000001),
        (1, 90.0000001),
    ],
)
def test_missing_unset_nonfinite_and_out_of_range_coordinates_are_invalid(
    longitude: float | None, latitude: float | None
) -> None:
    assert not valid_coordinates(longitude, latitude)


@pytest.mark.parametrize(("longitude", "latitude"), [(0, 1), (1, 0), (-180, -90), (180, 90)])
def test_single_zero_and_earth_boundary_coordinates_are_valid(
    longitude: float, latitude: float
) -> None:
    assert valid_coordinates(longitude, latitude)


def test_invalid_samples_and_missing_position_do_not_clear_last_fix_or_history() -> None:
    fine = sample("fine")
    unset = sample("unset", longitude=0, latitude=0, at=NOW - timedelta(minutes=2))
    malformed = sample("malformed", longitude=float("nan"), at=NOW - timedelta(minutes=1))
    result = select_position([unset, malformed, fine], until=NOW)
    assert result.effective is fine
    assert result.latest_automatic is fine
    assert [row.id for row in result.history] == ["malformed", "unset", "fine"]


@pytest.mark.parametrize("bits", [-1, 33])
def test_invalid_precision_bits_do_not_replace_valid_position(bits: int) -> None:
    fine = sample("fine")
    invalid = replace(coarse(), precision_bits=bits)
    assert not valid_position(invalid)
    assert select_position([fine, invalid], until=NOW).effective is fine


def test_operator_override_survives_newer_automatic_reports_until_removed() -> None:
    manual = sample("manual", origin="operator_override")
    automatic = coarse(moved=True)
    result = select_position([automatic, manual], until=NOW)
    assert result.effective is manual
    assert result.latest_automatic is automatic
    assert result.reason == "operator_override"
    removal = OverrideRemoval("removed", manual.node, NOW - timedelta(minutes=5))
    after = select_position([manual, automatic], until=NOW, removals=[removal])
    assert after.effective is automatic
    assert after.history == result.history


def test_removal_reveals_automatic_fine_fix_without_discarding_coarse_evidence() -> None:
    fine = sample("fine")
    public = coarse()
    manual = sample("manual", origin="operator_override", at=NOW - timedelta(hours=1))
    removal = OverrideRemoval("removed", manual.node, NOW - timedelta(minutes=5))
    result = select_position([manual, public, fine], until=NOW, removals=[removal])
    assert result.effective is fine
    assert result.latest_automatic is public
    assert result.reason == "retained_finer"
    assert len(result.history) == 3


def test_removed_override_cannot_resurface_but_strictly_later_override_can() -> None:
    automatic = sample("fine")
    old = sample("old", origin="operator_override", at=NOW - timedelta(minutes=30))
    same_time = replace(old, id="same-time", observed_at=NOW - timedelta(minutes=10))
    invalid = replace(
        old, id="invalid-new", longitude=0, latitude=0, observed_at=NOW - timedelta(minutes=2)
    )
    removal = OverrideRemoval("remove", old.node, same_time.observed_at)
    removed = select_position([same_time, automatic, old, invalid], until=NOW, removals=[removal])
    assert removed.effective is automatic
    new = replace(old, id="new", observed_at=NOW - timedelta(minutes=1))
    assert select_position([old, automatic, new], until=NOW, removals=[removal]).effective is new


def test_exact_exclusive_receive_cutoff_and_timezone_offsets() -> None:
    before = replace(sample("before"), received_at=NOW - timedelta(microseconds=1))
    at = replace(sample("at", longitude=21), received_at=NOW)
    later = replace(sample("later", longitude=22), received_at=NOW + timedelta(microseconds=1))
    same_instant = NOW.astimezone(timezone(timedelta(hours=5, minutes=30)))
    result = select_position([at, later, before], until=same_instant)
    assert result.effective is before and result.history == (before,)
    assert select_position([before, at], until=NOW + timedelta(microseconds=1)).effective is at


def test_override_removal_is_also_exclusive_at_the_cutoff() -> None:
    manual = sample("manual", origin="operator_override")
    removal = OverrideRemoval("remove", manual.node, NOW)
    assert select_position([manual], until=NOW, removals=[removal]).effective is manual
    after = select_position([manual], until=NOW + timedelta(microseconds=1), removals=[removal])
    assert after.effective is None and after.reason == "none"
    assert after.history == (manual,)


def test_receipt_order_wins_over_sender_fix_claims_and_effective_age() -> None:
    old_host = replace(
        sample("old-host"),
        observed_at=NOW - timedelta(minutes=2),
        received_at=NOW - timedelta(minutes=2),
        fix_time=NOW + timedelta(days=365),
    )
    latest_host = replace(
        sample("new-host", longitude=21),
        observed_at=NOW - timedelta(days=1),
        received_at=NOW - timedelta(minutes=1),
        fix_time=NOW - timedelta(days=2),
    )
    result = select_position([latest_host, old_host], until=NOW)
    assert result.effective is latest_host
    assert result.effective is not None
    assert result.effective.observed_at == NOW - timedelta(days=1)
    assert result.effective.fix_time == NOW - timedelta(days=2)


def test_same_time_order_is_deterministic_regardless_of_input_order() -> None:
    first, last = sample("a"), sample("z", longitude=21)
    assert select_position([last, first], until=NOW).effective is last
    assert select_position([first, last], until=NOW).effective is last


def test_empty_history_returns_no_invented_location() -> None:
    result = select_position([], until=NOW)
    assert result.effective is None and result.latest_automatic is None
    assert result.reason == "none" and result.history == ()


@pytest.mark.parametrize("ingest_class", ["retained", "backlog", "device_cache", "imported"])
def test_cached_position_only_fills_unknown_and_never_replaces_normal_evidence(
    ingest_class: str,
) -> None:
    live = sample("live", longitude=21)
    cached = replace(
        sample("cache", at=NOW - timedelta(minutes=1)), ingest_class=ingest_class, age_unknown=True
    )
    assert select_position([cached], until=NOW).effective is cached
    result = select_position([cached, live], until=NOW)
    assert result.effective is live and result.latest_automatic is live
    assert result.history == (cached, live)
    assert cached.age_unknown


def test_possible_replay_position_is_history_without_an_effective_location() -> None:
    replay = replace(sample("replay"), ingest_class="possible_replay")
    result = select_position([replay], until=NOW)
    assert result.effective is None and result.latest_automatic is None
    assert result.history == (replay,)


def test_selection_rejects_accidentally_mixed_nodes() -> None:
    first = sample("first")
    with pytest.raises(ValueError, match="one node"):
        select_position([first, replace(first, node="other")], until=NOW)
    with pytest.raises(ValueError, match="one node"):
        select_position([first], until=NOW, removals=[OverrideRemoval("remove", "other", NOW)])


@pytest.mark.parametrize("naive_field", ["until", "observed_at", "received_at"])
def test_naive_host_timestamps_fail_instead_of_using_machine_timezone(naive_field: str) -> None:
    row = sample("sample")
    until = NOW
    naive = NOW.replace(tzinfo=None)
    if naive_field == "until":
        until = naive
    elif naive_field == "observed_at":
        row = replace(row, observed_at=naive)
    else:
        row = replace(row, received_at=naive)
    with pytest.raises(ValueError, match="UTC offset"):
        select_position([row], until=until)
