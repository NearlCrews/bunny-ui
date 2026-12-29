"""Owned synthetic TCP radios, with no hardware or external endpoint access."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from shutil import copyfile
from uuid import uuid4

MARKER = "bunny-ui-synthetic-direct-v1"
FIXTURE_LABEL = "direct-v1"
OWNER = "org.bunnyui.owner"
ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".cache/bunny-ui/direct-fixtures"
RADIO_COUNT = 4
FIRST_PORT = 4403
FIRST_NODE = 0xAABB0010


def private_json(path: Path, value: object) -> None:
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".direct-")
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(value, stream)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary)


async def serve(directory: Path) -> None:
    """Serve only fictional local PhoneAPI replies inside the fixture container."""
    from bunnyui_meshtastic.generated.meshtastic import (
        channel_pb2,
        mesh_pb2,
        portnums_pb2,
    )
    from bunnyui_meshtastic_direct.framing import FrameDecoder, FramingError, frame

    settings = json.loads((directory / "state.json").read_text())
    if settings.get("marker") != MARKER or settings.get("fixture_only") is not True:
        raise ValueError("Synthetic fixture marker is missing")
    radio_count = settings.get("radio_count")
    if not isinstance(radio_count, int) or not 1 <= radio_count <= 4:
        raise ValueError("Synthetic fixture radio count is invalid")
    stats = {
        str(index): dict(
            connections=0,
            configuration_requests=0,
            completions=0,
            cached_records=0,
            live_packets=0,
            unsafe_requests=0,
        )
        for index in range(radio_count)
    }
    status = dict(marker=MARKER, fixture_only=True, ready=False, radios=stats)

    def save() -> None:
        private_json(directory / "status.json", status)

    async def connection(
        index: int, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        node = FIRST_NODE + index
        local = stats[str(index)]
        local["connections"] += 1
        emitted_live = False
        decoder = FrameDecoder()
        try:
            while chunk := await reader.read(516):
                for payload in decoder.feed(chunk):
                    incoming = mesh_pb2.ToRadio.FromString(payload)
                    variant = incoming.WhichOneof("payload_variant")
                    if variant == "heartbeat" and incoming.heartbeat.nonce == 0:
                        continue
                    if variant != "want_config_id" or incoming.want_config_id in {
                        0,
                        1,
                        69420,
                        69421,
                    }:
                        local["unsafe_requests"] += 1
                        save()
                        return
                    local["configuration_requests"] += 1
                    user = mesh_pb2.User(
                        id=f"!{node:08x}",
                        long_name=f"Synthetic Direct Radio {index + 1}",
                        short_name=f"SD{index + 1}",
                    )
                    replies = (
                        mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=node)),
                        mesh_pb2.FromRadio(
                            metadata=mesh_pb2.DeviceMetadata(
                                firmware_version="2.8.3.65961e2",
                            )
                        ),
                        mesh_pb2.FromRadio(
                            channel=channel_pb2.Channel(
                                index=0,
                                settings=channel_pb2.ChannelSettings(name="Synthetic"),
                            )
                        ),
                        mesh_pb2.FromRadio(node_info=mesh_pb2.NodeInfo(num=node, user=user)),
                        mesh_pb2.FromRadio(config_complete_id=incoming.want_config_id),
                    )
                    for reply in replies:
                        writer.write(frame(reply.SerializeToString()))
                    await writer.drain()
                    local["cached_records"] += 1
                    local["completions"] += 1
                    if not emitted_live:
                        # This is a synthetic received packet, never a ToRadio RF request.
                        packet = mesh_pb2.MeshPacket(
                            id=1000 + index,
                            to=0xFFFFFFFF,
                            channel=0,
                            rx_time=int(time.time()),
                            rx_rssi=-55 - index,
                            rx_snr=7.5,
                            hop_start=3,
                            hop_limit=3,
                            transport_mechanism=mesh_pb2.MeshPacket.TRANSPORT_LORA,
                        )
                        setattr(packet, "from", 0x12340010 + index)
                        packet.decoded.portnum = portnums_pb2.NODEINFO_APP
                        packet.decoded.payload = mesh_pb2.User(
                            id=f"!{0x12340010 + index:08x}",
                            long_name=f"Synthetic Direct Peer {index + 1}",
                        ).SerializeToString()
                        writer.write(frame(mesh_pb2.FromRadio(packet=packet).SerializeToString()))
                        await writer.drain()
                        emitted_live = True
                        local["live_packets"] += 1
                    save()
        except OSError, ValueError, FramingError:
            pass
        finally:
            save()
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    servers: list[asyncio.Server] = []
    tasks: set[asyncio.Task[None]] = set()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    try:
        for index in range(radio_count):

            def accept(
                reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, radio: int = index
            ) -> None:
                task = asyncio.create_task(connection(radio, reader, writer))
                tasks.add(task)
                task.add_done_callback(tasks.discard)

            servers.append(await asyncio.start_server(accept, "0.0.0.0", FIRST_PORT + index))
        status["ready"] = True
        save()
        await stop.wait()
    finally:
        for server in servers:
            server.close()
            await server.wait_closed()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@dataclass(frozen=True)
class DirectFixture:
    directory: Path
    project: str
    image: str
    uid: int
    gid: int
    radio_count: int

    @property
    def network(self) -> str:
        return self.project + "-network"

    @property
    def container(self) -> str:
        return self.project + "-radios"

    def docker(self, *arguments: str) -> str:
        from deploy.fixture import HarnessError, local_environment, require_local_engine

        require_local_engine()
        result = subprocess.run(
            ["docker", *arguments],
            cwd=ROOT,
            env=local_environment(),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if result.returncode:
            raise HarnessError("Owned synthetic radio fixture command failed")
        return result.stdout

    def validate(self) -> None:
        from deploy.fixture import HarnessError

        if (
            self.directory.parent.resolve() != CACHE.resolve()
            or not re.fullmatch(r"bunny-ui-direct-[a-f0-9]{12}", self.project)
            or self.directory.name != self.project
            or self.directory.is_symlink()
            or self.directory.stat().st_uid != os.getuid()
            or self.directory.stat().st_mode & 0o077
        ):
            raise HarnessError("Synthetic radio fixture must be a private owned directory")
        state = self.directory / "state.json"
        if state.is_symlink() or state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
            raise HarnessError("Synthetic radio fixture marker must be private")
        value = json.loads(state.read_text())
        if value != dict(
            marker=MARKER,
            fixture_only=True,
            project=self.project,
            image=self.image,
            uid=self.uid,
            gid=self.gid,
            radio_count=self.radio_count,
        ):
            raise HarnessError("Synthetic radio fixture ownership does not match")

    def owned(self, kind: str, identifier: str) -> None:
        from deploy.fixture import HarnessError

        self.validate()
        data = json.loads(self.docker(kind, "inspect", identifier))[0]
        labels = data["Config"]["Labels"] if kind == "container" else data["Labels"]
        if labels.get(OWNER) != self.project or labels.get("org.bunnyui.fixture") != FIXTURE_LABEL:
            raise HarnessError("Synthetic radio resource does not have ownership labels")

    def up(self) -> None:
        from deploy.fixture import HarnessError

        self.validate()
        labels = (
            "--label",
            f"{OWNER}={self.project}",
            "--label",
            f"org.bunnyui.fixture={FIXTURE_LABEL}",
        )
        self.docker("network", "create", "--internal", *labels, self.network)
        self.docker(
            "run",
            "--detach",
            "--name",
            self.container,
            *labels,
            "--network",
            self.network,
            "--network-alias",
            "synthetic-radios",
            "--user",
            f"{self.uid}:{self.gid}",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--memory",
            "256m",
            "--memory-swap",
            "256m",
            "--cpus",
            "0.25",
            "--pids-limit",
            "32",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=16m,mode=1777",
            "--mount",
            f"type=bind,src={self.directory},dst=/fixture",
            "--entrypoint",
            "python",
            self.image,
            "/fixture/direct_fixture.py",
            "--serve",
            "--directory",
            "/fixture",
        )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            status = self.status()
            if status.get("ready") is True:
                return
            time.sleep(0.1)
        raise HarnessError("Owned synthetic radio fixture did not become ready")

    def status(self) -> dict[str, object]:
        self.validate()
        path = self.directory / "status.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def down(self) -> None:
        self.validate()
        containers = self.docker(
            "container", "ls", "--all", "--quiet", "--filter", f"label={OWNER}={self.project}"
        ).split()
        for container in containers:
            self.owned("container", container)
            self.docker("container", "rm", "--force", container)
        networks = self.docker(
            "network", "ls", "--quiet", "--filter", f"label={OWNER}={self.project}"
        ).split()
        for network in networks:
            self.owned("network", network)
            self.docker("network", "rm", network)


@contextmanager
def owned_radios(
    image: str, *, radio_count: int = RADIO_COUNT, server_script: Path | None = None
) -> Generator[DirectFixture]:
    from deploy.fixture import HarnessError

    if (
        os.getuid() == 0
        or not re.fullmatch(r"sha256:[a-f0-9]{64}", image)
        or not 1 <= radio_count <= 4
    ):
        raise HarnessError("Synthetic radios require a non-root owner and immutable built image")
    CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
    project = "bunny-ui-direct-" + uuid4().hex[:12]
    directory = CACHE / project
    directory.mkdir(mode=0o700)
    fixture = DirectFixture(directory, project, image, os.getuid(), os.getgid(), radio_count)
    private_json(
        directory / "state.json",
        dict(
            marker=MARKER,
            fixture_only=True,
            project=project,
            image=image,
            uid=fixture.uid,
            gid=fixture.gid,
            radio_count=radio_count,
        ),
    )
    program = Path(__file__) if server_script is None else server_script.resolve()
    if program not in {Path(__file__).resolve(), (ROOT / "deploy/meshcore_fixture.py").resolve()}:
        raise HarnessError("Synthetic server must be a supported repository fixture")
    copyfile(program, directory / "direct_fixture.py")
    os.chmod(directory / "direct_fixture.py", 0o600)
    try:
        fixture.up()
        yield fixture
    finally:
        fixture.down()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true", required=True)
    parser.add_argument("--directory", type=Path, required=True)
    arguments = parser.parse_args()
    try:
        asyncio.run(serve(arguments.directory))
    except Exception:
        print("Synthetic radio fixture failed.", file=sys.stderr)
        raise SystemExit(1) from None
