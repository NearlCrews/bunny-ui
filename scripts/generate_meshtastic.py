"""Generate the production Meshtastic schema namespace from pinned, verified inputs."""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/meshtastic"
VENDOR = PLUGIN / "vendor/protobufs"
OUTPUT = PLUGIN / "bunnyui_meshtastic/generated"
NAMESPACE = "bunnyui_meshtastic.generated.meshtastic"
COMPATIBILITY = ROOT / "plugins/meshtastic_mqtt/bunnyui_meshtastic_mqtt/generated"


def generate(destination: Path) -> None:
    manifest = json.loads((VENDOR / "provenance.json").read_text())
    if manifest["commit"] != "62b09edf40711fd7bd17804b2fa62ba327fcea60":
        raise SystemExit("unexpected Meshtastic schema revision")
    for entry in manifest["files"]:
        if hashlib.sha256((VENDOR / entry["path"]).read_bytes()).hexdigest() != entry["sha256"]:
            raise SystemExit(f"upstream checksum mismatch: {entry['path']}")
    pending = [f"meshtastic/{name}.proto" for name in ("admin", "mesh", "mqtt", "telemetry")]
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
    destination.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "grpc_tools.protoc",
            f"-I{VENDOR}",
            f"--python_out={destination}",
            f"--pyi_out={destination}",
            *(str(VENDOR / name) for name in sorted(selected)),
        ],
        check=True,
    )
    for path in destination.rglob("*_pb2.*"):
        if path.suffix in {".py", ".pyi"}:
            text = path.read_text().replace("from meshtastic import ", f"from {NAMESPACE} import ")
            text = text.replace(
                "_builder.BuildTopDescriptorsAndMessages(DESCRIPTOR, 'meshtastic.",
                f"_builder.BuildTopDescriptorsAndMessages(DESCRIPTOR, '{NAMESPACE}.",
            )
            path.write_text(text)
    (destination / "LICENSE").write_bytes((VENDOR / "LICENSE").read_bytes())
    (destination / "PROVENANCE.json").write_bytes((VENDOR / "provenance.json").read_bytes())
    for path in (destination, destination / "meshtastic"):
        (path / "__init__.py").write_text(
            '"""Generated, namespaced upstream protobuf definitions."""\n'
        )


def compatibility(destination: Path, generated: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "meshtastic").mkdir(exist_ok=True)
    for path in generated.rglob("*_pb2.*"):
        if path.suffix not in {".py", ".pyi"}:
            continue
        target = destination / path.relative_to(generated)
        target.write_text(
            '"""Compatibility import of the single shared schema definition."""\n'
            f"from {NAMESPACE}.{path.stem} import *\n"
            f"from {NAMESPACE}.{path.stem} import DESCRIPTOR as DESCRIPTOR\n"
        )
    for path in (destination, destination / "meshtastic"):
        (path / "__init__.py").write_text(
            '"""Compatibility namespace for the shared Meshtastic schema."""\n'
        )
    for name in ("LICENSE", "PROVENANCE.json"):
        (destination / name).write_bytes((generated / name).read_bytes())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if not args.check:
        generate(OUTPUT)
        compatibility(COMPATIBILITY, OUTPUT)
        print("Generated production Meshtastic schema modules and stubs.")
        return
    with tempfile.TemporaryDirectory(prefix="bunny-ui-protobuf-") as temporary:
        candidate = Path(temporary) / "shared"
        generate(candidate)
        actual = {
            path.relative_to(candidate): path.read_bytes()
            for path in candidate.rglob("*")
            if path.is_file()
        }
        expected = {
            path.relative_to(OUTPUT): path.read_bytes()
            for path in OUTPUT.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts
        }
        compat = candidate.parent / (candidate.name + "-compatibility")
        compatibility(compat, candidate)
        compat_actual = {
            path.relative_to(compat): path.read_bytes()
            for path in compat.rglob("*")
            if path.is_file()
        }
        compat_expected = {
            path.relative_to(COMPATIBILITY): path.read_bytes()
            for path in COMPATIBILITY.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts
        }
        if actual != expected or compat_actual != compat_expected:
            raise SystemExit("production Meshtastic generated schema drift")
    print("Production Meshtastic schema generation matches pinned inputs.")


if __name__ == "__main__":
    main()
