"""One source session, bounded metadata admission, and independent validation."""

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

from bunnyui.domain.ingestion import BrokerMessage, ChannelKey
from bunnyui.domain.observations import utc_now
from bunnyui.domain.runtime_sources import RuntimeChannel
from bunnyui.domain.secrets import SecretBinding, SecretError
from bunnyui.domain.sources import SourceError
from bunnyui.ports.secrets import SecretOpener
from bunnyui.runtime.observation_collector import QUEUE_CAPACITY as QUEUE_CAPACITY
from bunnyui.runtime.observation_collector import ObservationCollector
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.storage.database import Database
from bunnyui.storage.ingestion import PostgresIngestionRepository
from bunnyui.storage.source_runtime import RuntimeSource, SourceRuntimeRepository
from bunnyui_meshtastic_mqtt import decode
from bunnyui_meshtastic_mqtt.transport import (
    BrokerConnection,
    SubscriptionError,
    SubscriptionStatus,
    receive,
)


def connection(
    source: RuntimeSource, opener: SecretOpener, *, check: bool = False
) -> BrokerConnection:
    username: str | None = None
    password: str | None = None
    if source.credentials is not None:
        try:
            data = json.loads(
                opener.open(
                    source.credentials, SecretBinding("mqtt_credentials", "source", source.id)
                )
            )
            if set(data) != {"username", "password"} or any(
                not isinstance(data[name], str) for name in data
            ):
                raise ValueError
            username, password = data["username"], data["password"]
        except ValueError, TypeError, KeyError:
            raise SecretError("open_failed") from None
    from bunnyui.domain.sources import MqttSettings

    if not isinstance(source.settings, MqttSettings):
        raise SourceError("source_kind_mismatch")
    return BrokerConnection(
        source.settings,
        "bunny-ui-check-" + uuid4().hex if check else source.client_id,
        username,
        password,
    )


def channel_keys(source: RuntimeSource, opener: SecretOpener) -> tuple[ChannelKey, ...]:
    return tuple(open_channel_key(channel, opener) for channel in source.channels)


def open_channel_key(channel: RuntimeChannel, opener: SecretOpener) -> ChannelKey:
    mode = channel.mode
    if mode != "aes_ctr" and mode != "aes_ccm":
        raise SecretError("open_failed")
    raw = opener.open(channel.secret, SecretBinding("channel_key", "channel", channel.id))
    if len(raw) not in {16, 32}:
        raise SecretError("open_failed")
    return ChannelKey(channel.name, raw, channel.id, mode)


async def validate_connection(
    source: RuntimeSource, opener: SecretOpener, stop: asyncio.Event | None = None
) -> str | None:
    """Validate only the saved subscription revision, with no decode or ingestion."""
    stop = asyncio.Event() if stop is None else stop
    subscribed = False

    async def discard(_message: BrokerMessage) -> None:
        return

    async def status(value: SubscriptionStatus) -> None:
        nonlocal subscribed
        if value.state == "subscribed":
            subscribed = True
            stop.set()

    try:
        async with asyncio.timeout(15):
            await receive(connection(source, opener, check=True), discard, status, stop)
    except SubscriptionError as error:
        return error.code
    except SecretError:
        return "secret_unavailable"
    except TimeoutError:
        return "check_timeout"
    return None if subscribed else "connection_failed"


class SourceCollector(ObservationCollector):
    """MQTT-specific decoding around the common durable observation collector."""

    def __init__(
        self,
        database: Database,
        source: RuntimeSource,
        opener: SecretOpener,
        spool: ObservationSpool,
        admission_allowed: Callable[[], bool] = lambda: True,
        *,
        fingerprinter: HmacObservationFingerprinter,
    ) -> None:
        super().__init__(
            source,
            spool,
            PostgresIngestionRepository(database),
            SourceRuntimeRepository(database),
            admission_allowed,
            fingerprinter=fingerprinter,
        )
        self.connection = connection(source, opener)
        self.keys = channel_keys(source, opener)

    async def on_message(self, message: BrokerMessage) -> None:
        await self.on_decoded(decode(message, self.keys), message.received_at)

    async def on_status(self, value: SubscriptionStatus) -> None:
        now = utc_now()
        delta = max(0, value.stats.dropped - self.transport_dropped)
        if delta:
            self._loss(
                "transport_limited", self.last_status_at, now + timedelta(microseconds=1), delta
            )
        self.last_status_at = now
        self.transport_dropped = value.stats.dropped
        self.transport_state = value.state
        self.health = replace(
            self.health,
            state="limited"
            if time.monotonic() < self.limited_until and value.state == "subscribed"
            else value.state,
            received=max(self.health.received, value.stats.received),
            code=value.code,
        )

    async def run(self, stop: asyncio.Event, heartbeat: Callable[[], None]) -> None:
        await self.run_session(
            stop, heartbeat, lambda: receive(self.connection, self.on_message, self.on_status, stop)
        )
