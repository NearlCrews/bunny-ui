"""The private link between a source process and the session service.

Both ends run as the same user on this host, and the socket is in the private runtime
directory. Bodies are the radio's own serialized messages, already without their secrets.
"""

import asyncio
import base64
import json
import multiprocessing
import os
import socket
import struct
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, cast

from bunnyui_meshtastic.client_snapshot import ClientSnapshot

SOCKET_NAME = "virtual-nodes.sock"
# A complete snapshot of 10,000 nodes stays well below this.
MAX_MESSAGE_BYTES = 16 * 1024 * 1024
MAX_WAITING_BYTES = 32 * 1024 * 1024


class LinkError(ValueError):
    """The peer sent something that this version does not understand."""


@dataclass(frozen=True)
class Hello:
    """The first message of a source process."""

    source_id: str
    node: int
    generation: int
    epoch: str
    network_id: str


@dataclass(frozen=True)
class Serve:
    """The service tells a source whether any endpoint uses it at present."""

    enabled: bool


@dataclass(frozen=True)
class Snapshot:
    """One complete configuration. The radio is verified from here until the link closes."""

    own_node: int
    sections: tuple[bytes, ...] = field(repr=False)
    nodes: tuple[tuple[int, bytes], ...] = field(repr=False)
    files: tuple[bytes, ...] = field(repr=False)

    @classmethod
    def of(cls, value: ClientSnapshot) -> Snapshot:
        return cls(
            value.own_node, tuple(value.sections), tuple(value.nodes.items()), tuple(value.files)
        )

    def restore(self) -> ClientSnapshot:
        return ClientSnapshot(
            self.own_node, list(self.sections), dict(self.nodes), list(self.files)
        )


@dataclass(frozen=True)
class Received:
    """One message of the radio. `cached` names a packet that it rebuilt from old state."""

    body: bytes = field(repr=False)
    cached: int | None = None
    channel_name: str | None = None


@dataclass(frozen=True)
class Sent:
    """A message that BunnyUI just handed to the radio, as other apps should see it."""

    packet_id: int
    body: bytes = field(repr=False)
    channel_name: str | None = None


@dataclass(frozen=True)
class Request:
    """One request of an app that needs the radio, exactly as the app sent it."""

    token: int
    endpoint_id: str
    body: bytes = field(repr=False)


@dataclass(frozen=True)
class Outcome:
    """What became of a request before the radio had it, or that the radio has it now.

    `state` is refused, sent, dropped, or uncertain. A dropped request can never leave later.
    """

    token: int
    state: str
    code: str | None = None


type LinkMessage = Hello | Serve | Snapshot | Received | Sent | Request | Outcome
_KINDS: dict[str, type[Any]] = {
    kind.__name__: kind for kind in (Hello, Serve, Snapshot, Received, Sent, Request, Outcome)
}


def _tuples(value: object) -> object:
    if not isinstance(value, list):
        return value
    return tuple(_tuples(item) for item in cast(list[object], value))


def _bytes(value: dict[str, Any]) -> object:
    return base64.b64decode(value["b64"]) if value.keys() == {"b64"} else value


def encode(message: LinkMessage) -> bytes:
    values = [getattr(message, item.name) for item in fields(message)]
    body = json.dumps(
        [type(message).__name__, *values],
        default=lambda item: {"b64": base64.b64encode(item).decode()},
        separators=(",", ":"),
    ).encode()
    if len(body) > MAX_MESSAGE_BYTES:
        raise LinkError
    return struct.pack(">I", len(body)) + body


def decode(body: bytes) -> LinkMessage:
    try:
        kind, *values = json.loads(body, object_hook=_bytes)
        return _KINDS[kind](*(_tuples(item) for item in values))
    except (ValueError, KeyError, TypeError) as error:
        raise LinkError from error


async def read_message(reader: asyncio.StreamReader) -> LinkMessage | None:
    """Return the next message, or None when the peer has gone."""
    try:
        size = struct.unpack(">I", await reader.readexactly(4))[0]
        if size > MAX_MESSAGE_BYTES:
            raise LinkError
        return decode(await reader.readexactly(size))
    except asyncio.IncompleteReadError, OSError:
        return None


class LinkWriter:
    """Send without waiting. A peer that stays behind loses the link, and then reconnects."""

    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self._writer = writer
        self._waiting: deque[bytes] = deque()
        self._size = 0
        self._ready = asyncio.Event()
        self.closed = False

    def send(self, message: LinkMessage) -> None:
        if self.closed:
            return
        body = encode(message)
        if self._size + len(body) > MAX_WAITING_BYTES:
            self.close()
            return
        self._waiting.append(body)
        self._size += len(body)
        self._ready.set()

    async def run(self) -> None:
        with suppress(OSError):
            while not self.closed:
                await self._ready.wait()
                self._ready.clear()
                await self.flush()

    async def flush(self) -> None:
        while self._waiting and not self.closed:
            body = self._waiting.popleft()
            self._size -= len(body)
            self._writer.write(body)
            await self._writer.drain()

    def close(self) -> None:
        self.closed = True
        self._waiting.clear()
        self._size = 0
        self._ready.set()
        self._writer.close()


def peer_user(writer: asyncio.StreamWriter) -> int:
    """The user of the process at the other end, as the kernel knows it."""
    peer: socket.socket = writer.get_extra_info("socket")
    credentials = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _pid, uid, _gid = struct.unpack("3i", credentials)
    return uid


def same_user(writer: asyncio.StreamWriter) -> bool:
    """Accept only a process of this user, whatever the directory permissions became."""
    return peer_user(writer) == os.getuid()


def parent_alive() -> bool:
    """A child whose supervisor was killed must not keep its radio or its ports."""
    parent = multiprocessing.parent_process()
    return parent is None or parent.is_alive()


def socket_path(runtime_dir: Path) -> Path:
    return runtime_dir / SOCKET_NAME


def control_path(publisher_dir: Path) -> Path:
    """Where the publisher asks what to publish, and says what it observes."""
    return publisher_dir / "control.sock"


def apps_path(publisher_dir: Path) -> Path:
    """Where the publisher passes on the apps that connected through a name."""
    return publisher_dir / "apps.sock"
