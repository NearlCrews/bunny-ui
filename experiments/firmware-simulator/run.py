"""Bounded, fixture-only Docker orchestration, with no host network listeners."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import uuid
from importlib.util import find_spec
from pathlib import Path

RECIPE = Path(__file__).resolve().parent
PROJECT = RECIPE.parents[1]
PINS = json.loads((RECIPE / "pins.json").read_text())


def docker(*arguments: str, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *arguments], check=True, text=True, capture_output=True, timeout=timeout
    )


def setting_test_mounts() -> list[str]:
    # Only the locked protobuf runtime and public application modules enter the capture namespace.
    spec = find_spec("google.protobuf")
    if spec is None or spec.origin is None:
        raise ValueError("A settings test requires the project's locked Python dependencies.")
    protobuf = Path(spec.origin).resolve().parent
    paths = [
        (protobuf, "/binding/google/protobuf"),
        (PROJECT / "backend/src/bunnyui", "/binding/bunnyui"),
        (PROJECT / "plugins/meshtastic/bunnyui_meshtastic", "/binding/bunnyui_meshtastic"),
        (
            PROJECT / "plugins/meshtastic_direct/bunnyui_meshtastic_direct",
            "/binding/bunnyui_meshtastic_direct",
        ),
    ]
    mounts = [
        "--env",
        "PYTHONPATH=/binding",
        "--env",
        "PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python",
    ]
    for source, target in paths:
        mounts.extend(["--mount", f"type=bind,src={source},dst={target},readonly"])
    return mounts


SETTING_TESTS = {
    "owner-name": "owner_name.py",
    "display-timeout": "display_timeout.py",
    "remote-name": "remote_name.py",
    "access-settings": "access_settings.py",
}


def start_radio(
    name: str, isolated: list[str], network: str, number: int, *, encrypts: bool
) -> None:
    docker(
        "run",
        "--detach",
        "--name",
        name,
        *isolated,
        "--network",
        network,
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=16m,mode=1777",
        "--tmpfs",
        "/var/lib/meshtasticd:rw,noexec,nosuid,size=32m,mode=1777",
        "--tmpfs",
        "/state:rw,noexec,nosuid,size=32m,mode=1777",
        "--workdir",
        "/state",
        "--env",
        "HOME=/state",
        "--mount",
        f"type=bind,src={RECIPE / 'simulator.yaml'},dst=/simulator.yaml,readonly",
        "--entrypoint",
        "/usr/bin/meshtasticd",
        PINS["firmware"]["image"],
        # The flag also turns off public key encryption. Without it, the configuration still selects
        # the simulated radio module, so no run can reach radio hardware.
        *([] if encrypts else ["--sim"]),
        "--config",
        "/simulator.yaml",
        "--hwid",
        f"02000000000{number}",
        "--port",
        str(4402 + number),
        "--fsdir",
        "/state/fs",
        timeout=30,
    )


def capture(setting_test: str | None = None) -> None:
    os.umask(0o077)
    root = PROJECT / ".cache/bunny-ui/firmware-simulator/captures"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    output = root / uuid.uuid4().hex
    output.mkdir(mode=0o700)
    name = "bunny-ui-m0-sim-" + uuid.uuid4().hex[:12]
    collector = name + "-capture"
    user = f"{os.getuid()}:{os.getgid()}"
    isolated = [
        "--platform",
        "linux/amd64",
        "--pull",
        "never",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges=true",
        "--pids-limit",
        "64",
        "--memory",
        "256m",
        "--cpus",
        "1",
        "--user",
        user,
        "--log-opt",
        "max-size=1m",
        "--log-opt",
        "max-file=1",
        "--label",
        "org.bunnyui.experiment=firmware-simulator",
    ]
    mounts = setting_test_mounts() if setting_test else []
    # A remote test needs a second radio. It shares the first one's isolated network.
    radios = [name, name + "-remote"] if setting_test == "remote_name.py" else [name]
    started: list[str] = []
    try:
        for number, radio in enumerate(radios, 1):
            network = "none" if number == 1 else f"container:{name}"
            start_radio(radio, isolated, network, number, encrypts=len(radios) > 1)
            started.append(radio)
        result = docker(
            "run",
            "--rm",
            "--name",
            collector,
            *isolated,
            "--network",
            f"container:{name}",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            "--mount",
            f"type=bind,src={RECIPE},dst=/recipe,readonly",
            "--mount",
            f"type=bind,src={output},dst=/captures",
            "--entrypoint",
            "python",
            *mounts,
            PINS["capture_runtime"]["image"],
            f"/recipe/{setting_test or 'capture.py'}",
            timeout=105,
        )
        print(result.stdout.strip())
        print(f"Private synthetic captures: {output}")
    finally:
        # A timed-out Docker CLI does not automatically kill its container.
        # Keep the firmware cleanup reachable even if collector cleanup or logs time out.
        try:
            subprocess.run(["docker", "rm", "--force", collector], capture_output=True, timeout=15)
        finally:
            for radio in reversed(started):
                try:
                    logs = subprocess.run(
                        ["docker", "logs", radio], text=True, capture_output=True, timeout=15
                    )
                    log = "simulator.log" if radio == name else "simulator-remote.log"
                    (output / log).write_text(logs.stdout + logs.stderr)
                finally:
                    subprocess.run(
                        ["docker", "rm", "--force", "--volumes", radio],
                        capture_output=True,
                        timeout=15,
                    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["pull", "capture", *SETTING_TESTS])
    arguments = parser.parse_args()
    try:
        if arguments.action == "pull":
            for component in ("firmware", "capture_runtime"):
                print(
                    docker(
                        "pull", "--platform", "linux/amd64", PINS[component]["image"], timeout=300
                    ).stdout
                )
        else:
            capture(SETTING_TESTS.get(arguments.action))
    except subprocess.CalledProcessError as error:
        print(error.stderr, file=sys.stderr)
        raise SystemExit(error.returncode) from error


if __name__ == "__main__":
    main()
