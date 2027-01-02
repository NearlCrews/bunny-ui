"""Subscription isolation, bounded ingress, and deterministic lifecycle behavior."""

import asyncio
import ssl
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from types import TracebackType
from typing import Self, cast
from unittest.mock import patch

import aiomqtt
import pytest
from bunnyui.domain.ingestion import BrokerMessage
from bunnyui.domain.sources import MqttSettings, SourceError, subscriptions
from bunnyui_meshtastic_mqtt import transport
from bunnyui_meshtastic_mqtt.transport import (
    MAX_FRAME_BYTES,
    QUEUE_CAPACITY,
    BrokerConnection,
    CountingQueue,
    SubscriptionError,
    SubscriptionStatus,
    receive,
)


def _connection(*, tls: bool = True, client_id: str = "fictional-observer") -> BrokerConnection:
    return BrokerConnection(
        MqttSettings(
            "Fictional MQTT",
            "fictional-network",
            "broker.example.invalid",
            ("msh/US/2/e/#",),
            tls=tls,
            allow_insecure=not tls,
        ),
        client_id,
        "fictional-username",
        "fictional-password",
    )


def _message(
    *, payload: bytes = b"fixture", retained: bool = False, topic: str = "msh/US/2/e/Test/!00000001"
) -> aiomqtt.Message:
    return aiomqtt.Message(topic, payload, 1, retained, 1, None)


class FakeClient:
    def __init__(self, **kwargs: object) -> None:
        self.options = kwargs
        queue_type = cast(Callable[[int], CountingQueue], kwargs["queue_type"])
        self.queue = queue_type(cast(int, kwargs["max_queued_incoming_messages"]))
        self.entry = asyncio.Event()
        self.entry.set()
        self.entering = asyncio.Event()
        self.disconnected = asyncio.Event()
        self.subscribed: list[tuple[str, int]] = []
        self.grant = 1
        self.exited = False

    async def __aenter__(self) -> Self:
        self.entering.set()
        await self.entry.wait()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.exited = True

    async def subscribe(self, topic: str, qos: int = 0) -> tuple[int, ...]:
        self.subscribed.append((topic, qos))
        return (self.grant,)

    async def publish(self, *_args: object, **_kwargs: object) -> None:
        raise AssertionError("An observation connection must never publish")

    @property
    def messages(self) -> AsyncIterator[aiomqtt.Message]:
        return self._messages()

    async def _messages(self) -> AsyncIterator[aiomqtt.Message]:
        while True:
            incoming = asyncio.create_task(self.queue.get())
            disconnected = asyncio.create_task(self.disconnected.wait())
            try:
                done, _ = await asyncio.wait(
                    (incoming, disconnected), return_when=asyncio.FIRST_COMPLETED
                )
                if disconnected in done:
                    raise aiomqtt.MqttError("fictional-host-secret-should-not-escape")
                yield incoming.result()
            finally:
                incoming.cancel()
                disconnected.cancel()
                await asyncio.gather(incoming, disconnected, return_exceptions=True)


class Harness:
    def __init__(self) -> None:
        self.client: FakeClient | None = None
        self.statuses: list[SubscriptionStatus] = []
        self.messages: list[BrokerMessage] = []
        self.subscribed = asyncio.Event()
        self.stop = asyncio.Event()

    def factory(self, **kwargs: object) -> FakeClient:
        self.client = FakeClient(**kwargs)
        return self.client

    async def on_status(self, status: SubscriptionStatus) -> None:
        self.statuses.append(status)
        if status.state == "subscribed":
            self.subscribed.set()

    async def on_message(self, message: BrokerMessage) -> None:
        self.messages.append(message)


def test_a_topic_includes_everything_below_it() -> None:
    topics = ("msh/US/MI", "msh/US/MI/#", "msh/EU_868/2/e/#", "msh/+/2/e")
    assert subscriptions(topics) == ("msh/US/MI/#", "msh/EU_868/2/e/#", "msh/+/2/e/#")


def test_clean_subscription_only_client_configuration_and_verified_tls() -> None:
    async def check() -> None:
        harness = Harness()
        with patch.object(aiomqtt, "Client", side_effect=harness.factory):
            running = asyncio.create_task(
                receive(_connection(), harness.on_message, harness.on_status, harness.stop)
            )
            await asyncio.wait_for(harness.subscribed.wait(), 1)
            client = harness.client
            assert client is not None
            assert client.subscribed == [("msh/US/2/e/#", 1)]
            assert client.options["protocol"] == aiomqtt.ProtocolVersion.V311
            assert client.options["clean_session"] is True
            assert client.options["will"] is None
            assert client.options["tls_insecure"] is False
            assert client.options["max_queued_incoming_messages"] == QUEUE_CAPACITY
            context = client.options["tls_context"]
            assert isinstance(context, ssl.SSLContext)
            assert context.check_hostname
            assert context.verify_mode == ssl.CERT_REQUIRED
            harness.stop.set()
            await asyncio.wait_for(running, 1)
            assert client.exited
        assert [status.state for status in harness.statuses] == [
            "connecting",
            "connected",
            "subscribed",
            "stopped",
        ]
        assert "fictional-password" not in repr(_connection())
        assert "fictional-username" not in repr(_connection())

    asyncio.run(check())


@pytest.mark.parametrize("tls", [True, False])
def test_actual_upstream_client_setup_never_configures_a_will_or_publishes(tls: bool) -> None:
    async def check() -> None:
        harness = Harness()

        async def enter(self: aiomqtt.Client) -> aiomqtt.Client:
            return self

        async def exit_client(self: aiomqtt.Client, *_args: object) -> None:
            pass

        async def subscribe(self: aiomqtt.Client, topic: str, qos: int = 0) -> tuple[int, ...]:
            return (1,)

        async def status(value: SubscriptionStatus) -> None:
            await harness.on_status(value)
            if value.state == "subscribed":
                harness.stop.set()

        with (
            patch.object(aiomqtt.Client, "__aenter__", new=enter),
            patch.object(aiomqtt.Client, "__aexit__", new=exit_client),
            patch.object(aiomqtt.Client, "subscribe", new=subscribe),
            patch(
                "paho.mqtt.client.Client.publish", side_effect=AssertionError("No PUBLISH")
            ) as publish,
            patch(
                "paho.mqtt.client.Client.will_set", side_effect=AssertionError("No WILL")
            ) as will,
        ):
            await asyncio.wait_for(
                receive(_connection(tls=tls), harness.on_message, status, harness.stop), 1
            )
            publish.assert_not_called()
            will.assert_not_called()

    asyncio.run(check())


def test_queue_bounds_count_overflow_and_filter_before_callbacks() -> None:
    async def check() -> None:
        queue = CountingQueue(QUEUE_CAPACITY, 1000)
        for _ in range(QUEUE_CAPACITY + 1):
            queue.put_nowait(_message())
        assert queue.qsize() == QUEUE_CAPACITY
        assert queue.received == QUEUE_CAPACITY + 1
        assert queue.dropped == 1
        assert queue.last_drop == "queue_full"
        queue.put_nowait(_message(payload=b"x" * (MAX_FRAME_BYTES + 1)))
        assert queue.last_drop == "frame_limit"
        queue.put_nowait(_message(topic="x" * 513))
        assert queue.last_drop == "invalid_topic"
        assert queue.dropped == 3
        assert queue.qsize() == QUEUE_CAPACITY
        queue.discard_pending()
        assert queue.stats().queue_depth == 0
        assert queue.dropped == queue.received

    asyncio.run(check())


def test_ingress_rate_uses_monotonic_refill_and_counts_drops() -> None:
    async def check() -> None:
        with patch.object(asyncio.get_running_loop(), "time", return_value=100.0) as clock:
            queue = CountingQueue(QUEUE_CAPACITY, 2)
            for _ in range(3):
                queue.put_nowait(_message())
            assert queue.stats().received == 3
            assert queue.stats().dropped == 1
            assert queue.last_drop == "rate_limited"
            clock.return_value = 100.5
            queue.put_nowait(_message())
            assert queue.stats().queue_depth == 3
            assert queue.stats().dropped == 1

    asyncio.run(check())


def test_original_arrival_time_and_retained_flag_survive_a_slow_consumer() -> None:
    async def check() -> None:
        harness = Harness()
        first = asyncio.Event()
        release = asyncio.Event()

        async def callback(message: BrokerMessage) -> None:
            harness.messages.append(message)
            if len(harness.messages) == 1:
                first.set()
                await release.wait()
            else:
                harness.stop.set()

        with patch.object(aiomqtt, "Client", side_effect=harness.factory):
            running = asyncio.create_task(
                receive(_connection(), callback, harness.on_status, harness.stop)
            )
            await asyncio.wait_for(harness.subscribed.wait(), 1)
            assert harness.client is not None
            harness.client.queue.put_nowait(_message(retained=True))
            harness.client.queue.put_nowait(_message(retained=False))
            after_ingress = datetime.now(UTC)
            await asyncio.wait_for(first.wait(), 1)
            assert len(harness.messages) == 1
            release.set()
            await asyncio.wait_for(running, 1)
        assert [message.retained for message in harness.messages] == [True, False]
        assert all(message.received_at <= after_ingress for message in harness.messages)
        assert all(message.received_at.tzinfo is UTC for message in harness.messages)

    asyncio.run(check())


def test_stop_cancels_a_blocked_callback_and_reports_queue_drops() -> None:
    async def check() -> None:
        harness = Harness()
        started, cancelled = asyncio.Event(), asyncio.Event()
        reported_drop = asyncio.Event()

        async def status(value: SubscriptionStatus) -> None:
            await harness.on_status(value)
            if value.stats.dropped > 0:
                reported_drop.set()

        async def callback(_message: BrokerMessage) -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with (
            patch.object(aiomqtt, "Client", side_effect=harness.factory),
            patch.object(transport, "_STATUS_INTERVAL", 0.001),
        ):
            running = asyncio.create_task(receive(_connection(), callback, status, harness.stop))
            await asyncio.wait_for(harness.subscribed.wait(), 1)
            assert harness.client is not None
            harness.client.queue.put_nowait(_message())
            await asyncio.wait_for(started.wait(), 1)
            for _ in range(105):
                harness.client.queue.put_nowait(_message())
            await asyncio.wait_for(reported_drop.wait(), 1)
            harness.stop.set()
            await asyncio.wait_for(running, 1)
            assert harness.client.exited
        assert cancelled.is_set()
        assert any(
            status.stats.dropped > 0 and status.code == "rate_limited"
            for status in harness.statuses
        )
        assert harness.statuses[-1].state == "stopped"
        assert harness.statuses[-1].stats.queue_depth == 0
        assert not [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]

    asyncio.run(check())


def test_disconnect_is_sanitized_and_does_not_reconnect() -> None:
    async def check() -> None:
        harness = Harness()
        with patch.object(aiomqtt, "Client", side_effect=harness.factory) as factory:
            running = asyncio.create_task(
                receive(_connection(), harness.on_message, harness.on_status, harness.stop)
            )
            await asyncio.wait_for(harness.subscribed.wait(), 1)
            assert harness.client is not None
            harness.client.disconnected.set()
            with pytest.raises(SubscriptionError, match=r"^disconnected$"):
                await asyncio.wait_for(running, 1)
            assert harness.client.exited
            assert factory.call_count == 1
        assert harness.statuses[-1].state == "disconnected"
        assert "fictional-host-secret" not in repr(harness.statuses)

    asyncio.run(check())


@pytest.mark.parametrize("status_callback", [False, True])
def test_callback_failures_are_sanitized_and_close_the_connection(status_callback: bool) -> None:
    async def check() -> None:
        harness = Harness()

        async def callback(message: BrokerMessage) -> None:
            raise ValueError("fictional-payload-password")

        async def status(value: SubscriptionStatus) -> None:
            await harness.on_status(value)
            if status_callback and value.state == "connected":
                raise ValueError("fictional-status-secret")

        with patch.object(aiomqtt, "Client", side_effect=harness.factory):
            running = asyncio.create_task(receive(_connection(), callback, status, harness.stop))
            if not status_callback:
                await asyncio.wait_for(harness.subscribed.wait(), 1)
                assert harness.client is not None
                harness.client.queue.put_nowait(_message())
            with pytest.raises(SubscriptionError, match=r"^callback_failed$"):
                await asyncio.wait_for(running, 1)
            assert harness.client is not None and harness.client.exited

    asyncio.run(check())


def test_rejected_suback_never_reports_subscribed() -> None:
    async def check() -> None:
        harness = Harness()

        def factory(**kwargs: object) -> FakeClient:
            client = harness.factory(**kwargs)
            client.grant = 128
            return client

        with (
            patch.object(aiomqtt, "Client", side_effect=factory),
            pytest.raises(SubscriptionError, match=r"^subscription_rejected$"),
        ):
            await receive(_connection(), harness.on_message, harness.on_status, harness.stop)
        assert not harness.subscribed.is_set()
        assert harness.client is not None and harness.client.exited

    asyncio.run(check())


def test_stop_during_connection_waits_for_entry_then_closes_it() -> None:
    async def check() -> None:
        harness = Harness()

        def factory(**kwargs: object) -> FakeClient:
            client = harness.factory(**kwargs)
            client.entry.clear()
            return client

        with patch.object(aiomqtt, "Client", side_effect=factory):
            running = asyncio.create_task(
                receive(_connection(), harness.on_message, harness.on_status, harness.stop)
            )
            while harness.client is None:
                await asyncio.sleep(0)
            await harness.client.entering.wait()
            harness.stop.set()
            await asyncio.sleep(0)
            harness.client.entry.set()
            await asyncio.wait_for(running, 1)
            assert harness.client.exited
        assert harness.statuses[-1].state == "stopped"

    asyncio.run(check())


def test_explicit_plaintext_and_distinct_validation_client_identifier() -> None:
    async def check() -> None:
        harness = Harness()
        connection = _connection(tls=False, client_id="fictional-validation")
        with patch.object(aiomqtt, "Client", side_effect=harness.factory):
            running = asyncio.create_task(
                receive(connection, harness.on_message, harness.on_status, harness.stop)
            )
            await asyncio.wait_for(harness.subscribed.wait(), 1)
            assert harness.client is not None
            assert harness.client.options["tls_context"] is None
            assert harness.client.options["identifier"] == "fictional-validation"
            harness.stop.set()
            await asyncio.wait_for(running, 1)
        with pytest.raises(SourceError, match="insecure_broker_not_confirmed"):
            MqttSettings(
                "Fictional MQTT",
                "fictional-network",
                "broker.example.invalid",
                ("msh/#",),
                tls=False,
            )

    asyncio.run(check())


def test_already_stopped_never_creates_a_client() -> None:
    async def check() -> None:
        harness = Harness()
        harness.stop.set()
        with patch.object(
            aiomqtt, "Client", side_effect=AssertionError("No connection after stop")
        ):
            await receive(_connection(), harness.on_message, harness.on_status, harness.stop)
        assert [status.state for status in harness.statuses] == ["stopped"]

    asyncio.run(check())


def test_stalled_connection_entry_has_a_bounded_shutdown_failure() -> None:
    async def check() -> None:
        harness = Harness()

        def factory(**kwargs: object) -> FakeClient:
            client = harness.factory(**kwargs)
            client.entry.clear()
            return client

        with (
            patch.object(aiomqtt, "Client", side_effect=factory),
            patch.object(transport, "_SHUTDOWN_TIMEOUT", 0.01),
        ):
            running = asyncio.create_task(
                receive(_connection(), harness.on_message, harness.on_status, harness.stop)
            )
            while harness.client is None:
                await asyncio.sleep(0)
            await harness.client.entering.wait()
            harness.stop.set()
            with pytest.raises(SubscriptionError, match=r"^shutdown_timeout$"):
                await asyncio.wait_for(running, 1)
        assert harness.statuses[-1].state == "failed"
        assert harness.statuses[-1].code == "shutdown_timeout"
        assert not [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]

    asyncio.run(check())


def test_cancelling_receive_closes_connection_and_preserves_cancellation() -> None:
    async def check() -> None:
        harness = Harness()
        with patch.object(aiomqtt, "Client", side_effect=harness.factory):
            running = asyncio.create_task(
                receive(_connection(), harness.on_message, harness.on_status, harness.stop)
            )
            await asyncio.wait_for(harness.subscribed.wait(), 1)
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
        assert harness.client is not None and harness.client.exited
        assert harness.statuses[-1].state == "stopped"
        assert not [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]

    asyncio.run(check())


@pytest.mark.parametrize("password", ["x" * 4097, "\ud800"])
def test_broker_credential_bounds_are_sanitized(password: str) -> None:
    connection = _connection()
    with pytest.raises(SourceError, match="invalid_broker_credentials"):
        BrokerConnection(connection.settings, connection.client_id, "fictional", password)


def test_unexpected_upstream_setup_failure_has_only_a_finite_error_code() -> None:
    async def check() -> None:
        harness = Harness()
        with (
            patch.object(
                aiomqtt, "Client", side_effect=RuntimeError("fictional-private-upstream-details")
            ),
            pytest.raises(SubscriptionError, match=r"^connection_failed$"),
        ):
            await receive(_connection(), harness.on_message, harness.on_status, harness.stop)
        assert harness.statuses[-1].state == "failed"
        assert harness.statuses[-1].code == "connection_failed"
        assert "fictional-private-upstream-details" not in repr(harness.statuses)

    asyncio.run(check())
