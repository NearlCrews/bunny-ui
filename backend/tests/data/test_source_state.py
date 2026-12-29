"""Operational state must not outlive its collector heartbeat or generation."""

from datetime import timedelta

import pytest
from bunnyui.domain.sources import effective_source_state
from bunnyui.domain.workspace import REFERENCE_TIME


@pytest.mark.parametrize(
    "state", ["connecting", "connected", "subscribed", "limited", "capacity_wait"]
)
def test_active_state_requires_current_generation_and_recent_heartbeat(state: str) -> None:
    def selected(generation: int | None, age: float, *, enabled: bool = True) -> str:
        return effective_source_state(
            enabled=enabled,
            generation=2,
            observed_generation=generation,
            state=state,
            observed_at=REFERENCE_TIME - timedelta(seconds=age),
            now=REFERENCE_TIME,
        )

    assert selected(2, 90) == state
    assert selected(2, 90.001) == "unknown"
    assert selected(2, -1) == "unknown"
    assert selected(1, 0) == "unknown"
    assert selected(None, 0) == "unknown"
    assert selected(1, 1000, enabled=False) == "disabled"
