"""Eligibility for storing a body, before admission and under projection locks."""

from datetime import UTC, datetime, timedelta

import pytest
from bunnyui.domain.messages import TEXT_LIFETIME, TextState, text_policy

NOW = datetime(2026, 12, 25, tzinfo=UTC)


@pytest.mark.parametrize("enabled", [True, False])
def test_deletion_and_age_take_precedence_over_storage_preferences(enabled: bool) -> None:
    def decision(*, age: timedelta, purged: bool) -> TextState:
        at = NOW - age
        return text_policy(
            at, NOW - TEXT_LIFETIME, enabled=enabled, purged_before=at if purged else None
        )

    assert decision(age=timedelta(), purged=True) == TextState.DELETED
    assert decision(age=TEXT_LIFETIME, purged=True) == TextState.DELETED
    assert decision(age=TEXT_LIFETIME, purged=False) == TextState.EXPIRED
    fresh = TEXT_LIFETIME - timedelta(microseconds=1)
    expected = TextState.STORED if enabled else TextState.NOT_STORED
    assert decision(age=fresh, purged=False) == expected
    assert (
        text_policy(None, NOW - TEXT_LIFETIME, enabled=enabled, purged_before=None)
        == TextState.NOT_STORED
    )
