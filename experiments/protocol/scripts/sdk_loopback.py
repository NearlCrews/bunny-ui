"""Complete a real pinned SDK handshake against an isolated native fake radio."""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

from bunnyui_protocol_spike.framing import FrameDecoder, frame
from bunnyui_protocol_spike.generated.meshtastic import mesh_pb2
from bunnyui_protocol_spike.sessions import SessionCoordinator
from bunnyui_protocol_spike.snapshot import Snapshot

BASE = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--uv", default="uv")
    args = parser.parse_args()
    capture = BASE / "fixtures" / "firmware-2.8.3-normal.bin"
    decoder = FrameDecoder()
    messages = [
        mesh_pb2.FromRadio.FromString(payload) for payload in decoder.feed(capture.read_bytes())
    ]
    decoder.finish()
    saved = Snapshot.capture(messages, messages[-1].config_complete_id)
    coordinator = SessionCoordinator(saved, clock=time.monotonic)
    transcript: list[str] = []
    errors: list[str] = []
    done = threading.Event()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(20)
        port = listener.getsockname()[1]

        def serve() -> None:
            try:
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(1)
                    # SDK sends32 c3 bytes to resynchronize a sleeping UART.
                    decoder = FrameDecoder(max_errors=128)
                    while not done.is_set():
                        try:
                            chunk = connection.recv(4096)
                        except TimeoutError:
                            continue
                        if not chunk:
                            break
                        for payload in decoder.feed(chunk):
                            decision = coordinator.handle("sdk", payload)
                            transcript.append(decision.reason)
                            for response in decision.replies:
                                connection.sendall(frame(response.SerializeToString()))
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")

        server = threading.Thread(target=serve, daemon=True)
        server.start()
        try:
            result = subprocess.run(
                [
                    args.uv,
                    "run",
                    "--locked",
                    "--project",
                    str(BASE / "sdk_probe"),
                    "python",
                    str(BASE / "sdk_probe" / "client.py"),
                    "--port",
                    str(port),
                ],
                env={key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"},
                capture_output=True,
                text=True,
                timeout=40,
                check=False,
            )
        finally:
            done.set()
            server.join(timeout=3)
        print(
            json.dumps(
                {
                    "sdk_exit": result.returncode,
                    "sdk_stdout": result.stdout.strip(),
                    "sdk_stderr": result.stderr.strip(),
                    "fake_requests": transcript,
                    "server_errors": errors,
                },
                indent=2,
            )
        )
        if result.returncode or errors or not {"snapshot replay", "heartbeat"} <= set(transcript):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
