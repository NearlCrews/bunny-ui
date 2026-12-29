"""A bounded firmware MQTT conduit. It never constructs an RF command."""

import asyncio
import logging
import re
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field

import aiomqtt
from bunnyui.domain.mqtt_proxy import FirmwareMqtt, broker_authority
from bunnyui.domain.sources import SourceError
from bunnyui.ports.commands import CommandWriter
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2, mqtt_pb2
from google.protobuf.message import DecodeError

from bunnyui_meshtastic_mqtt.transport import CountingQueue

MAX_PROXY_FRAME = 512
PROXY_QUEUE = 64
RESUME_POLL_SECONDS = 0.05
_ATOM = re.compile(r"[A-Za-z0-9!][A-Za-z0-9! _.-]{0,63}")
_GATEWAY = re.compile(r"![0-9a-f]{8}")


class ProxyError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ProxyPolicy:
    physical_id: str
    firmware: FirmwareMqtt = field(repr=False)
    approved_broker: str
    uplinks: frozenset[str]
    downlinks: frozenset[str]
    allow_insecure: bool = False

    def __post_init__(self) -> None:
        config = self.firmware
        if not (config.enabled and config.proxy and config.encryption):
            raise ProxyError("proxy_firmware_prerequisites")
        if not config.tls and not self.allow_insecure:
            raise ProxyError("proxy_tls_required")
        try:
            if broker_authority(config.address, tls=config.tls) != broker_authority(
                self.approved_broker, tls=config.tls
            ):
                raise ProxyError("proxy_broker_mismatch")
        except SourceError:
            raise ProxyError("proxy_broker_invalid") from None
        if not _GATEWAY.fullmatch(self.physical_id):
            raise ProxyError("proxy_identity_invalid")
        if (
            not config.root
            or len(config.root.encode()) > 128
            or any(not _ATOM.fullmatch(part) for part in config.root.split("/"))
        ):
            raise ProxyError("proxy_root_invalid")
        if any(not _ATOM.fullmatch(channel) for channel in self.uplinks | self.downlinks) or not (
            self.uplinks or self.downlinks
        ):
            raise ProxyError("proxy_channels_invalid")
        if any(len(value.encode()) > 256 for value in (config.username, config.password)):
            raise ProxyError("proxy_credentials_invalid")

    @property
    def subscriptions(self) -> tuple[str, ...]:
        if not self.downlinks:
            return ()
        return tuple(
            self.firmware.root + "/2/e/" + channel + "/+"
            for channel in sorted(self.downlinks | {"PKI"})
        )

    def envelope(self, topic: str, payload: bytes, *, uplink: bool) -> mqtt_pb2.ServiceEnvelope:
        """Validate shape and scope only; the firmware performs channel authentication."""
        prefix = self.firmware.root + "/2/e/"
        if not topic.startswith(prefix) or not 0 < len(payload) <= MAX_PROXY_FRAME:
            raise ProxyError("proxy_frame_out_of_scope")
        parts = topic[len(prefix) :].split("/")
        allowed = self.uplinks if uplink else self.downlinks
        if allowed:
            allowed = allowed | {"PKI"}
        if len(parts) != 2 or parts[0] not in allowed or not _GATEWAY.fullmatch(parts[1]):
            raise ProxyError("proxy_topic_out_of_scope")
        try:
            envelope = mqtt_pb2.ServiceEnvelope.FromString(payload)
        except DecodeError:
            raise ProxyError("proxy_envelope_invalid") from None
        if (
            envelope.channel_id != parts[0]
            or envelope.gateway_id != parts[1]
            or (uplink and envelope.gateway_id != self.physical_id)
            or not envelope.HasField("packet")
            or envelope.packet.WhichOneof("payload_variant") != "encrypted"
            or not envelope.packet.encrypted
            or not envelope.packet.id
            or getattr(envelope.packet, "from") in {0, 0xFFFFFFFF}
        ):
            raise ProxyError("proxy_envelope_invalid")
        return envelope

    def uplink(self, raw: bytes) -> tuple[str, bytes] | None:
        if not 0 < len(raw) <= MAX_PROXY_FRAME:
            raise ProxyError("proxy_frame_size")
        try:
            frame = mesh_pb2.FromRadio.FromString(raw)
        except DecodeError:
            raise ProxyError("proxy_frame_invalid") from None
        if frame.WhichOneof("payload_variant") != "mqttClientProxyMessage":
            return None
        message = frame.mqttClientProxyMessage
        if message.WhichOneof("payload_variant") != "data" or message.retained:
            raise ProxyError("proxy_payload_unsupported")
        self.envelope(message.topic, message.data, uplink=True)
        return message.topic, message.data

    def downlink(self, topic: str, payload: bytes, *, retained: bool) -> bytes:
        if retained:
            raise ProxyError("proxy_retained_refused")
        self.envelope(topic, payload, uplink=False)
        raw = mesh_pb2.ToRadio(
            mqttClientProxyMessage=mesh_pb2.MqttClientProxyMessage(topic=topic, data=payload)
        ).SerializeToString()
        if len(raw) > MAX_PROXY_FRAME:
            raise ProxyError("proxy_frame_size")
        return raw


type AckCallback = Callable[[int, int, int], None]


class FirmwareProxy:
    """One separate broker session, owned and fenced by the physical source.

    `owned` covers the lifetime of the session, and its loss ends the session. `forwarding`
    can pause and resume. While it is false, the session stays open, nothing passes in either
    direction, and both bounded queues hold what arrives. A full queue counts what it drops.
    """

    def __init__(
        self,
        policy: ProxyPolicy,
        owned: Callable[[], bool],
        ack: AckCallback,
        *,
        forwarding: Callable[[], bool] = lambda: True,
    ) -> None:
        self.policy, self._owned, self._ack = policy, owned, ack
        self._forwarding = forwarding
        # The state of the broker session alone, even while forwarding is paused.
        self.connected = False
        self.code: str | None = None
        self.dropped = 0
        self._outbound: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue(PROXY_QUEUE)

    def offer(self, raw: bytes) -> None:
        if not self.connected or not self._owned():
            return
        try:
            message = self.policy.uplink(raw)
            if message is not None:
                self._outbound.put_nowait(message)
        except ProxyError as error:
            self._drop(error.code)
        except asyncio.QueueFull:
            self._drop("proxy_queue_full")

    def _drop(self, code: str) -> None:
        self.dropped += 1
        self.code = code

    async def _may_forward(self) -> bool:
        """Wait while forwarding is paused, and return false once ownership is lost."""
        while self._owned():
            if self._forwarding():
                return True
            await asyncio.sleep(RESUME_POLL_SECONDS)
        return False

    async def _publish(self, client: aiomqtt.Client) -> None:
        while self._owned():
            topic, payload = await self._outbound.get()
            if not await self._may_forward():
                return
            await client.publish(topic, payload, qos=1, retain=False, timeout=5)
            if self._owned():
                envelope = self.policy.envelope(topic, payload, uplink=True)
                packet = envelope.packet
                self._ack(packet.id, getattr(packet, "from"), packet.to)

    async def _receive(self, client: aiomqtt.Client, writer: CommandWriter) -> None:
        async for message in client.messages:
            if not self._owned():
                return
            try:
                raw = self.policy.downlink(
                    str(message.topic), bytes(message.payload), retained=bool(message.retain)
                )
            except ProxyError as error:
                self._drop(error.code)
                continue
            if not await self._may_forward():
                return
            await writer.write(raw)

    async def run(self, writer: CommandWriter) -> None:
        config = self.policy.firmware
        hostname, port = broker_authority(config.address, tls=config.tls)
        logger = logging.Logger("bunnyui.mqtt.proxy")
        logger.disabled, logger.propagate = True, False
        tasks: list[asyncio.Task[None]] = []
        report_drop = self._drop

        class ProxyQueue(CountingQueue):
            def __init__(self, maxsize: int = 0) -> None:
                super().__init__(maxsize, rate=100)

            def put_nowait(self, item: aiomqtt.Message) -> None:
                before = self.dropped
                super().put_nowait(item)
                if self.dropped > before:
                    report_drop("proxy_" + (self.last_drop or "queue_full"))

            def get_nowait(self) -> aiomqtt.Message:
                item = super().get_nowait()
                self.arrival(item)
                return item

        try:
            async with aiomqtt.Client(
                hostname=hostname,
                port=port,
                username=config.username or None,
                password=config.password or None,
                identifier="bunny-ui-proxy-" + self.policy.physical_id[1:],
                protocol=aiomqtt.ProtocolVersion.V311,
                clean_session=True,
                tls_context=ssl.create_default_context() if config.tls else None,
                max_queued_incoming_messages=PROXY_QUEUE,
                queue_type=ProxyQueue,
                max_queued_outgoing_messages=PROXY_QUEUE,
                max_concurrent_outgoing_calls=1,
                timeout=5,
                logger=logger,
            ) as client:
                for topic in self.policy.subscriptions:
                    if not self._owned():
                        return
                    granted = await client.subscribe(topic, qos=1)
                    if len(granted) != 1 or granted[0] not in (0, 1):
                        raise ProxyError("proxy_subscription_rejected")
                self.connected = True
                tasks = [
                    asyncio.create_task(self._publish(client)),
                    asyncio.create_task(self._receive(client, writer)),
                ]
                try:
                    done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        await task
                finally:
                    self.connected = False
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.code = "proxy_connection_unavailable"
        finally:
            self.connected = False
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
