"""The session service: which apps are connected, and which of them sees each message.

This process owns the network ports and no radio. It holds only what any connected app may
see, so a fault in it cannot disclose a secret of the radio or send a packet by itself.
"""

import asyncio
import errno
import ipaddress
import secrets
from collections import Counter, OrderedDict, deque
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

from bunnyui.domain.command_routing import Operation
from bunnyui.domain.observations import utc_now
from bunnyui.domain.virtual_nodes import (
    RefusedRequest,
    VirtualNode,
    VirtualNodeSettings,
    VirtualNodeStatus,
)
from bunnyui.ports.publications import PortReport
from bunnyui.ports.virtual_nodes import ReplayPacket, SessionName, SessionPlan, SessionSource
from bunnyui.runtime.publication_header import HeaderError, PublishedConnection, read_header
from bunnyui.runtime.virtual_node_link import (
    Hello,
    LinkError,
    LinkWriter,
    Outcome,
    Received,
    Request,
    Sent,
    Serve,
    Snapshot,
    read_message,
    same_user,
)
from bunnyui.runtime.virtual_node_notices import (
    LOST_RADIO,
    OLD_DATA,
    RADIO_RETURNED,
    UNCERTAIN,
    known_notice,
    refusal_error,
    refusal_notice,
    routed_notice,
)
from bunnyui.runtime.virtual_node_sessions import AppSession
from bunnyui_meshtastic.client_messages import admin_result, notice, queue_status, routing_result
from bunnyui_meshtastic.client_requests import (
    BROADCAST,
    Accepted,
    Administration,
    Handshake,
    Heartbeat,
    Leave,
    Reading,
    Refused,
    Transmission,
    UnreadableRequest,
    read_request,
    with_packet_id,
)
from bunnyui_meshtastic.client_snapshot import CONFIG_ONLY_NONCE, ClientSnapshot
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2, portnums_pb2

LOOPBACK = "127.0.0.1"
# What a container listens on, because its published ports decide who can reach it.
EVERY_ADDRESS = "0.0.0.0"
# The owner chose this number and the age on December 24, 2026.
MAX_MESSAGES = 250
MESSAGE_AGE = timedelta(hours=24)
MAX_ORIGINS = 2000
# Requests of one endpoint whose result the source process has not reported yet.
MAX_PENDING = 20
MAX_GREETED = 256
MAX_REFUSAL_KINDS = 64
# A radio that returns within this time caused no loss that a person should know about.
AWAY_SECONDS = 10.0
_MESSAGE_PORTS = frozenset({portnums_pb2.TEXT_MESSAGE_APP, portnums_pb2.ALERT_APP})
_DIAGNOSTIC_PORTS = {
    Operation.TRACEROUTE: portnums_pb2.TRACEROUTE_APP,
    Operation.REQUEST_POSITION: portnums_pb2.POSITION_APP,
    Operation.REQUEST_TELEMETRY: portnums_pb2.TELEMETRY_APP,
    Operation.REQUEST_NODE_INFO: portnums_pb2.NODEINFO_APP,
    Operation.REQUEST_NEIGHBOR_INFO: portnums_pb2.NEIGHBORINFO_APP,
}


@dataclass
class _Origin:
    """The session that sent one packet. Only it receives what happens to that packet."""

    endpoint_id: str
    session_id: str
    token: int
    target: int | None
    answer_port: int | None
    # The source process has not yet said what became of the request.
    pending: bool = True


@dataclass(frozen=True)
class _Message:
    key: ReplayPacket
    body: bytes = field(repr=False)


@dataclass
class _Radio:
    link: LinkWriter | None = None
    hello: Hello | None = None
    serving: bool = False
    # The current link delivered a complete configuration.
    ready: bool = False
    snapshot: ClientSnapshot | None = None
    snapshot_at: datetime | None = None
    away_since: float | None = None
    away_told: bool = False
    free: int = 16
    maxlen: int = 16
    messages: deque[_Message] = field(default_factory=lambda: deque[_Message](maxlen=MAX_MESSAGES))
    origins: OrderedDict[int, _Origin] = field(default_factory=OrderedDict[int, _Origin])

    def forget(self) -> None:
        """Drop everything that belongs to another radio identity or another database."""
        self.ready, self.snapshot, self.snapshot_at = False, None, None
        self.messages.clear()
        self.origins.clear()


@dataclass
class _Endpoint:
    node: VirtualNode
    servers: dict[str, asyncio.Server] = field(default_factory=dict[str, asyncio.Server])
    code: str | None = None
    sessions: dict[str, AppSession] = field(default_factory=dict[str, AppSession])
    tasks: set[asyncio.Task[None]] = field(default_factory=set[asyncio.Task[None]])
    refusals: dict[str, RefusedRequest] = field(default_factory=dict[str, RefusedRequest])
    closed: bool = False

    @property
    def target(self) -> int | None:
        value = self.node.settings.target_node_id
        return int(value[1:], 16) if value is not None else None

    def refuse(self, kind: str, at: datetime) -> None:
        previous = self.refusals.get(kind)
        if previous is not None or len(self.refusals) < MAX_REFUSAL_KINDS:
            count = previous.count + 1 if previous is not None else 1
            self.refusals[kind] = RefusedRequest(kind, count, at)

    def live(self) -> tuple[AppSession, ...]:
        return tuple(item for item in self.sessions.values() if item.live and not item.closed)

    async def close(self) -> None:
        self.closed = True
        for server in self.servers.values():
            server.close()
        self.servers.clear()
        for session in self.sessions.values():
            session.close()
        await asyncio.gather(*self.tasks, return_exceptions=True)


def _binding(settings: VirtualNodeSettings) -> VirtualNodeSettings:
    """A new name alone does not disturb the connected apps."""
    return replace(settings, name="-")


def _matches(hello: Hello, source: SessionSource) -> bool:
    return hello.network_id == source.network_id and (
        source.node_id is None or source.node_id == f"!{hello.node:08x}"
    )


class VirtualNodeServer:
    def __init__(
        self,
        path: Path,
        *,
        lan: str | None = None,
        tailnet: str | None = None,
        clock: Callable[[], datetime] = utc_now,
        away_seconds: float = AWAY_SECONDS,
        published: Path | None = None,
        container_endpoint: tuple[str, int] | None = None,
    ) -> None:
        # Only the publisher connects here, for apps that used a name on the tailnet.
        self._published_path = published
        self._published: asyncio.Server | None = None
        self._names: dict[str, SessionName] = {}
        self._last_apps: dict[str, datetime] = {}
        self._path, self._lan, self._tailnet = path, lan, tailnet
        # Where the host publishes this container: the address that apps use, and the one port.
        self._container_endpoint = container_endpoint
        self._clock, self._away_seconds = clock, away_seconds
        self._endpoints: dict[str, _Endpoint] = {}
        self._radios: dict[str, _Radio] = {}
        self._source_bindings: dict[str, SessionSource] = {}
        self._epoch: str | None = None
        self._check_replay: (
            Callable[[tuple[ReplayPacket, ...]], Awaitable[SessionPlan | None]] | None
        ) = None
        self._socket: asyncio.Server | None = None
        self._links: set[asyncio.Task[None]] = set()
        self._token = 0
        self._greeted: OrderedDict[tuple[str, str], None] = OrderedDict()

    # Lifetime

    def cached(self) -> tuple[ReplayPacket, ...]:
        return tuple(message.key for radio in self._radios.values() for message in radio.messages)

    def _purge(self, deleted: frozenset[ReplayPacket]) -> None:
        cutoff = self._clock() - MESSAGE_AGE
        for radio in self._radios.values():
            radio.messages = deque(
                (m for m in radio.messages if m.key.at >= cutoff and m.key not in deleted),
                maxlen=MAX_MESSAGES,
            )

    async def start(
        self,
        check_replay: Callable[[tuple[ReplayPacket, ...]], Awaitable[SessionPlan | None]]
        | None = None,
    ) -> None:
        self._check_replay = check_replay
        # The caller holds the singleton lock, so an existing socket has no owner.
        self._path.unlink(missing_ok=True)
        self._socket = await asyncio.start_unix_server(self._source, str(self._path))
        self._path.chmod(0o600)
        if self._published_path is not None:
            self._published_path.unlink(missing_ok=True)
            self._published = await asyncio.start_unix_server(
                self._published_app, str(self._published_path)
            )
            self._published_path.chmod(0o600)

    async def close(self) -> None:
        if self._published is not None and self._published_path is not None:
            self._published.close()
            self._published_path.unlink(missing_ok=True)
        if self._socket is not None:
            self._socket.close()
            self._path.unlink(missing_ok=True)
        for endpoint in self._endpoints.values():
            await endpoint.close()
        self._endpoints.clear()
        for task in tuple(self._links):
            task.cancel()
        await asyncio.gather(*self._links, return_exceptions=True)

    async def apply(self, plan: SessionPlan) -> None:
        """Open, change, and close endpoints. Unchanged ones keep their sessions."""
        self._purge(plan.deleted)
        self._names = self._unchanged_names(plan)
        used = {node.settings.source_id for node in plan.nodes}
        if plan.sources is not None:
            self._source_bindings = {source.id: source for source in plan.sources}
            for source_id, radio in tuple(self._radios.items()):
                expected = self._source_bindings.get(source_id)
                if (
                    radio.hello is not None
                    and source_id in used
                    and (expected is None or not _matches(radio.hello, expected))
                ):
                    self._invalidate(source_id, radio)
        if plan.epoch != self._epoch:
            # Another database can describe another mesh. Nothing of the old one stays.
            self._epoch = plan.epoch
            for endpoint in self._endpoints.values():
                await endpoint.close()
            self._endpoints.clear()
            for radio in self._radios.values():
                radio.forget()
                # A restored database counts its source generations again.
                radio.hello = None
                if radio.link is not None:
                    radio.link.close()
        wanted = {node.id: node for node in plan.nodes}
        for node_id, endpoint in tuple(self._endpoints.items()):
            node = wanted.get(node_id)
            if node is None or _binding(node.settings) != _binding(endpoint.node.settings):
                del self._endpoints[node_id]
                await endpoint.close()
                if node is not None:
                    self._endpoints[node_id] = _Endpoint(node, refusals=endpoint.refusals)
        for node_id, node in wanted.items():
            endpoint = self._endpoints.get(node_id)
            if endpoint is None:
                counts = {item.kind: item for item in node.status.refusals}
                endpoint = self._endpoints[node_id] = _Endpoint(node, refusals=counts)
            endpoint.node = node
            await self._listen(endpoint)
        self._names = {name.id: name for name in plan.names if name.virtual_node_id in wanted}
        for endpoint in self._endpoints.values():
            for session in endpoint.sessions.values():
                name = self._names.get(session.publication_id or "")
                if session.publication_id is not None and (
                    name is None or name.virtual_node_id != endpoint.node.id
                ):
                    session.close()
        for source_id, radio in tuple(self._radios.items()):
            if source_id not in used:
                radio.forget()
                if radio.link is None:
                    del self._radios[source_id]
                    continue
            self._serve(source_id, radio)

    def _unchanged_names(self, plan: SessionPlan) -> dict[str, SessionName]:
        """Return the names that lead to the same radio before, during, and after a change.

        Each other name accepts no app until the plan is applied. An app connects while this
        waits, and the old name must not lead it to a radio that nobody reviewed for it.
        """
        if plan.epoch != self._epoch:
            return {}
        same = {
            node.id
            for node in plan.nodes
            if (endpoint := self._endpoints.get(node.id)) is not None
            and _binding(node.settings) == _binding(endpoint.node.settings)
        }
        return {
            name.id: name
            for name in plan.names
            if name.virtual_node_id in same
            and (present := self._names.get(name.id)) is not None
            and present.virtual_node_id == name.virtual_node_id
        }

    async def _listen(self, endpoint: _Endpoint) -> None:
        settings = endpoint.node.settings
        wanted, endpoint.code = {LOOPBACK}, None
        for chosen, address, code in (
            (settings.lan, self._lan, "lan_address_not_configured"),
            (settings.tailnet, self._tailnet, "tailnet_address_not_configured"),
        ):
            if chosen and address is None:
                endpoint.code = code
            elif (
                chosen
                and address == EVERY_ADDRESS
                and self._container_endpoint is not None
                and self._container_endpoint[1] != settings.port
            ):
                endpoint.code = "port_not_published"
            elif chosen and address is not None:
                wanted.add(address)
        # An address for every interface already includes the others of its family, which it
        # would block. It never includes the other family.
        every = {
            address.version: str(address)
            for address in map(ipaddress.ip_address, sorted(wanted))
            if address.is_unspecified
        }
        wanted = {every.get(ipaddress.ip_address(item).version, item) for item in wanted}
        for address in sorted(wanted - endpoint.servers.keys()):
            try:
                endpoint.servers[address] = await asyncio.start_server(
                    lambda reader, writer: self._app(endpoint, reader, writer),
                    address,
                    settings.port,
                )
            except OSError as error:
                endpoint.code = {
                    errno.EADDRINUSE: "port_in_use",
                    errno.EADDRNOTAVAIL: "address_unavailable",
                }.get(error.errno or 0, "listen_failed")

    def _shown(self, host: str) -> str:
        if host == EVERY_ADDRESS and self._container_endpoint is not None:
            return self._container_endpoint[0]
        return host

    def statuses(self) -> dict[str, VirtualNodeStatus]:
        now = self._clock()
        result: dict[str, VirtualNodeStatus] = {}
        for node_id, endpoint in self._endpoints.items():
            radio = self._radios.get(endpoint.node.settings.source_id)
            port = endpoint.node.settings.port
            result[node_id] = VirtualNodeStatus(
                state="listening" if endpoint.servers else "failed",
                code=endpoint.code,
                addresses=tuple(
                    f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
                    for host in map(self._shown, sorted(endpoint.servers))
                ),
                radio_ready=radio is not None and radio.ready,
                snapshot_at=radio.snapshot_at if radio is not None else None,
                sessions=tuple(
                    item.view() for item in endpoint.sessions.values() if not item.closed
                ),
                refusals=tuple(endpoint.refusals.values()),
                observed_at=now,
            )
        return result

    def ports(self) -> dict[str, PortReport]:
        """Say for each name whether apps can use it now, and when one last did."""
        used = Counter(
            session.publication_id
            for endpoint in self._endpoints.values()
            for session in endpoint.sessions.values()
            if not session.closed
        )
        return {
            name.id: PortReport(
                accepting=name.accepting
                and self._published is not None
                and name.virtual_node_id in self._endpoints,
                sessions=used[name.id],
                last_app_at=self._last_apps.get(name.id),
            )
            for name in self._names.values()
        }

    def tick(self) -> None:
        """Tell connected apps about an outage that lasted long enough to matter."""
        now = asyncio.get_running_loop().time()
        for source_id, radio in self._radios.items():
            if (
                radio.away_since is not None
                and not radio.away_told
                and now - radio.away_since >= self._away_seconds
            ):
                radio.away_told = True
                self._tell(source_id, LOST_RADIO, warning=True)

    def _tell(self, source_id: str, text: str, *, warning: bool) -> None:
        body = notice(text, self._clock(), warning=warning)
        for endpoint in self._using(source_id):
            for session in endpoint.live():
                session.send(body)

    def _using(self, source_id: str) -> Iterator[_Endpoint]:
        return (
            item
            for item in tuple(self._endpoints.values())
            if item.node.settings.source_id == source_id
        )

    # Source processes

    async def _source(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._links.add(task)
        link = LinkWriter(writer)
        writing = asyncio.create_task(link.run())
        source_id: str | None = None
        try:
            async with asyncio.timeout(5):
                hello = await read_message(reader)
            if (
                not same_user(writer)
                or not isinstance(hello, Hello)
                or hello.epoch != self._epoch
                or not self._attach(hello, link)
            ):
                return
            source_id = hello.source_id
            while (message := await read_message(reader)) is not None and not link.closed:
                radio = self._radios[source_id]
                if radio.link is not link:
                    return
                self._from_source(source_id, radio, message)
        except LinkError, TimeoutError:
            return
        finally:
            if source_id is not None:
                self._detach(source_id, link)
            link.close()
            writing.cancel()
            await asyncio.gather(writing, return_exceptions=True)
            self._links.discard(task)

    def _attach(self, hello: Hello, link: LinkWriter) -> bool:
        expected = self._source_bindings.get(hello.source_id)
        if expected is not None and not _matches(hello, expected):
            return False
        radio = self._radios.setdefault(hello.source_id, _Radio())
        known = radio.hello
        if known is not None and hello.generation < known.generation:
            return False
        if radio.link is not None:
            old = radio.link
            self._detach(hello.source_id, old)
            old.close()
        if known is not None and (known.node, known.network_id) != (hello.node, hello.network_id):
            self._invalidate(hello.source_id, radio)
        radio.link, radio.hello, radio.serving = link, hello, False
        self._serve(hello.source_id, radio)
        return True

    def _invalidate(self, source_id: str, radio: _Radio) -> None:
        """Discard the old binding's traffic before another app can use the endpoint."""
        if radio.link is not None:
            radio.link.close()
            radio.link = None
        radio.hello = None
        radio.forget()
        for endpoint in self._using(source_id):
            for session in endpoint.sessions.values():
                session.close()

    def _serve(self, source_id: str, radio: _Radio) -> None:
        enabled = any(True for _ in self._using(source_id))
        if radio.link is not None and enabled != radio.serving:
            radio.serving = enabled
            radio.link.send(Serve(enabled))

    def _detach(self, source_id: str, link: LinkWriter) -> None:
        radio = self._radios.get(source_id)
        if radio is None or radio.link is not link:
            return
        radio.link, radio.ready = None, False
        radio.away_since = asyncio.get_running_loop().time()
        # The process ended without saying whether these left, so nobody can say.
        for packet_id, origin in tuple(radio.origins.items()):
            if origin.pending:
                self._ended(radio, packet_id, origin, "uncertain", None)

    def _from_source(self, source_id: str, radio: _Radio, message: object) -> None:
        if isinstance(message, Snapshot):
            fresh = message.restore()
            if radio.hello is None or fresh.own_node != radio.hello.node:
                return
            if radio.snapshot is not None:
                # The radio repeats these after each configuration, a moment later.
                fresh.cached = {
                    key: body
                    for key, body in radio.snapshot.cached.items()
                    if key[0] in fresh.nodes or key[0] == fresh.own_node
                }
            radio.snapshot, radio.snapshot_at, radio.ready = fresh, self._clock(), True
            radio.away_since = None
            if radio.away_told:
                radio.away_told = False
                self._tell(source_id, RADIO_RETURNED, warning=False)
        elif isinstance(message, Outcome):
            for packet_id, origin in radio.origins.items():
                if origin.token == message.token and origin.pending:
                    self._ended(radio, packet_id, origin, message.state, message.code)
                    break
        elif isinstance(message, Sent):
            self._sent(source_id, radio, message)
        elif isinstance(message, Received):
            self._received(source_id, radio, message)

    def _ended(
        self, radio: _Radio, packet_id: int, origin: _Origin, state: str, code: str | None
    ) -> None:
        origin.pending = False
        if state == "sent" or radio.snapshot is None:
            return
        if state == "uncertain":
            body = notice(UNCERTAIN, self._clock(), reply_to=packet_id)
            self._to_origin(origin, body)
            return
        endpoint = self._endpoints.get(origin.endpoint_id)
        reason = code or "refused"
        if endpoint is not None:
            endpoint.refuse(reason, self._clock())
        self._to_origin(origin, self._queue_status(radio, packet_id))
        if reason == "duplicate_packet_id":
            # The radio itself ignores a repeated packet, and tells the app nothing more.
            return
        # It never left, so the app may use the same ID again.
        del radio.origins[packet_id]
        own = radio.snapshot.own_node
        error = refusal_error(reason)
        self._to_origin(origin, routing_result(own, _packet_id(), packet_id, error))
        self._to_origin(origin, notice(refusal_notice(reason), self._clock(), reply_to=packet_id))

    def _find(self, origin: _Origin) -> AppSession | None:
        endpoint = self._endpoints.get(origin.endpoint_id)
        session = endpoint.sessions.get(origin.session_id) if endpoint else None
        return session if session is not None and not session.closed else None

    def _to_origin(self, origin: _Origin, body: bytes) -> None:
        session = self._find(origin)
        if session is not None:
            session.send(body)

    def _sent(self, source_id: str, radio: _Radio, message: Sent) -> None:
        """Show a message of one app, or of BunnyUI itself, to every other app once."""
        if radio.snapshot is None:
            return
        own = radio.snapshot.own_node
        origin = radio.origins.get(message.packet_id)
        sender = self._find(origin) if origin is not None else None
        packet = mesh_pb2.FromRadio.FromString(message.body).packet
        to = packet.to
        key = ReplayPacket(
            source_id, own, to, message.channel_name, message.packet_id, self._clock()
        )
        radio.messages.append(_Message(key, message.body))
        for endpoint in self._using(source_id):
            if self._shows(endpoint, radio, own, to):
                for session in endpoint.live():
                    if session is not sender:
                        session.send(message.body)

    def _received(self, source_id: str, radio: _Radio, message: Received) -> None:
        if radio.snapshot is None:
            return
        value = mesh_pb2.FromRadio.FromString(message.body)
        kind = value.WhichOneof("payload_variant")
        if kind == "queueStatus":
            status = value.queueStatus
            radio.free, radio.maxlen = status.free, status.maxlen
            origin = radio.origins.get(status.mesh_packet_id)
            if origin is not None:
                self._to_origin(origin, message.body)
            return
        if kind == "clientNotification":
            about = value.clientNotification.reply_id
            origin = radio.origins.get(about)
            if origin is not None:
                self._to_origin(origin, message.body)
            elif not about:
                # A notification about a packet of BunnyUI itself concerns no app.
                self._forward(source_id, radio, None, message.body)
            return
        packet = value.packet
        if message.cached is not None:
            radio.snapshot.keep_cached(packet, message.cached)
            return
        radio.snapshot.keep_received(packet)
        sender = int(getattr(packet, "from"))
        port = packet.decoded.portnum
        origin = radio.origins.get(packet.decoded.request_id)
        if port == portnums_pb2.ROUTING_APP:
            if origin is not None:
                self._to_origin(origin, message.body)
            return
        if origin is not None and port == origin.answer_port:
            if sender == origin.target and packet.to == radio.snapshot.own_node:
                self._to_origin(origin, message.body)
            return
        if port == portnums_pb2.TRACEROUTE_APP:
            return
        if port in _MESSAGE_PORTS:
            own = radio.snapshot.own_node
            if sender == own and any(
                item.key.packet_id == packet.id and item.key.sender == own
                for item in radio.messages
            ):
                # A broker returned what this radio sent, and `_sent` already showed it.
                return
            key = ReplayPacket(
                source_id, sender, packet.to, message.channel_name, packet.id, self._clock()
            )
            radio.messages.append(_Message(key, message.body))
        self._forward(source_id, radio, packet, message.body)

    def _forward(
        self,
        source_id: str,
        radio: _Radio,
        packet: mesh_pb2.MeshPacket | None,
        body: bytes,
    ) -> None:
        metadata = packet is not None and packet.decoded.portnum not in _MESSAGE_PORTS
        for endpoint in self._using(source_id):
            if packet is None or self._shows(
                endpoint, radio, int(getattr(packet, "from")), packet.to, metadata=metadata
            ):
                for session in endpoint.live():
                    session.send(body, optional=metadata)

    @staticmethod
    def _shows(
        endpoint: _Endpoint, radio: _Radio, sender: int, to: int, *, metadata: bool = False
    ) -> bool:
        """An endpoint for one remote node shows that node and the radio that reaches it.

        What the radio sends to any other node stays hidden. It can be a private message of
        an app on another endpoint.
        """
        own = radio.snapshot.own_node if radio.snapshot is not None else None
        target = endpoint.target
        if target is None:
            return True
        if metadata:
            return sender == target and to in {own, BROADCAST}
        return (sender == target and to == own) or (sender == own and to == target)

    # Apps

    async def _published_app(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._links.add(task)
        try:
            if not same_user(writer):
                return
            published = await read_header(reader)
            name = self._names.get(published.publication_id)
            endpoint = self._endpoints.get(name.virtual_node_id) if name is not None else None
            if name is not None and name.accepting and endpoint is not None:
                self._links.discard(task)
                await self._app(endpoint, reader, writer, published)
        except HeaderError:
            return
        finally:
            self._links.discard(task)
            writer.close()

    async def _app(
        self,
        endpoint: _Endpoint,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        published: PublishedConnection | None = None,
    ) -> None:
        if endpoint.closed:
            # The endpoint changed between the connection and this first step.
            writer.close()
            return
        if len(endpoint.sessions) >= endpoint.node.settings.max_sessions:
            endpoint.refuse("too_many_sessions", self._clock())
            writer.close()
            return
        task = asyncio.current_task()
        assert task is not None
        session = AppSession(
            reader,
            writer,
            self._clock(),
            lambda item, body: self._request(endpoint, item, body),
            published,
        )
        endpoint.sessions[session.id] = session
        endpoint.tasks.add(task)
        try:
            await session.run()
        except OSError:
            # The app left before its connection was ready.
            return
        finally:
            session.close()
            endpoint.sessions.pop(session.id, None)
            endpoint.tasks.discard(task)

    @staticmethod
    def _queue_status(radio: _Radio, packet_id: int = 0) -> bytes:
        return queue_status(radio.free, radio.maxlen, packet_id)

    async def _request(self, endpoint: _Endpoint, session: AppSession, payload: bytes) -> None:
        if session.closed:
            return
        radio = self._radios.get(endpoint.node.settings.source_id)
        snapshot = radio.snapshot if radio is not None else None
        now = self._clock()
        try:
            request = read_request(
                payload,
                snapshot,
                target=endpoint.target,
                administration=endpoint.node.administration(now),
            )
        except UnreadableRequest:
            session.unreadable += 1
            endpoint.refuse("unreadable_request", now)
            return
        if not isinstance(request, Refused):
            session.request_seen = True
        if isinstance(request, Leave) or radio is None or snapshot is None:
            # BunnyUI has never read this radio, so it has nothing true to show.
            session.close()
            return
        if isinstance(request, Heartbeat):
            session.send(self._queue_status(radio))
        elif isinstance(request, Handshake):
            skipped: frozenset[ReplayPacket] = frozenset()
            # Deletion may commit between plan polls. Before replay, recheck the
            # cached packets. During outages keep configuration and live traffic.
            if (
                self._check_replay
                and radio.messages
                and not session.live
                and request.nonce != CONFIG_ONLY_NONCE
            ):
                checked = tuple(message.key for message in radio.messages)
                plan = await self._check_replay(checked)
                if session.closed or endpoint.closed or radio.snapshot is None:
                    return
                if plan is None or plan.epoch != self._epoch:
                    # A message that arrived during the check is live. The others stay for
                    # the next app, which makes its own check.
                    skipped = frozenset(checked)
                else:
                    source_id = endpoint.node.settings.source_id
                    hello = radio.hello
                    if plan.sources is not None and (
                        hello is None
                        or not any(
                            source.id == source_id and _matches(hello, source)
                            for source in plan.sources
                        )
                    ):
                        session.close()
                        return
                    self._purge(plan.deleted)
                    skipped = plan.withheld
                snapshot = radio.snapshot
            self._handshake(endpoint, session, radio, snapshot, request.nonce, skipped)
        elif isinstance(request, Accepted):
            session.send(self._queue_status(radio, request.packet_id))
            if request.want_ack:
                session.send(routing_result(snapshot.own_node, _packet_id(), request.packet_id, 0))
        elif isinstance(request, Reading):
            session.send(self._queue_status(radio, request.packet_id))
            session.send(
                admin_result(snapshot.own_node, _packet_id(), request.packet_id, request.answer)
            )
        elif isinstance(request, Refused):
            if request.recorded:
                endpoint.refuse(request.kind, now)
            explain = request.recorded and request.kind not in session.told
            session.told.add(request.kind)
            text = (
                known_notice(
                    request.kind,
                    limited=endpoint.target is not None,
                    reading=not endpoint.node.settings.can_send,
                )
                if explain
                else None
            )
            self._refuse(session, radio, snapshot, request.packet_id, request.error, text)
        else:
            self._pass_on(endpoint, session, radio, snapshot, request, payload)

    def _refuse(
        self,
        session: AppSession,
        radio: _Radio,
        snapshot: ClientSnapshot,
        packet_id: int,
        error: int,
        text: str | None,
    ) -> None:
        """Answer as the firmware does: the queue took the packet, and routing refused it."""
        if packet_id:
            session.send(self._queue_status(radio, packet_id))
            session.send(routing_result(snapshot.own_node, _packet_id(), packet_id, error))
        if text is not None:
            session.send(notice(text, self._clock(), reply_to=packet_id or None))

    def _pass_on(
        self,
        endpoint: _Endpoint,
        session: AppSession,
        radio: _Radio,
        snapshot: ClientSnapshot,
        request: Transmission | Administration,
        payload: bytes,
    ) -> None:
        packet_id = request.packet_id
        if not packet_id:
            packet_id = _packet_id()
            payload = with_packet_id(payload, packet_id)
        if radio.link is None or not radio.ready:
            endpoint.refuse("radio_unavailable", self._clock())
            self._refuse(
                session,
                radio,
                snapshot,
                packet_id,
                refusal_error("radio_unavailable"),
                refusal_notice("radio_unavailable"),
            )
            return
        known = radio.origins.get(packet_id)
        if known is not None:
            endpoint.refuse("duplicate_packet_id", self._clock())
            session.send(self._queue_status(radio, packet_id))
            return
        waiting = sum(
            item.pending and item.endpoint_id == endpoint.node.id for item in radio.origins.values()
        )
        if waiting >= MAX_PENDING:
            # All endpoints of a radio share its queue. One app must not fill it.
            endpoint.refuse("client_queue_full", self._clock())
            self._refuse(
                session,
                radio,
                snapshot,
                packet_id,
                refusal_error("client_queue_full"),
                refusal_notice("client_queue_full"),
            )
            return
        self._token += 1
        transmission = request if isinstance(request, Transmission) else None
        radio.origins[packet_id] = _Origin(
            endpoint.node.id,
            session.id,
            self._token,
            transmission.target if transmission is not None else None,
            _DIAGNOSTIC_PORTS.get(transmission.operation) if transmission is not None else None,
        )
        while len(radio.origins) > MAX_ORIGINS:
            radio.origins.popitem(last=False)
        radio.link.send(Request(self._token, endpoint.node.id, payload))

    def _handshake(
        self,
        endpoint: _Endpoint,
        session: AppSession,
        radio: _Radio,
        snapshot: ClientSnapshot,
        nonce: int,
        skipped: frozenset[ReplayPacket],
    ) -> None:
        target = endpoint.target
        only = frozenset({target}) if target is not None else None
        session.replay(snapshot.replay(nonce, only=only))
        if nonce == CONFIG_ONLY_NONCE or session.live:
            return
        session.live = True
        now = self._clock()
        if session.publication_id is not None:
            self._last_apps[session.publication_id] = now
        # No await separates the replay from the live flag, so nothing is missed or repeated.
        session.replay(
            tuple(
                message.body
                for message in tuple(radio.messages)
                if message.key not in skipped
                and now - message.key.at <= MESSAGE_AGE
                and self._shows(endpoint, radio, message.key.sender, message.key.to)
            )
        )
        if not radio.ready:
            session.send(notice(OLD_DATA, now))
        greeting = (endpoint.node.id, session.host)
        if target is not None and greeting not in self._greeted:
            self._greeted[greeting] = None
            while len(self._greeted) > MAX_GREETED:
                self._greeted.popitem(last=False)
            text = routed_notice(_name(snapshot, snapshot.own_node), _name(snapshot, target))
            session.send(notice(text, now, warning=False))


def _packet_id() -> int:
    return secrets.randbelow(0xFFFFFFFF) + 1


def _name(snapshot: ClientSnapshot, number: int) -> str:
    body = snapshot.nodes.get(number)
    records = (
        (mesh_pb2.FromRadio.FromString(body),)
        if body is not None
        else snapshot.messages("node_info")
        if number == snapshot.own_node
        else ()
    )
    for item in records:
        if item.node_info.user.long_name:
            return item.node_info.user.long_name
    return f"!{number:08x}"
