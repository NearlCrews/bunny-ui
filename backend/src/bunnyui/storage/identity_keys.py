"""Persist bounded key evidence with the same trust rules used by command callers."""

import base64
from datetime import datetime
from typing import Any
from uuid import uuid7

from bunnyui.domain.identity import (
    KeyConflict,
    KeyEvidence,
    KeyTrust,
    NodeKeyState,
    UnverifiedKeyClaim,
    apply_key_evidence,
)
from bunnyui.domain.identity_views import IdentityKeyView
from bunnyui.domain.observations import Protocol, utc_now
from bunnyui.storage.identity_tables import IdentityHistoryRow, IdentityTrustRow
from bunnyui.storage.source_tables import NodeIdentityRow
from sqlalchemy.orm import Session

# The identity state that earlier releases stored for a signature-verified MeshCore sender.
# Readers of the projection still expect it instead of the trust value.
SIGNATURE_VERIFIED_STATE = "public_key_verified"
# Notes that describe a node whose selected key nothing has established yet.
UNVERIFIED_IDENTITY_NOTES = frozenset(
    {"identity_claim_unverified", "mqtt_identity_claim_unverified"}
)


def _encode(value: KeyEvidence | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return {
        "public_key": value.public_key.hex(),
        "trust": value.trust.value,
        "observed_at": value.observed_at.isoformat(),
    }


def _decode(value: dict[str, Any]) -> KeyEvidence:
    return KeyEvidence(
        bytes.fromhex(value["public_key"]),
        KeyTrust(value["trust"]),
        datetime.fromisoformat(value["observed_at"]),
    )


def _untracked_evidence(identity: NodeIdentityRow) -> KeyEvidence | None:
    """Derive the evidence of a node that was projected before it had a trust row."""
    if (
        identity.protocol == Protocol.MESHCORE.value
        and identity.identity_state == SIGNATURE_VERIFIED_STATE
        and identity.native_key is not None
    ):
        # A MeshCore node is its full key, so the verified key is the native one.
        key = bytes.fromhex(identity.native_key)
        return KeyEvidence(key, KeyTrust.SIGNATURE_VERIFIED, utc_now())
    stored = identity.public_key
    if stored is None or len(stored) != 32 or not any(stored):
        return None
    return KeyEvidence(stored, KeyTrust.UNVERIFIED_CLAIM, utc_now())


def load_key_state(identity: NodeIdentityRow, row: IdentityTrustRow | None) -> NodeKeyState:
    if row is None:
        return NodeKeyState(_untracked_evidence(identity))
    value = row.state
    established = _decode(value["established"]) if value.get("established") else None
    conflict = value.get("conflict")
    claim = value.get("unverified_claim")
    return NodeKeyState(
        established,
        KeyConflict(_decode(conflict["candidate"]), conflict["multiple"]) if conflict else None,
        UnverifiedKeyClaim(_decode(claim["evidence"]), claim["repeated"]) if claim else None,
    )


def key_view(identity: NodeIdentityRow, row: IdentityTrustRow | None) -> IdentityKeyView:
    state = load_key_state(identity, row)
    legacy_conflict = (
        row.state.get("legacy_conflict", False)
        if row is not None
        else identity.identity_state == "conflicted"
    )
    selected = state.selected_key
    conflicting = state.conflict.candidate.public_key if state.conflict else None
    return IdentityKeyView(
        identity.id,
        row.revision if row else 0,
        base64.b64encode(selected).decode() if selected else None,
        state.trust.value if state.trust else "unknown",
        bool(state.review_needed or legacy_conflict),
        base64.b64encode(conflicting).decode() if conflicting else None,
        state.unverified_claim is not None,
        row.updated_at if row else None,
    )


def _identity_state(state: NodeKeyState, conflict: bool) -> str:
    if conflict:
        return "conflicted"
    if state.trust is None or state.trusted_key is None:
        return "unverified"
    if state.trust is KeyTrust.SIGNATURE_VERIFIED:
        return SIGNATURE_VERIFIED_STATE
    return state.trust.value


def _project_key_state(identity: NodeIdentityRow, state: NodeKeyState, conflict: bool) -> None:
    """Make the node projection agree with its key state.

    A disagreeing unsigned claim is noted beside a trusted key without lowering its state.
    Only a conflict that needs review does that.
    """
    identity.public_key = state.selected_key
    identity.identity_state = _identity_state(state, conflict)
    notes = set(identity.notes) - {"public_key_claim_conflict", "unverified_public_key_claim"}
    if conflict:
        notes.add("public_key_claim_conflict")
    elif state.trusted_key is not None:
        notes -= UNVERIFIED_IDENTITY_NOTES
    if state.unverified_claim is not None:
        notes.add("unverified_public_key_claim")
    identity.notes = sorted(notes)


def save_key_state(
    session: Session,
    identity: NodeIdentityRow,
    row: IdentityTrustRow | None,
    state: NodeKeyState,
    evidence: KeyEvidence,
    action: str,
    *,
    legacy_conflict: bool = False,
) -> IdentityTrustRow:
    now = utc_now()
    conflict = state.review_needed or legacy_conflict
    if row is None:
        baseline = _untracked_evidence(identity)
        # A stored key that is not valid evidence still belongs in the history.
        baseline_key = baseline.public_key if baseline is not None else identity.public_key
        baseline_trust = baseline.trust if baseline is not None else KeyTrust.UNVERIFIED_CLAIM
        row = IdentityTrustRow(node_id=identity.id, revision=0)
        session.add(row)
        if baseline_key is not None:
            session.add(
                IdentityHistoryRow(
                    id=str(uuid7()),
                    node_id=identity.id,
                    occurred_at=now,
                    action="legacy_baseline",
                    public_key=baseline_key,
                    trust=baseline_trust.value,
                    conflict=identity.identity_state == "conflicted",
                )
            )
    row.revision += 1
    row.state = {
        "established": _encode(state.established),
        "conflict": {
            "candidate": _encode(state.conflict.candidate),
            "multiple": state.conflict.multiple,
        }
        if state.conflict
        else None,
        "unverified_claim": {
            "evidence": _encode(state.unverified_claim.evidence),
            "repeated": state.unverified_claim.repeated,
        }
        if state.unverified_claim
        else None,
        "legacy_conflict": legacy_conflict,
    }
    row.updated_at = now
    _project_key_state(identity, state, conflict)
    session.add(
        IdentityHistoryRow(
            id=str(uuid7()),
            node_id=identity.id,
            occurred_at=now,
            action=action,
            public_key=evidence.public_key,
            trust=evidence.trust.value,
            conflict=conflict,
        )
    )
    return row


def project_key_claim(
    session: Session, identity: NodeIdentityRow, key: bytes, trust: KeyTrust, occurred_at: datetime
) -> None:
    """Apply one report to a node whose identity row the caller has locked.

    Repeated evidence adds no revision and no history entry.
    """
    evidence = KeyEvidence(key, trust, occurred_at)
    row = session.get(IdentityTrustRow, identity.id)
    before = load_key_state(identity, row)
    state = apply_key_evidence(before, evidence)
    legacy = (
        bool(row.state.get("legacy_conflict"))
        if row is not None
        else identity.identity_state == "conflicted"
    )
    if state == before and row is not None:
        # An earlier release could relabel the projection without changing the trust row.
        _project_key_state(identity, state, state.review_needed or legacy)
        return
    save_key_state(
        session, identity, row, state, evidence, "observed_claim", legacy_conflict=legacy
    )
