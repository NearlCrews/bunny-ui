"""Key trust transitions and explicit link validation with fictional keys and nodes."""

from collections.abc import Callable
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, cast

import pytest
from bunnyui.domain.identity import (
    MAX_LINK_MEMBERS,
    IdentityError,
    KeyConflict,
    KeyEvidence,
    KeyTrust,
    LinkMember,
    NodeKeyState,
    UnverifiedKeyClaim,
    apply_key_evidence,
    pin_key,
    validate_link_group,
)
from bunnyui.domain.observations import Protocol

_AT = datetime(2026, 12, 24, 12, tzinfo=UTC)
_KEY_A, _KEY_B, _KEY_C = (bytes([value]) * 32 for value in (0xA1, 0xB2, 0xC3))
_UNVERIFIED = KeyTrust.UNVERIFIED_CLAIM
_DIRECT = KeyTrust.DIRECT_HANDSHAKE
_SIGNED = KeyTrust.SIGNATURE_VERIFIED
_PINNED = KeyTrust.OPERATOR_PINNED


def _evidence(key: bytes, trust: KeyTrust, minutes: int = 0) -> KeyEvidence:
    return KeyEvidence(key, trust, _AT + timedelta(minutes=minutes))


def _established(trust: KeyTrust, key: bytes = _KEY_A) -> NodeKeyState:
    return NodeKeyState(established=_evidence(key, trust))


def _member(
    node: str, network: str = "network-1", protocol: Protocol = Protocol.MESHTASTIC
) -> LinkMember:
    return LinkMember(node, network, protocol)


def _code(action: Callable[[], object]) -> str:
    with pytest.raises(IdentityError) as failure:
        action()
    assert str(failure.value) == failure.value.code
    return failure.value.code


def test_a_node_without_a_key_has_nothing_selected_or_flagged() -> None:
    state = NodeKeyState()
    assert (state.selected_key, state.trusted_key, state.trust) == (None, None, None)
    assert not state.review_needed
    assert not state.attention_needed


@pytest.mark.parametrize("trust", [_UNVERIFIED, _DIRECT, _SIGNED])
def test_first_key_keeps_the_trust_of_its_evidence(trust: KeyTrust) -> None:
    state = apply_key_evidence(NodeKeyState(), _evidence(_KEY_A, trust))
    assert state.selected_key == _KEY_A
    assert state.trust is trust
    assert state.trusted_key == (None if trust is _UNVERIFIED else _KEY_A)
    assert not state.attention_needed


@pytest.mark.parametrize("trust", [_PINNED, _DIRECT, _SIGNED])
def test_unsigned_forgery_is_recorded_without_freezing_a_trusted_key(trust: KeyTrust) -> None:
    before = _established(trust)
    forged = _evidence(_KEY_B, _UNVERIFIED, 1)
    state = apply_key_evidence(before, forged)
    assert state.trusted_key == _KEY_A
    assert state.established == before.established
    assert not state.review_needed
    assert state.attention_needed
    assert state.unverified_claim == UnverifiedKeyClaim(forged)


def test_a_flood_of_rotating_forged_keys_settles_after_the_second_claim() -> None:
    first = apply_key_evidence(_established(_PINNED), _evidence(_KEY_B, _UNVERIFIED, 1))
    settled = apply_key_evidence(first, _evidence(_KEY_C, _UNVERIFIED, 2))
    assert settled.unverified_claim is not None
    assert settled.unverified_claim.repeated
    assert settled.unverified_claim.evidence.public_key == _KEY_B
    state = settled
    for value in range(1, 100):
        state = apply_key_evidence(state, _evidence(bytes([value]) * 32, _UNVERIFIED, value))
    assert state is settled
    assert not state.review_needed


def test_reapplying_one_report_is_not_a_repeated_claim() -> None:
    forged = _evidence(_KEY_B, _UNVERIFIED, 1)
    state = apply_key_evidence(_established(_DIRECT), forged)
    assert apply_key_evidence(state, forged) is state
    later = apply_key_evidence(state, _evidence(_KEY_B, _UNVERIFIED, 2))
    assert later.unverified_claim == UnverifiedKeyClaim(forged, repeated=True)


@pytest.mark.parametrize("prior", [_UNVERIFIED, _PINNED, _DIRECT, _SIGNED])
@pytest.mark.parametrize("trust", [_DIRECT, _SIGNED])
def test_direct_or_signed_mismatch_needs_review_and_keeps_the_earlier_key(
    prior: KeyTrust, trust: KeyTrust
) -> None:
    before = _established(prior)
    mismatch = _evidence(_KEY_B, trust, 1)
    state = apply_key_evidence(before, mismatch)
    assert state.review_needed
    assert state.established == before.established
    assert state.conflict == KeyConflict(mismatch)
    assert state.unverified_claim is None


def test_a_different_claim_conflicts_when_the_earlier_key_is_unverified() -> None:
    state = apply_key_evidence(_established(_UNVERIFIED), _evidence(_KEY_B, _UNVERIFIED, 1))
    assert state.review_needed
    assert state.selected_key == _KEY_A
    assert state.trusted_key is None


def test_a_mismatch_reported_late_still_needs_review() -> None:
    state = apply_key_evidence(_established(_PINNED), _evidence(_KEY_B, _DIRECT, -60))
    assert state.review_needed


@pytest.mark.parametrize("trust", [_UNVERIFIED, _DIRECT, _SIGNED])
def test_matching_evidence_does_not_dismiss_an_unresolved_conflict(trust: KeyTrust) -> None:
    conflicted = apply_key_evidence(_established(_UNVERIFIED), _evidence(_KEY_B, _SIGNED, 1))
    state = apply_key_evidence(conflicted, _evidence(_KEY_A, trust, 2))
    assert state.review_needed
    assert state.conflict == conflicted.conflict
    assert state.trust is trust


def test_matching_evidence_does_not_dismiss_a_recorded_claim() -> None:
    claimed = apply_key_evidence(_established(_DIRECT), _evidence(_KEY_B, _UNVERIFIED, 1))
    assert apply_key_evidence(claimed, _evidence(_KEY_A, _DIRECT, 2)) is claimed


@pytest.mark.parametrize(
    ("prior", "reported", "expected"),
    [
        (_UNVERIFIED, _DIRECT, _DIRECT),
        (_UNVERIFIED, _SIGNED, _SIGNED),
        (_DIRECT, _UNVERIFIED, _DIRECT),
        (_DIRECT, _SIGNED, _DIRECT),
        (_SIGNED, _DIRECT, _SIGNED),
        (_PINNED, _UNVERIFIED, _PINNED),
        (_PINNED, _SIGNED, _PINNED),
    ],
)
def test_matching_evidence_raises_trust_and_never_lowers_it(
    prior: KeyTrust, reported: KeyTrust, expected: KeyTrust
) -> None:
    before = _established(prior)
    state = apply_key_evidence(before, _evidence(_KEY_A, reported, 1))
    assert state.trust is expected
    assert state.selected_key == _KEY_A
    assert (state is before) == (prior is expected)


def test_conflict_review_shows_the_strongest_candidate_and_that_others_exist() -> None:
    weak = apply_key_evidence(_established(_UNVERIFIED), _evidence(_KEY_B, _UNVERIFIED, 1))
    signed = _evidence(_KEY_C, _SIGNED, 2)
    state = apply_key_evidence(weak, signed)
    assert state.conflict == KeyConflict(signed, multiple=True)
    # Equal and weaker evidence cannot replace the candidate or change the reviewed state.
    assert apply_key_evidence(state, _evidence(_KEY_B, _DIRECT, 3)) is state
    assert apply_key_evidence(state, _evidence(_KEY_B, _UNVERIFIED, 4)) is state


def test_stronger_evidence_for_the_same_candidate_is_still_one_candidate() -> None:
    weak = apply_key_evidence(_established(_UNVERIFIED), _evidence(_KEY_B, _UNVERIFIED, 1))
    signed = _evidence(_KEY_B, _SIGNED, 2)
    assert apply_key_evidence(weak, signed).conflict == KeyConflict(signed, multiple=False)


def test_unsigned_claims_do_not_change_an_open_conflict_on_a_trusted_key() -> None:
    conflicted = apply_key_evidence(_established(_PINNED), _evidence(_KEY_B, _DIRECT, 1))
    state = apply_key_evidence(conflicted, _evidence(_KEY_C, _UNVERIFIED, 2))
    assert state.conflict == conflicted.conflict
    assert state.unverified_claim is not None


@pytest.mark.parametrize("chosen", [_KEY_A, _KEY_B, _KEY_C])
def test_operator_resolution_pins_the_chosen_key_and_clears_reviewed_findings(
    chosen: bytes,
) -> None:
    state = apply_key_evidence(_established(_DIRECT), _evidence(_KEY_B, _UNVERIFIED, 1))
    state = apply_key_evidence(state, _evidence(_KEY_B, _SIGNED, 2))
    assert state.review_needed
    decided_at = _AT + timedelta(minutes=3)
    resolved = pin_key(state, chosen, decided_at)
    assert resolved == NodeKeyState(KeyEvidence(chosen, _PINNED, decided_at))
    assert resolved.trusted_key == chosen
    assert not resolved.attention_needed


def test_a_rejected_key_seen_again_after_resolution_needs_review_again() -> None:
    conflicted = apply_key_evidence(_established(_DIRECT), _evidence(_KEY_B, _DIRECT, 1))
    resolved = pin_key(conflicted, _KEY_A, _AT + timedelta(minutes=2))
    assert not apply_key_evidence(resolved, _evidence(_KEY_B, _UNVERIFIED, 3)).review_needed
    assert apply_key_evidence(resolved, _evidence(_KEY_B, _DIRECT, 3)).review_needed


def test_an_operator_can_pin_a_node_before_any_key_is_observed() -> None:
    assert pin_key(NodeKeyState(), _KEY_A, _AT).trusted_key == _KEY_A


@pytest.mark.parametrize("state", [NodeKeyState(), _established(_UNVERIFIED)])
def test_observed_evidence_cannot_claim_an_operator_decision(state: NodeKeyState) -> None:
    pinned = _evidence(_KEY_A, _PINNED)
    assert _code(lambda: apply_key_evidence(state, pinned)) == "operator_decision_required"


@pytest.mark.parametrize(
    "key",
    [
        b"",
        b"\xa1" * 31,
        b"\xa1" * 33,
        bytes(32),
        bytearray(_KEY_A),
        memoryview(_KEY_A),
        _KEY_A.hex(),
        "a" * 32,
        None,
    ],
)
def test_malformed_keys_are_rejected_everywhere(key: object) -> None:
    value = cast(Any, key)
    assert _code(lambda: KeyEvidence(value, _DIRECT, _AT)) == "invalid_node_public_key"
    assert _code(lambda: pin_key(NodeKeyState(), value, _AT)) == "invalid_node_public_key"


@pytest.mark.parametrize("trust", ["direct_handshake", "public_key_verified", "", None, 1, True])
def test_provenance_must_be_a_known_trust_value(trust: object) -> None:
    assert _code(lambda: KeyEvidence(_KEY_A, cast(Any, trust), _AT)) == "invalid_key_trust"


@pytest.mark.parametrize(
    "observed_at",
    [
        datetime(2026, 12, 24, 12),
        datetime(2026, 12, 24, 12, tzinfo=timezone(timedelta(hours=2))),
        _AT.date(),
        _AT.isoformat(),
        _AT.timestamp(),
        None,
    ],
)
def test_times_must_be_aware_utc(observed_at: object) -> None:
    value = cast(Any, observed_at)
    assert _code(lambda: KeyEvidence(_KEY_A, _DIRECT, value)) == "invalid_key_time"
    assert _code(lambda: pin_key(NodeKeyState(), _KEY_A, value)) == "invalid_key_time"


def test_functions_reject_values_of_the_wrong_type() -> None:
    evidence = _evidence(_KEY_A, _DIRECT)
    no_state = cast(Any, None)
    raw_key = cast(Any, _KEY_A)
    assert _code(lambda: apply_key_evidence(no_state, evidence)) == "invalid_key_state"
    assert _code(lambda: pin_key(no_state, _KEY_A, _AT)) == "invalid_key_state"
    assert _code(lambda: apply_key_evidence(NodeKeyState(), raw_key)) == "invalid_key_evidence"


@pytest.mark.parametrize(
    "build",
    [
        lambda: NodeKeyState(conflict=KeyConflict(_evidence(_KEY_B, _SIGNED))),
        lambda: NodeKeyState(unverified_claim=UnverifiedKeyClaim(_evidence(_KEY_B, _UNVERIFIED))),
        lambda: replace(_established(_DIRECT), conflict=KeyConflict(_evidence(_KEY_A, _SIGNED))),
        lambda: replace(
            _established(_DIRECT),
            unverified_claim=UnverifiedKeyClaim(_evidence(_KEY_A, _UNVERIFIED)),
        ),
        lambda: replace(
            _established(_UNVERIFIED),
            unverified_claim=UnverifiedKeyClaim(_evidence(_KEY_B, _UNVERIFIED)),
        ),
        lambda: KeyConflict(_evidence(_KEY_B, _PINNED)),
        lambda: KeyConflict(_evidence(_KEY_B, _SIGNED), cast(Any, 1)),
        lambda: UnverifiedKeyClaim(_evidence(_KEY_B, _SIGNED)),
        lambda: NodeKeyState(cast(Any, _KEY_A)),
    ],
)
def test_inconsistent_stored_state_is_rejected(build: Callable[[], object]) -> None:
    assert _code(build) == "invalid_key_state"


def test_state_rebuilds_from_plain_column_values() -> None:
    state = apply_key_evidence(_established(_DIRECT), _evidence(_KEY_B, _SIGNED, 1))
    state = apply_key_evidence(state, _evidence(_KEY_C, _UNVERIFIED, 2))

    def reload(evidence: KeyEvidence) -> KeyEvidence:
        return KeyEvidence(
            bytes.fromhex(evidence.public_key.hex()),
            KeyTrust(str(evidence.trust)),
            datetime.fromisoformat(evidence.observed_at.isoformat()),
        )

    assert state.established and state.conflict and state.unverified_claim
    assert state == NodeKeyState(
        reload(state.established),
        KeyConflict(reload(state.conflict.candidate), state.conflict.multiple),
        UnverifiedKeyClaim(
            reload(state.unverified_claim.evidence), state.unverified_claim.repeated
        ),
    )


def test_transitions_leave_their_inputs_unchanged() -> None:
    before = _established(_DIRECT)
    evidence = _evidence(_KEY_B, _SIGNED, 1)
    conflicted = apply_key_evidence(before, evidence)
    pin_key(conflicted, _KEY_B, _AT)
    assert before == _established(_DIRECT)
    assert evidence == _evidence(_KEY_B, _SIGNED, 1)
    assert conflicted.review_needed
    with pytest.raises(FrozenInstanceError):
        cast(Any, before).conflict = None
    with pytest.raises(FrozenInstanceError):
        cast(Any, evidence).public_key = _KEY_A


def test_representations_omit_key_bytes() -> None:
    state = apply_key_evidence(_established(_DIRECT), _evidence(_KEY_B, _SIGNED, 1))
    state = apply_key_evidence(state, _evidence(_KEY_C, _UNVERIFIED, 2))
    text = repr(state)
    assert "public_key" not in text
    for key in (_KEY_A, _KEY_B, _KEY_C):
        assert repr(key) not in text
        assert key.hex() not in text


@pytest.mark.parametrize("protocol", list(Protocol))
def test_link_members_keep_their_original_identities_in_a_stable_order(protocol: Protocol) -> None:
    first, second = _member("node-a", protocol=protocol), _member("node-b", protocol=protocol)
    members = [second, first]
    group = validate_link_group(members)
    assert group == validate_link_group((first, second)) == (first, second)
    assert group[0] is first
    assert group[1] is second
    assert members == [second, first]
    with pytest.raises(FrozenInstanceError):
        cast(Any, first).node_id = "node-b"


@pytest.mark.parametrize(
    ("count", "accepted"),
    [(0, False), (1, False), (2, True), (MAX_LINK_MEMBERS, True), (MAX_LINK_MEMBERS + 1, False)],
)
def test_link_groups_hold_2_to_32_members(count: int, accepted: bool) -> None:
    members = [_member(f"node-{index:02}") for index in range(count)]
    if accepted:
        assert len(validate_link_group(members)) == count
    else:
        assert _code(lambda: validate_link_group(members)) == "invalid_link_group_size"


@pytest.mark.parametrize(
    ("members", "code"),
    [
        ([_member("node-a"), _member("node-a")], "duplicate_link_member"),
        ([_member("node-a"), _member("node-b"), _member("node-a")], "duplicate_link_member"),
        ([_member("node-a"), _member("node-b", "network-2")], "link_network_mismatch"),
        (
            [_member("node-a"), _member("node-b", protocol=Protocol.MESHCORE)],
            "link_protocol_mismatch",
        ),
        ([_member("node-a"), "node-b"], "invalid_link_member"),
        ("node-a", "invalid_link_group_size"),
        (None, "invalid_link_group_size"),
    ],
)
def test_invalid_link_groups_are_rejected(members: object, code: str) -> None:
    assert _code(lambda: validate_link_group(cast(Any, members))) == code


@pytest.mark.parametrize("value", ["", " node-a", "node a", "node-a\n", "n" * 121, None, 7])
def test_link_members_require_bounded_identifiers(value: object) -> None:
    text = cast(Any, value)
    assert _code(lambda: _member(text)) == "invalid_link_member"
    assert _code(lambda: _member("node-a", text)) == "invalid_link_member"


@pytest.mark.parametrize("protocol", ["meshtastic", "other", None])
def test_link_members_require_a_known_protocol(protocol: object) -> None:
    assert _code(lambda: _member("node-a", protocol=cast(Any, protocol))) == "invalid_link_member"
