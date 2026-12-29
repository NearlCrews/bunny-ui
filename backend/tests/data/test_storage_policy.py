"""Pressure boundaries preserve the distinction between raw bytes and detail."""

from datetime import UTC, datetime

import pytest
from bunnyui.domain.retention import (
    StoragePolicy,
    StorageStage,
    StorageUsage,
    storage_pressure,
)

NOW = datetime(2026, 12, 24, tzinfo=UTC)


@pytest.mark.parametrize(
    ("used", "stage", "raw", "duplicates", "detail"),
    [
        (749, StorageStage.NORMAL, True, True, True),
        (750, StorageStage.WARNING, True, True, True),
        (849, StorageStage.WARNING, True, True, True),
        (850, StorageStage.RAW_LIMITED, False, True, True),
        (919, StorageStage.RAW_LIMITED, False, True, True),
        (920, StorageStage.DETAIL_LIMITED, False, False, True),
        (969, StorageStage.DETAIL_LIMITED, False, False, True),
        (970, StorageStage.STOPPED, False, False, False),
    ],
)
def test_pressure_boundaries(
    used: int, stage: StorageStage, raw: bool, duplicates: bool, detail: bool
) -> None:
    usage = StorageUsage(NOW, used - 50, 50, 200)
    decision = storage_pressure(StoragePolicy(1000, 100), usage)
    assert decision.stage == stage
    assert decision.retain_raw is raw
    assert decision.retain_duplicate_detail is duplicates
    assert decision.retain_optional_telemetry is duplicates
    assert decision.retain_detail is detail


def test_free_reserve_stops_detail_before_the_database_limit() -> None:
    policy = StoragePolicy(1000, 100)
    assert storage_pressure(policy, StorageUsage(NOW, 20, 0, 99)).stage == StorageStage.STOPPED
    assert storage_pressure(policy, StorageUsage(NOW, 20, 0, 100)).stage == StorageStage.NORMAL


def test_missing_measurement_is_not_reported_as_normal_or_free_space() -> None:
    policy = StoragePolicy(1000, 100)
    assert storage_pressure(policy, None).stage == StorageStage.UNKNOWN
    decision = storage_pressure(policy, StorageUsage(NOW, 920, 0, None))
    assert decision.stage == StorageStage.DETAIL_LIMITED
    assert not decision.free_space_known


def test_large_integer_threshold_does_not_round_up_early() -> None:
    limit = 2**62
    below = (97 * limit - 1) // 100
    policy = StoragePolicy(limit, 0)
    assert storage_pressure(policy, StorageUsage(NOW, below, 0, None)).retain_detail
    assert not storage_pressure(policy, StorageUsage(NOW, below + 1, 0, None)).retain_detail


@pytest.mark.parametrize("value", [True, -1, 0, 2**63, 1.5])
def test_invalid_storage_limit_is_rejected(value: int) -> None:
    with pytest.raises(ValueError):
        StoragePolicy(value)
