"""Canonical metadata-only observation serialization for durable boundaries.

Meshtastic records keep their original unversioned form, so saved receipts, spool
entries, and retries stay byte-compatible. MeshCore records carry a schema version.
"""

import json
import re
import unicodedata
from dataclasses import asdict, replace
from datetime import datetime
from typing import Any

from bunnyui.domain.ingestion import (
    MeshObservation,
    NeighborEntry,
    NeighborReport,
    NodeClaim,
    PositionSample,
    PublicKeyClaim,
    RouteReport,
    TelemetryValue,
)
from bunnyui.domain.observations import Protocol
from bunnyui.domain.sources import SourceError

OPAQUE_STATES = {"encrypted_no_matching_key", "encrypted_to_other_node"}
DECODED_STATES = {"decoded_by_gateway", "decrypted_by_hoptrellis", "decoded_by_radio"}
MESHCORE_SCHEMA_VERSION = 2
MESHCORE_FIELDS = (
    "protocol",
    "sender_key",
    "destination_key",
    "gateway_key",
    "key_claim",
    "path_refs",
    "route_type",
)
MESHCORE_CONNECTIONS = {"serial", "bluetooth", "tcp"}
MAX_CLAIM_TEXT = 120
# A MeshCore path or trace body never exceeds the 184-byte payload limit.
MAX_PATH_REFS = 184
_PUBLIC_KEY = re.compile(r"[0-9a-f]{64}")
# Eight bytes is the longest hash a trace can use. A full key is never a reference.
_PATH_REF = re.compile(r"(?:[0-9a-f]{2}){1,8}")


def encode_observation(observation: MeshObservation) -> dict[str, Any]:
    """Persist normalized metadata, never successfully decoded ciphertext or bodies."""
    payload = asdict(replace(observation, message=None))
    del payload["message"]
    if payload["channel_hash"] is None:
        # Records without this value keep the form that they always had.
        del payload["channel_hash"]
    if payload["neighbors"] is not None:
        for entry in payload["neighbors"]["neighbors"]:
            if entry["heard_at"] is None:
                del entry["heard_at"]
    if observation.ingest_class == "local_report":
        payload["rssi_dbm"] = payload["snr_db"] = None
    if observation.decode_state not in OPAQUE_STATES or observation.port is not None:
        payload["ciphertext"] = None
    if observation.decode_state not in DECODED_STATES:
        for name in ("node_claim", "key_claim", "position", "neighbors", "traceroute"):
            payload[name] = None
        payload["telemetry"] = ()
    if observation.protocol == Protocol.MESHCORE:
        _require_meshcore(observation)
        payload["ciphertext"] = None
        if payload["key_claim"] is not None:
            for name in ("name", "firmware", "role"):
                payload["key_claim"][name] = _claim_text(payload["key_claim"][name])
        payload["schema_version"] = MESHCORE_SCHEMA_VERSION
    elif observation.protocol == Protocol.MESHTASTIC:
        for name in MESHCORE_FIELDS:
            del payload[name]
    else:
        raise SourceError("unsupported_observation_protocol")
    encoded = json.dumps(
        payload,
        allow_nan=False,
        default=lambda value: value.isoformat() if isinstance(value, datetime) else value.hex(),
    )
    if len(encoded.encode()) > 65_536:
        raise SourceError("observation_metadata_limit")
    return json.loads(encoded)


def decode_observation(payload: dict[str, Any]) -> MeshObservation:
    data = dict(payload)
    if "message" in data:
        # The writer always removes it. A stored body must never come back into use.
        raise SourceError("unsupported_observation_version")
    if "schema_version" in data:
        if data.pop("schema_version") != MESHCORE_SCHEMA_VERSION:
            raise SourceError("unsupported_observation_version")
        if data.get("protocol") != Protocol.MESHCORE:
            raise SourceError("unsupported_observation_protocol")
        data["path_refs"] = tuple(data.get("path_refs", ()))
        if data.get("key_claim"):
            data["key_claim"] = PublicKeyClaim(**data["key_claim"])
    elif any(name in data for name in MESHCORE_FIELDS):
        # The unversioned writer never emitted these fields.
        raise SourceError("unsupported_observation_version")
    data["received_at"] = datetime.fromisoformat(data["received_at"])
    if data.get("reported_at") is not None:
        data["reported_at"] = datetime.fromisoformat(data["reported_at"])
    if data.get("ciphertext") is not None:
        data["ciphertext"] = bytes.fromhex(data["ciphertext"])
    if data.get("node_claim"):
        claim = dict(data["node_claim"])
        if claim.get("public_key") is not None:
            claim["public_key"] = bytes.fromhex(claim["public_key"])
        data["node_claim"] = NodeClaim(**claim)
    if data.get("position"):
        position = dict(data["position"])
        if position.get("fix_time") is not None:
            position["fix_time"] = datetime.fromisoformat(position["fix_time"])
        data["position"] = PositionSample(**position)
    if data.get("neighbors"):
        report = dict(data["neighbors"])
        report["neighbors"] = tuple(
            NeighborEntry(**entry | {"heard_at": datetime.fromisoformat(entry["heard_at"])})
            if entry.get("heard_at")
            else NeighborEntry(**entry)
            for entry in report["neighbors"]
        )
        data["neighbors"] = NeighborReport(**report)
    data["telemetry"] = tuple(TelemetryValue(**entry) for entry in data.get("telemetry", ()))
    if data.get("traceroute"):
        route = dict(data["traceroute"])
        for name in ("forward", "reverse", "forward_snr_db", "reverse_snr_db"):
            route[name] = tuple(route[name])
        # Records from before these values never had them.
        for name in ("forward_mqtt", "reverse_mqtt"):
            route[name] = tuple(route.get(name, ()))
        data["traceroute"] = RouteReport(**route)
    data["notes"] = tuple(data.get("notes", ()))
    observation = MeshObservation(**data)
    if observation.protocol == Protocol.MESHCORE:
        _require_meshcore(observation)
        if observation.ciphertext is not None:
            raise SourceError("invalid_meshcore_observation")
    return observation


def _require_meshcore(observation: MeshObservation) -> None:
    """Reject adapter mistakes that would give MeshCore data another protocol's meaning.

    Every check covers a value the adapter chooses. Nothing a remote sender controls
    can fail here, because a rejected observation ends its collection session.
    """
    keys = [observation.sender_key, observation.destination_key, observation.gateway_key]
    if observation.key_claim is not None:
        keys.append(observation.key_claim.public_key)
    integer_identities = (
        observation.native_sender,
        observation.native_destination,
        observation.gateway_id,
        observation.node_claim,
        observation.neighbors,
        observation.traceroute,
    )
    if (
        any(value is not None for value in integer_identities)
        or observation.packet_id != 0
        or any(key is not None and not _PUBLIC_KEY.fullmatch(key) for key in keys)
        or len(observation.path_refs) > MAX_PATH_REFS
        or not all(_PATH_REF.fullmatch(ref) for ref in observation.path_refs)
        or observation.route_type not in {None, 0, 1, 2, 3}
        or observation.connection not in MESHCORE_CONNECTIONS
        # Any other kind would pass the fingerprint boundary without a key.
        or observation.fingerprint_kind.partition(".")[0] != "decoded_payload"
    ):
        raise SourceError("invalid_meshcore_observation")


def _claim_text(value: str | None) -> str | None:
    """Drop sender-supplied text that PostgreSQL or the node catalog cannot store."""
    if (
        value is None
        or not 1 <= len(value) <= MAX_CLAIM_TEXT
        or any(unicodedata.category(char) in {"Cc", "Cs"} for char in value)
    ):
        return None
    return value
