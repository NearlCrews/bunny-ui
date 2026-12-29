"""Client proxy lifetime belongs to the radio's existing source session."""

import asyncio
from collections.abc import Callable

from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.ports.commands import CommandWriter
from bunnyui_meshtastic.session import RadioSession
from bunnyui_meshtastic_mqtt.proxy import AckCallback, FirmwareProxy, ProxyError, ProxyPolicy

# Only a broker session that ended by itself waits this long before the next one.
RETRY_SECONDS = 5.0
POLL_SECONDS = 0.1


class RadioMqttProxy:
    """Keep one broker session for as long as its verified policy stays the same.

    A local probe reads the configuration again, so nothing is forwarded until it completes.
    The broker session stays open meanwhile, because a clean session that closes loses the
    replies that the broker delivers in between. A changed policy, lost ownership, or a
    failed radio session closes it together with everything that it still held.
    """

    def __init__(
        self,
        settings: DirectSettings,
        session: RadioSession,
        owned: Callable[[], bool],
        ack: AckCallback,
    ) -> None:
        self.settings, self.session = settings, session
        self._owned, self._ack = owned, ack
        self._proxy: FirmwareProxy | None = None
        self.state = "waiting" if settings.mqtt_proxy_enabled else "disabled"
        self.code: str | None = None

    @property
    def connected(self) -> bool:
        """Whether the path works now. A pending probe suspends it without closing it."""
        proxy = self._proxy
        return proxy is not None and proxy.connected and self._forwarding(proxy.policy)

    def _held(self) -> bool:
        """Whether the physical session still exists. A pending probe does not end it."""
        return self._owned() and self.session.ready

    def _forwarding(self, policy: ProxyPolicy) -> bool:
        """Whether the latest verified configuration still allows exactly this policy.

        The proxy asks before every transfer, so a changed configuration forwards nothing
        in the time before `run` notices it.
        """
        if not self._held() or self.session.pending_probe:
            return False
        try:
            return self._policy() == policy
        except ProxyError:
            return False

    def offer(self, raw: bytes) -> None:
        if self._proxy is not None:
            self._proxy.offer(raw)

    def _policy(self) -> ProxyPolicy | None:
        config = self.session.mqtt_config
        if not self.settings.mqtt_proxy_enabled or not self._held() or config is None:
            return None
        assert self.settings.mqtt_proxy_broker
        names = self.session.mqtt_channel_names()
        return ProxyPolicy(
            self.settings.expected_node_id,
            config,
            self.settings.mqtt_proxy_broker,
            frozenset(
                names[index]
                for index, (_name, up, _down) in self.session.mqtt_channels.items()
                if up and index in names
            ),
            frozenset(
                names[index]
                for index, (_name, _up, down) in self.session.mqtt_channels.items()
                if down and index in names
            ),
            self.settings.mqtt_proxy_allow_insecure,
        )

    def _start(self, policy: ProxyPolicy, writer: CommandWriter) -> asyncio.Task[None]:
        self._proxy = FirmwareProxy(
            policy, self._held, self._ack, forwarding=lambda: self._forwarding(policy)
        )
        return asyncio.create_task(self._proxy.run(writer))

    async def run(self, writer: CommandWriter, stop: asyncio.Event) -> None:
        if not self.settings.mqtt_proxy_enabled:
            return
        clock = asyncio.get_running_loop().time
        running: asyncio.Task[None] | None = None
        retry_at = 0.0
        try:
            while not stop.is_set() and self._owned():
                if running is not None and running.done():
                    await asyncio.gather(running, return_exceptions=True)
                    if self._proxy is not None:
                        self.code = self._proxy.code
                    self.state = "waiting"
                    self._proxy, running = None, None
                    retry_at = clock() + RETRY_SECONDS
                # During a probe the configuration is incomplete, so it decides nothing yet.
                if not (self.session.ready and self.session.pending_probe):
                    policy, refusal = None, None
                    try:
                        policy = self._policy()
                    except ProxyError as error:
                        refusal = error.code
                    if self._proxy is not None and self._proxy.policy != policy:
                        self._proxy = None
                        if running is not None:
                            running.cancel()
                            await asyncio.gather(running, return_exceptions=True)
                            running = None
                        # Closing can take a moment, and a probe can begin meanwhile.
                        continue
                    if policy is None:
                        self.state = "unavailable" if refusal is not None else "waiting"
                        self.code = refusal
                    elif running is None and clock() >= retry_at:
                        running = self._start(policy, writer)
                if self._proxy is not None:
                    self.state = "connected" if self._proxy.connected else "waiting"
                    self.code = self._proxy.code
                await asyncio.sleep(POLL_SECONDS)
        finally:
            self._proxy = None
            if running is not None:
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)
