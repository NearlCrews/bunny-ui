"""Capture only a disposable simulator's handshake inside its network namespace.

This small, independent wire inspector is experiment tooling, not an application
decoder. It needs no SDK and never accepts a remote host or a command packet.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import socket
import struct
import time
from pathlib import Path
from typing import cast


def read_varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 70, 7):
        if offset >= len(data):
            raise ValueError("Truncated protobuf varint")
        byte = data[offset]
        offset += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, offset
    raise ValueError("Oversized protobuf varint")


def fields(data: bytes) -> dict[int, int | bytes]:
    """Inspect top-level tags only, retaining scalar values and nested bytes."""
    result: dict[int, int | bytes] = {}
    offset = 0
    while offset < len(data):
        tag, offset = read_varint(data, offset)
        number, wire_type = tag >> 3, tag & 7
        if number == 0:
            raise ValueError("Invalid protobuf field zero")
        if wire_type == 0:
            value, offset = read_varint(data, offset)
            result[number] = value
        elif wire_type in (1, 5):
            size = 8 if wire_type == 1 else 4
            if offset + size > len(data):
                raise ValueError("Truncated fixed-width protobuf field")
            result[number] = data[offset : offset + size]
            offset += size
        elif wire_type == 2:
            size, offset = read_varint(data, offset)
            if offset + size > len(data):
                raise ValueError("Truncated protobuf bytes")
            result[number] = data[offset : offset + size]
            offset += size
        else:
            raise ValueError("Unsupported protobuf wire type")
    return result


def encode_varint(value: int) -> bytes:
    if not 0 <= value <= 0xFFFFFFFF:
        raise ValueError("Handshake nonce must be an unsigned 32-bit value")
    encoded = bytearray()
    while value > 127:
        encoded.append((value & 127) | 128)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def timestamp() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


def connect(deadline: float, port: int = 4403) -> socket.socket:
    while time.monotonic() < deadline:
        try:
            connection = socket.create_connection(("127.0.0.1", port), timeout=1)
            connection.settimeout(1)
            return connection
        except ConnectionRefusedError, TimeoutError:
            time.sleep(0.2)
    raise TimeoutError("Isolated simulator did not become ready")


def capture_scenario(
    scenario: dict[str, object], pins: dict[str, object], expected: dict[str, object]
) -> None:
    nonce = int(str(scenario["nonce"]))
    name = str(scenario["name"])
    request = b"\x18" + encode_varint(nonce)
    request = b"\x94\xc3" + struct.pack(">H", len(request)) + request
    deadline = time.monotonic() + 30
    received = bytearray()
    pending = bytearray()
    records: list[dict[str, object]] = []
    field_names = cast("dict[str, str]", expected["from_radio_fields"])
    completed = False
    firmware_version: str | None = None
    with connect(deadline) as connection:
        connection.sendall(request)
        while time.monotonic() < deadline and not completed:
            try:
                chunk = connection.recv(4096)
            except TimeoutError:
                continue
            if not chunk:
                raise ConnectionError("Simulator closed before config_complete_id")
            pending.extend(chunk)
            if len(received) + len(pending) > 1024 * 1024:
                raise ValueError("Handshake exceeds the 1 MiB capture limit")
            while len(pending) >= 4:
                if bytes(pending[:2]) != b"\x94\xc3":
                    raise ValueError("Unexpected bytes on isolated protobuf stream")
                size = int.from_bytes(pending[2:4], "big")
                if not 0 < size <= 512:
                    raise ValueError("Invalid FromRadio payload size")
                if len(pending) < size + 4:
                    break
                frame = bytes(pending[: size + 4])
                del pending[: size + 4]
                envelope = fields(frame[4:])
                kinds = [key for key in envelope if str(key) in field_names]
                if len(kinds) != 1:
                    raise ValueError("Expected exactly one known FromRadio variant")
                variant = field_names[str(kinds[0])]
                if variant == "metadata":
                    metadata_bytes = envelope[13]
                    assert isinstance(metadata_bytes, bytes)
                    version = fields(metadata_bytes).get(1)
                    if not isinstance(version, bytes):
                        raise ValueError("Simulator omitted firmware_version")
                    firmware_version = version.decode("ascii")
                    if firmware_version != "2.8.3.65961e2":
                        raise ValueError("Simulator does not report the pinned firmware version")
                records.append(
                    {
                        "offset": len(received),
                        "length": len(frame),
                        "received_at": timestamp(),
                        "variant": variant,
                    }
                )
                received.extend(frame)
                if variant == "config_complete_id":
                    if envelope[7] != nonce:
                        raise ValueError("Simulator returned a different nonce")
                    completed = True
                    break
    if not completed:
        raise TimeoutError("Simulator handshake exceeded 30 seconds")
    output = Path("/captures")
    (output / f"{name}.bin").write_bytes(received)
    (output / f"{name}.request.bin").write_bytes(request)
    metadata = {
        "schema_version": 1,
        "evidence_kind": "isolated_upstream_firmware_capture",
        "synthetic": True,
        "sanitized": False,
        "contains_generated_private_configuration": True,
        "nonce": nonce,
        "firmware": pins["firmware"],
        "firmware_reported_version": firmware_version,
        "capture_command": "python /recipe/capture.py",
        "captured_at": timestamp(),
        "sha256": hashlib.sha256(received).hexdigest(),
        "frames": records,
        "scope": "Through the echoed config_complete_id only; no post-handshake cache replay",
    }
    (output / f"{name}.json").write_text(json.dumps(metadata, indent=2) + "\n")
    print(f"{name}: {len(records)} frames, {len(received)} bytes", flush=True)


def main() -> None:
    os.umask(0o077)
    recipe = Path(__file__).resolve().parent
    pins = json.loads((recipe / "pins.json").read_text())
    expected = json.loads((recipe / "expected-handshake.json").read_text())
    for scenario in expected["scenarios"]:
        capture_scenario(scenario, pins, expected)


if __name__ == "__main__":
    main()
