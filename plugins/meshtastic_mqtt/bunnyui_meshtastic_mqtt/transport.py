"""One bounded, subscription-only connection using aiomqtt 2.5.1.

Verified December 23, 2026:
https://github.com/empicano/aiomqtt/blob/v2.5.1/docs/developer-interface.md
Reconnect policy and source ownership belong to the connector supervisor.
"""

import asyncio
import logging
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

import aiomqtt
from bunnyui.domain.ingestion import BrokerMessage
from bunnyui.domain.sources import MqttSettings, SourceError, identifier, subscriptions

MAX_FRAME_BYTES = 4096
QUEUE_CAPACITY = 256
_IO_TIMEOUT = 5.0
_SHUTDOWN_TIMEOUT = 6.0
_STATUS_INTERVAL = 1.0

type SubscriptionCode = Literal[
    "connection_failed",
    "disconnected",
    "subscription_rejected",
    "callback_failed",
    "shutdown_timeout",
    "frame_limit",
    "invalid_topic",
    "rate_limited",
    "queue_full",
]
type SubscriptionState = Literal[
    "connecting", "connected", "subscribed", "stopped", "disconnected", "failed"
]


class SubscriptionError(Exception):
    def __init__(self, code: SubscriptionCode) -> None:
        self.code: SubscriptionCode = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class BrokerConnection:
    settings: MqttSettings
    client_id: str
    username: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        identifier(self.client_id)
        try:
            if any(
                value is not None and len(value.encode()) > 4096
                for value in (self.username, self.password)
            ):
                raise SourceError("invalid_broker_credentials")
        except UnicodeError:
            raise SourceError("invalid_broker_credentials") from None
        if self.password is not None and self.username is None:
            raise SourceError("broker_username_required")


@dataclass(frozen=True, slots=True)
class TransportStats:
    received: int
    dropped: int
    queue_depth: int


@dataclass(frozen=True, slots=True)
class SubscriptionStatus:
    state: SubscriptionState
    stats: TransportStats
    code: SubscriptionCode | None = None


type MessageCallback = Callable[[BrokerMessage], Awaitable[None]]
type StatusCallback = Callable[[SubscriptionStatus], Awaitable[None]]


class CountingQueue(asyncio.Queue[aiomqtt.Message]):
    """Nonblocking admission at Paho ingress, before asynchronous consumers."""

    def __init__(self, maxsize: int, rate: int) -> None:
        super().__init__(maxsize=maxsize)
        self.received = 0
        self.dropped = 0
        self.last_drop: SubscriptionCode | None = None
        self.changed = asyncio.Event()
        self._arrivals: dict[int, datetime] = {}
        self._rate = rate
        self._tokens = float(rate)
        self._last_refill = asyncio.get_running_loop().time()

    def put_nowait(self, item: aiomqtt.Message) -> None:
        self.received += 1
        self.changed.set()
        now = asyncio.get_running_loop().time()
        self._tokens = min(self._rate, self._tokens + (now - self._last_refill) * self._rate)
        self._last_refill = now
        code: SubscriptionCode | None = None
        if not 0 < len(item.payload) <= MAX_FRAME_BYTES:
            code = "frame_limit"
        else:
            topic = str(item.topic)
            try:
                valid_topic = 0 < len(topic.encode()) <= 512 and not any(
                    c in topic for c in "\x00+#"
                )
            except UnicodeError:
                valid_topic = False
            if not valid_topic:
                code = "invalid_topic"
            elif self._tokens < 1:
                code = "rate_limited"
            elif self.full():
                code = "queue_full"
        if code is not None:
            self.dropped += 1
            self.last_drop = code
            return
        self._tokens -= 1
        self._arrivals[id(item)] = datetime.now(UTC)
        super().put_nowait(item)

    def arrival(self, item: aiomqtt.Message) -> datetime:
        return self._arrivals.pop(id(item))

    def stats(self) -> TransportStats:
        return TransportStats(self.received, self.dropped, self.qsize())

    def discard_pending(self) -> None:
        while not self.empty():
            item = self.get_nowait()
            self._arrivals.pop(id(item), None)
            self.dropped += 1


async def _notify(callback: StatusCallback, status: SubscriptionStatus) -> None:
    try:
        await callback(status)
    except Exception:
        raise SubscriptionError("callback_failed") from None


async def _consume(client: aiomqtt.Client, queue: CountingQueue, callback: MessageCallback) -> None:
    async for item in client.messages:
        message = BrokerMessage(
            str(item.topic), item.payload, queue.arrival(item), bool(item.retain)
        )
        try:
            await callback(message)
        except Exception:
            raise SubscriptionError("callback_failed") from None


async def _report(queue: CountingQueue, callback: StatusCallback) -> None:
    while True:
        await queue.changed.wait()
        queue.changed.clear()
        await _notify(callback, SubscriptionStatus("subscribed", queue.stats(), queue.last_drop))
        await asyncio.sleep(_STATUS_INTERVAL)


async def _listen(
    client: aiomqtt.Client,
    queue: CountingQueue,
    on_message: MessageCallback,
    on_status: StatusCallback,
) -> None:
    tasks = [
        asyncio.create_task(_consume(client, queue, on_message)),
        asyncio.create_task(_report(queue, on_status)),
    ]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            await task
        raise SubscriptionError("disconnected")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def receive(
    connection: BrokerConnection,
    on_message: MessageCallback,
    on_status: StatusCallback,
    stop: asyncio.Event,
) -> None:
    """Run one clean MQTT 3.1.1 session, returning on stop or raising a safe code."""
    settings = connection.settings
    queue: CountingQueue | None = None
    connected = False

    class IncomingQueue(CountingQueue):
        def __init__(self, maxsize: int = 0) -> None:
            super().__init__(maxsize=maxsize, rate=settings.ingress_per_second)
            nonlocal queue
            queue = self

    def stats() -> TransportStats:
        return queue.stats() if queue is not None else TransportStats(0, 0, 0)

    async def session() -> None:
        nonlocal connected
        await _notify(on_status, SubscriptionStatus("connecting", stats()))
        # Upstream Paho logs can include remote topics or addresses. Only finite
        # application status codes leave this transport.
        logger = logging.Logger("bunnyui.mqtt.transport")
        logger.disabled, logger.propagate = True, False
        client = aiomqtt.Client(
            hostname=settings.hostname,
            port=settings.port,
            username=connection.username,
            password=connection.password,
            identifier=connection.client_id,
            protocol=aiomqtt.ProtocolVersion.V311,
            clean_session=True,
            will=None,
            tls_context=ssl.create_default_context() if settings.tls else None,
            tls_insecure=False if settings.tls else None,
            queue_type=IncomingQueue,
            max_queued_incoming_messages=QUEUE_CAPACITY,
            timeout=_IO_TIMEOUT,
            logger=logger,
        )
        entry = asyncio.create_task(client.__aenter__())
        try:
            try:
                await asyncio.shield(entry)
            except asyncio.CancelledError:
                # The upstream entry runs socket connection in an executor.
                # Let it finish before closing, rather than orphaning a socket.
                await entry
                raise
            connected = True
            await _notify(on_status, SubscriptionStatus("connected", stats()))
            for topic in subscriptions(settings.topics):
                granted = await client.subscribe(topic, qos=1)
                if len(granted) != 1 or granted[0] not in (0, 1):
                    raise SubscriptionError("subscription_rejected")
            if queue is None:
                raise SubscriptionError("connection_failed")
            await _notify(on_status, SubscriptionStatus("subscribed", stats()))
            await _listen(client, queue, on_message, on_status)
        finally:
            if entry.done() and not entry.cancelled():
                await client.__aexit__(None, None, None)
            else:
                entry.cancel()
                await asyncio.gather(entry, return_exceptions=True)

    if stop.is_set():
        await _notify(on_status, SubscriptionStatus("stopped", stats()))
        return
    running, stopping = asyncio.create_task(session()), asyncio.create_task(stop.wait())
    failure: SubscriptionError | None = None
    cancelled = False
    try:
        done, _ = await asyncio.wait((running, stopping), return_when=asyncio.FIRST_COMPLETED)
        if running in done:
            await running
    except asyncio.CancelledError:
        cancelled = True
    except SubscriptionError as error:
        failure = error
    except Exception:
        failure = SubscriptionError("disconnected" if connected else "connection_failed")
    finally:
        running.cancel()
        stopping.cancel()
        try:
            async with asyncio.timeout(_SHUTDOWN_TIMEOUT):
                results = await asyncio.gather(running, stopping, return_exceptions=True)
            for result in results:
                if isinstance(result, Exception) and failure is None:
                    failure = (
                        result
                        if isinstance(result, SubscriptionError)
                        else SubscriptionError("disconnected" if connected else "connection_failed")
                    )
        except TimeoutError:
            failure = SubscriptionError("shutdown_timeout")
        if queue is not None:
            queue.discard_pending()
    state: SubscriptionState = (
        "stopped"
        if failure is None
        else "disconnected"
        if failure.code == "disconnected"
        else "failed"
    )
    try:
        async with asyncio.timeout(_IO_TIMEOUT):
            await _notify(
                on_status, SubscriptionStatus(state, stats(), failure.code if failure else None)
            )
    except TimeoutError:
        failure = SubscriptionError("callback_failed")
    if cancelled:
        raise asyncio.CancelledError
    if failure is not None:
        raise failure from None
