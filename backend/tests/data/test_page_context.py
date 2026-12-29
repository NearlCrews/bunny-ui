"""Page cursors preserve query context without pretending to freeze later commits."""

import base64
import json
from dataclasses import replace
from uuid import UUID

import pytest
from bunnyui.domain.observations import Cursor
from bunnyui.domain.pages import (
    InvalidPageToken,
    PageEpochChanged,
    PageKind,
    PageRequest,
    PageToken,
    query_fingerprint,
)
from bunnyui.domain.workspace import DEFAULT_RANGE, WorkspaceFilters

START = Cursor(UUID("10000000-0000-0000-0000-000000000001"), 5)
FILTERS = WorkspaceFilters(search="Ridge_%", source="source-one")
DIGEST = query_fingerprint(FILTERS)


def token() -> PageToken:
    return PageToken("nodes", START, DIGEST, DEFAULT_RANGE, ("node-last",))


def test_page_round_trip_keeps_absolute_range_and_filter_identity() -> None:
    original = token()
    assert PageToken.decode(original.encode()) == original
    assert not original.validate(
        kind="nodes", current=START, filter_digest=DIGEST, period=DEFAULT_RANGE
    )
    assert original.validate(
        kind="nodes",
        current=replace(START, sequence=6),
        filter_digest=DIGEST,
        period=DEFAULT_RANGE,
    )


def test_epoch_change_requires_restart_and_a_future_sequence_is_invalid() -> None:
    original = token()
    with pytest.raises(PageEpochChanged):
        original.validate(
            kind="nodes",
            current=Cursor(UUID("20000000-0000-0000-0000-000000000002"), 6),
            filter_digest=DIGEST,
            period=DEFAULT_RANGE,
        )
    with pytest.raises(InvalidPageToken):
        original.validate(
            kind="nodes",
            current=replace(START, sequence=4),
            filter_digest=DIGEST,
            period=DEFAULT_RANGE,
        )


def test_tokens_cannot_switch_route_or_filters_and_parent_packet() -> None:
    original = token()
    cases: list[tuple[PageKind, str]] = [
        ("sources", DIGEST),
        ("nodes", query_fingerprint(WorkspaceFilters())),
    ]
    for kind, digest in cases:
        with pytest.raises(InvalidPageToken):
            original.validate(kind=kind, current=START, filter_digest=digest, period=DEFAULT_RANGE)
    assert query_fingerprint(FILTERS, subject="packet-one") != query_fingerprint(
        FILTERS, subject="packet-two"
    )


@pytest.mark.parametrize("value", ["", "*", "a" * 4097, "e30", "bnVsbA", "W10"])
def test_invalid_or_unbounded_cursor_is_rejected(value: str) -> None:
    with pytest.raises(InvalidPageToken):
        PageToken.decode(value)


def test_boolean_version_and_non_string_keys_do_not_pass_json_validation() -> None:
    for version, key in [(True, ["node"]), (1, [42]), (1, ["a", "b"])]:
        data = [version, "nodes", str(START), DIGEST, None, key]
        value = base64.urlsafe_b64encode(json.dumps(data).encode()).decode()
        with pytest.raises(InvalidPageToken):
            PageToken.decode(value)


@pytest.mark.parametrize("limit", [True, 0, -1, 501])
def test_page_size_is_bounded(limit: int) -> None:
    with pytest.raises(ValueError):
        PageRequest(limit)


def test_data_marker_round_trip_preserves_legacy_page_tokens() -> None:
    original = token()
    marked = replace(original, data_marker="b" * 64)
    assert PageToken.decode(original.encode()) == original
    assert PageToken.decode(marked.encode()) == marked
    with pytest.raises(InvalidPageToken):
        replace(original, data_marker="not-a-marker")
