"""Sanitize isolated upstream simulator transcripts into checked-in wire evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from bunnyui_protocol_spike.framing import FrameDecoder, frame
from bunnyui_protocol_spike.generated.meshtastic import mesh_pb2
from bunnyui_protocol_spike.snapshot import redact
from google.protobuf.message import Message

BASE = Path(__file__).resolve().parents[1]


def changed_field_paths(before: Message, after: Message, prefix: str = "") -> list[str]:
    """Report changed field paths without exposing any values."""
    paths: list[str] = []
    for field in before.DESCRIPTOR.fields:
        path = f"{prefix}.{field.name}" if prefix else field.name
        original = getattr(before, field.name)
        sanitized = getattr(after, field.name)
        if field.message_type is None or field.is_repeated:
            if original != sanitized:
                paths.append(path)
        elif before.HasField(field.name) or after.HasField(field.name):
            paths.extend(changed_field_paths(original, sanitized, path))
    known = type(before)()
    known.CopyFrom(before)
    known.DiscardUnknownFields()
    if known.SerializeToString(deterministic=True) != before.SerializeToString(deterministic=True):
        paths.append(f"{prefix}.$unknown_fields" if prefix else "$unknown_fields")
    return paths


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("capture_directory", type=Path)
    args = parser.parse_args()
    for scenario in ("normal", "config-only", "nodes-only"):
        metadata = json.loads((args.capture_directory / f"{scenario}.json").read_text())
        if metadata.get(
            "evidence_kind"
        ) != "isolated_upstream_firmware_capture" or not metadata.get("synthetic"):
            raise SystemExit("only the isolated synthetic upstream firmware capture is permitted")
        raw = (args.capture_directory / f"{scenario}.bin").read_bytes()
        if hashlib.sha256(raw).hexdigest() != metadata["sha256"]:
            raise SystemExit("capture checksum mismatch")
        decoder = FrameDecoder()
        payloads = decoder.feed(raw)
        messages = [mesh_pb2.FromRadio.FromString(payload) for payload in payloads]
        decoder.finish()
        sanitized: list[bytes] = []
        labels: list[str] = []
        changes: list[dict[str, object]] = []
        for index, (original_payload, message) in enumerate(zip(payloads, messages, strict=True)):
            kind = message.WhichOneof("payload_variant")
            if kind not in {
                "my_info",
                "deviceuiConfig",
                "node_info",
                "metadata",
                "region_presets",
                "channel",
                "config",
                "moduleConfig",
                "fileInfo",
                "config_complete_id",
            }:
                raise SystemExit(f"unreviewed handshake payload: {kind}")
            clean = redact(message)
            encoded = clean.SerializeToString(deterministic=True)
            sanitized.append(frame(encoded))
            section = ""
            if kind == "config":
                section = "." + str(clean.config.WhichOneof("payload_variant"))
            elif kind == "moduleConfig":
                section = "." + str(clean.moduleConfig.WhichOneof("payload_variant"))
            labels.append(str(kind) + section)
            if encoded != original_payload:
                paths = changed_field_paths(message, clean)
                changes.append(
                    {
                        "frame_index": index,
                        "label": str(kind) + section,
                        "field_paths": paths,
                        "serialization_only": not paths,
                        "source_payload_bytes": len(original_payload),
                        "sanitized_payload_bytes": len(encoded),
                        "payload_byte_delta": len(encoded) - len(original_payload),
                    }
                )
        wire = b"".join(sanitized)
        output = BASE / "fixtures" / f"firmware-2.8.3-{scenario}.bin"
        output.write_bytes(wire)
        manifest = {
            "evidence_kind": "sanitized_isolated_upstream_firmware_capture",
            "synthetic": True,
            "sanitized": True,
            "scenario": scenario,
            "nonce": metadata["nonce"],
            "firmware": metadata["firmware"],
            "captured_at": metadata["captured_at"],
            "raw_capture_sha256": metadata["sha256"],
            "sanitized_sha256": hashlib.sha256(wire).hexdigest(),
            "frame_count": len(messages),
            "changed_frames": len(changes),
            "changes": changes,
            "sequence": labels,
        }
        output.with_suffix(".json").write_text(json.dumps(manifest, indent=2) + "\n")
        print(
            f"{scenario}: {len(messages)} frames, {len(wire)} sanitized bytes, "
            f"{len(changes)} changed frames"
        )


if __name__ == "__main__":
    main()
