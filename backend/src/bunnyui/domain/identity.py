"""Node key trust and reversible node links, without cryptography or persistence.

Trust levels are asserted by the caller, never verified here. Only the trusted internal
paths that completed a local radio handshake or checked a signature may supply
DIRECT_HANDSHAKE or SIGNATURE_VERIFIED. Everything else is an UNVERIFIED_CLAIM.

Every function returns a new value, or the same object when nothing changed, so a
repository can skip the write. Key history, authorization, revisions, and audit
entries belong to the caller.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Literal

from bunnyui.domain.observations import Protocol, require_utc
from bunnyui.domain.sources import SourceError, identifier

PUBLIC_KEY_BYTES = 32
MIN_LINK_MEMBERS = 2
MAX_LINK_MEMBERS = 32

type IdentityErrorCode = Literal[
    "invalid_node_public_key",
    "invalid_key_trust",
    "invalid_key_time",
    "invalid_key_evidence",
    "invalid_key_state",
    "operator_decision_required",
    "invalid_link_member",
    "invalid_link_group_size",
    "duplicate_link_member",
    "link_network_mismatch",
    "link_protocol_mismatch",
]


class IdentityError(ValueError):
    """A stable failure code that never includes the rejected value."""

    def __init__(self, code: IdentityErrorCode) -> None:
        self.code: IdentityErrorCode = code
        super().__init__(code)


class KeyTrust(StrEnum):
    """How a key came to be associated with a node."""

    UNVERIFIED_CLAIM = "unverified_claim"
    DIRECT_HANDSHAKE = "direct_handshake"
    SIGNATURE_VERIFIED = "signature_verified"
    OPERATOR_PINNED = "operator_pinned"


# A direct handshake and a verified signature are equally strong, so neither relabels the other.
_STRENGTH = {
    KeyTrust.UNVERIFIED_CLAIM: 0,
    KeyTrust.DIRECT_HANDSHAKE: 1,
    KeyTrust.SIGNATURE_VERIFIED: 1,
    KeyTrust.OPERATOR_PINNED: 2,
}


@dataclass(frozen=True, slots=True)
class KeyEvidence:
    """One full public key, its provenance, and the host time of the report or decision."""

    public_key: bytes = field(repr=False)
    trust: KeyTrust
    observed_at: datetime

    def __post_init__(self) -> None:
        # An all-zero key means unset in both protocols.
        if (
            type(self.public_key) is not bytes
            or len(self.public_key) != PUBLIC_KEY_BYTES
            or not any(self.public_key)
        ):
            raise IdentityError("invalid_node_public_key")
        if type(self.trust) is not KeyTrust:
            raise IdentityError("invalid_key_trust")
        if type(self.observed_at) is not datetime:
            raise IdentityError("invalid_key_time")
        try:
            require_utc(self.observed_at)
        except ValueError:
            raise IdentityError("invalid_key_time") from None

    @property
    def trusted(self) -> bool:
        return self.trust is not KeyTrust.UNVERIFIED_CLAIM


@dataclass(frozen=True, slots=True)
class KeyConflict:
    """A different key that needs operator review.

    The candidate is the strongest conflicting evidence, and the first one seen at that
    strength. `multiple` records that at least one other conflicting key was also seen.
    """

    candidate: KeyEvidence
    multiple: bool = False

    def __post_init__(self) -> None:
        if (
            type(self.candidate) is not KeyEvidence
            or self.candidate.trust is KeyTrust.OPERATOR_PINNED
            or type(self.multiple) is not bool
        ):
            raise IdentityError("invalid_key_state")


@dataclass(frozen=True, slots=True)
class UnverifiedKeyClaim:
    """The first unsigned claim that disagreed with a trusted key.

    `repeated` records any further disagreeing claim, including one for a different key,
    because a forger can rotate keys.
    """

    evidence: KeyEvidence
    repeated: bool = False

    def __post_init__(self) -> None:
        if (
            type(self.evidence) is not KeyEvidence
            or self.evidence.trusted
            or type(self.repeated) is not bool
        ):
            raise IdentityError("invalid_key_state")


@dataclass(frozen=True, slots=True)
class NodeKeyState:
    """The bounded key state of one node. The default is a node with no known key."""

    established: KeyEvidence | None = None
    conflict: KeyConflict | None = None
    unverified_claim: UnverifiedKeyClaim | None = None

    def __post_init__(self) -> None:
        established, conflict, claim = self.established, self.conflict, self.unverified_claim
        if established is None:
            valid = conflict is None and claim is None
        else:
            valid = (
                type(established) is KeyEvidence
                and (
                    conflict is None
                    or (
                        type(conflict) is KeyConflict
                        and conflict.candidate.public_key != established.public_key
                    )
                )
                and (
                    claim is None
                    or (
                        type(claim) is UnverifiedKeyClaim
                        and established.trusted
                        and claim.evidence.public_key != established.public_key
                    )
                )
            )
        if not valid:
            raise IdentityError("invalid_key_state")

    @property
    def selected_key(self) -> bytes | None:
        """The key in use for this node, which can still be unverified."""
        return self.established.public_key if self.established else None

    @property
    def trust(self) -> KeyTrust | None:
        return self.established.trust if self.established else None

    @property
    def trusted_key(self) -> bytes | None:
        """The selected key when it is trusted. Check `review_needed` before using it."""
        return self.selected_key if self.established and self.established.trusted else None

    @property
    def review_needed(self) -> bool:
        """Direct messages, administration, and automation stay suspended while true."""
        return self.conflict is not None

    @property
    def attention_needed(self) -> bool:
        """An open conflict or a recorded claim. A claim alone suspends nothing."""
        return self.review_needed or self.unverified_claim is not None


def apply_key_evidence(state: NodeKeyState, evidence: KeyEvidence) -> NodeKeyState:
    """Apply one reported key without ever replacing an established key.

    - The first key is established with the trust of its evidence.
    - A matching key can raise trust. It never lowers trust or dismisses a conflict.
    - An unsigned different key is only recorded when the established key is trusted.
    - Any other different key opens or updates a conflict that needs review.

    Evidence is applied in call order. Its time is recorded and never ranks it, so a
    delayed report of a mismatch still needs review. Repeated forged claims stop changing
    the state, so they cannot keep invalidating the revision that an operator is reviewing.
    """
    _require_state(state)
    if type(evidence) is not KeyEvidence:
        raise IdentityError("invalid_key_evidence")
    if evidence.trust is KeyTrust.OPERATOR_PINNED:
        raise IdentityError("operator_decision_required")
    established = state.established
    if established is None:
        return NodeKeyState(established=evidence)
    if evidence.public_key == established.public_key:
        return replace(state, established=evidence) if _stronger(evidence, established) else state
    if established.trusted and not evidence.trusted:
        claim = _record_claim(state.unverified_claim, evidence)
        return state if claim is state.unverified_claim else replace(state, unverified_claim=claim)
    conflict = _record_conflict(state.conflict, evidence)
    return state if conflict is state.conflict else replace(state, conflict=conflict)


def pin_key(state: NodeKeyState, public_key: bytes, decided_at: datetime) -> NodeKeyState:
    """Establish the key that an operator explicitly chose, and clear reviewed findings.

    This covers both a first pin and conflict resolution. The choice can be the retained
    key, the candidate, or a key confirmed elsewhere. The caller authorizes the operator
    and compares the reviewed revision, so that newer evidence is not cleared unseen.
    """
    _require_state(state)
    return NodeKeyState(KeyEvidence(public_key, KeyTrust.OPERATOR_PINNED, decided_at))


@dataclass(frozen=True, slots=True)
class LinkMember:
    """An existing node's immutable ID and the scope that it was recorded in."""

    node_id: str
    network_id: str
    protocol: Protocol

    def __post_init__(self) -> None:
        for value in (self.node_id, self.network_id):
            if type(value) is not str:
                raise IdentityError("invalid_link_member")
            try:
                identifier(value)
            except SourceError:
                raise IdentityError("invalid_link_member") from None
        if type(self.protocol) is not Protocol:
            raise IdentityError("invalid_link_member")


def validate_link_group(members: Sequence[LinkMember]) -> tuple[LinkMember, ...]:
    """Check an explicit operator link and return its members ordered by node ID.

    A group only names nodes to read together. It selects no primary node and carries no
    key, observation, or binding, so nothing is merged or moved, and removing the group
    restores independent histories. The caller loads each member's scope from storage and
    checks whether a node already belongs to another group.
    """
    if (
        not isinstance(members, (list, tuple))
        or not MIN_LINK_MEMBERS <= len(members) <= MAX_LINK_MEMBERS
    ):
        raise IdentityError("invalid_link_group_size")
    if any(type(member) is not LinkMember for member in members):
        raise IdentityError("invalid_link_member")
    if len({member.node_id for member in members}) != len(members):
        raise IdentityError("duplicate_link_member")
    if len({member.network_id for member in members}) != 1:
        raise IdentityError("link_network_mismatch")
    if len({member.protocol for member in members}) != 1:
        raise IdentityError("link_protocol_mismatch")
    return tuple(sorted(members, key=lambda member: member.node_id))


def _require_state(state: NodeKeyState) -> None:
    if type(state) is not NodeKeyState:
        raise IdentityError("invalid_key_state")


def _stronger(evidence: KeyEvidence, current: KeyEvidence) -> bool:
    return _STRENGTH[evidence.trust] > _STRENGTH[current.trust]


def _record_claim(current: UnverifiedKeyClaim | None, evidence: KeyEvidence) -> UnverifiedKeyClaim:
    if current is None:
        return UnverifiedKeyClaim(evidence)
    # Equal evidence is the same report applied again, not a repeated claim.
    if current.repeated or evidence == current.evidence:
        return current
    return replace(current, repeated=True)


def _record_conflict(current: KeyConflict | None, evidence: KeyEvidence) -> KeyConflict:
    if current is None:
        return KeyConflict(evidence)
    multiple = current.multiple or evidence.public_key != current.candidate.public_key
    if _stronger(evidence, current.candidate):
        return KeyConflict(evidence, multiple)
    return current if multiple == current.multiple else replace(current, multiple=multiple)
