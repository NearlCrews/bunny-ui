"""Domain invariants do not depend on the persistence implementation."""

from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from bunnyui.domain.observations import Cursor, InvalidCursor, Link


def test_cursor_roundtrip_and_malformed_inputs() -> None:
    cursor = Cursor(uuid4(), 17)
    assert Cursor.parse(str(cursor)) == cursor
    for value in [
        "",
        "bad:1",
        f"{cursor.epoch}:-1",
        f"{cursor.epoch}:\u0661",
        str(cursor) + ":2",
        "x" * 65,
    ]:
        with pytest.raises(InvalidCursor):
            Cursor.parse(value)


def test_link_requires_aware_utc_evidence_time() -> None:
    for at in [datetime(2026, 12, 23), datetime(2026, 12, 23, tzinfo=timezone(timedelta(hours=1)))]:
        with pytest.raises(ValueError, match="UTC"):
            Link("link", "a", "b", "b", "source", "reported_neighbor", 0, at)
    valid = Link(
        "link", "a", "b", "b", "source", "reported_neighbor", 0, datetime(2026, 12, 23, tzinfo=UTC)
    )
    assert valid.snr_db == 0
