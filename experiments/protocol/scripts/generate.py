"""Generate namespaced Python code and stubs from checksummed upstream inputs."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
VENDOR = BASE / "vendor" / "protobufs"
OUTPUT = BASE / "src" / "bunnyui_protocol_spike" / "generated"


def main() -> None:
    manifest = json.loads((VENDOR / "provenance.json").read_text())
    for entry in manifest["files"]:
        path = VENDOR / entry["path"]
        if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            raise SystemExit(f"upstream checksum mismatch: {entry['path']}")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    # Compile only the client wire schemas and their transitive imports.
    # Firmware-only schemas use nanopb extensions and are not client APIs.
    pending = ["meshtastic/mesh.proto", "meshtastic/admin.proto", "meshtastic/mqtt.proto"]
    selected: set[str] = set()
    while pending:
        relative = pending.pop()
        if relative in selected:
            continue
        selected.add(relative)
        pending.extend(
            line.split('"')[1]
            for line in (VENDOR / relative).read_text().splitlines()
            if line.startswith('import "meshtastic/')
        )
    protos = [VENDOR / relative for relative in sorted(selected)]
    subprocess.run(
        [
            sys.executable,
            "-m",
            "grpc_tools.protoc",
            f"-I{VENDOR}",
            f"--python_out={OUTPUT}",
            f"--pyi_out={OUTPUT}",
            *map(str, protos),
        ],
        check=True,
    )
    for path in sorted(OUTPUT.rglob("*_pb2.*")):
        if path.suffix not in {".py", ".pyi"}:
            continue
        text = path.read_text()
        text = text.replace(
            "from meshtastic import ",
            "from bunnyui_protocol_spike.generated.meshtastic import ",
        )
        path.write_text(text)
    for path in [OUTPUT, OUTPUT / "meshtastic"]:
        (path / "__init__.py").write_text('"""Generated upstream protobuf definitions."""\n')
    print(f"Generated {len(protos)} modules and stubs from {manifest['commit']}")


if __name__ == "__main__":
    main()
