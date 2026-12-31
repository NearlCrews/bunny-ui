"""Verified direct-radio sessions with bounded end-to-end gateway recovery."""

import asyncio
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.ingestion import DecodeResult, IngestionDelivery, MeshObservation
from bunnyui.domain.observations import utc_now
from bunnyui.domain.owner_management import OwnerProfile, TestedRadios, qualified_radios
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import RadioHealth, SourceError
from bunnyui.runtime.command_dispatch import CommandDispatcher, uninterrupted
from bunnyui.runtime.local_owner import LocalOwnerDriver
from bunnyui.runtime.observation_collector import QUEUE_CAPACITY, ObservationCollector
from bunnyui.runtime.radio_mqtt_proxy import RadioMqttProxy
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.runtime.virtual_node_link import parent_alive, socket_path
from bunnyui.runtime.virtual_node_source import VirtualNodeSource
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.storage.commands import PostgresCommandRepository
from bunnyui.storage.database import Database
from bunnyui.storage.ingestion import PostgresIngestionRepository
from bunnyui.storage.owner_management import PostgresOwnerManagement
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.virtual_nodes import PostgresVirtualNodeRepository
from bunnyui_meshtastic.session import RadioSession, SessionError
from bunnyui_meshtastic_direct.transport import RadioTransportError, open_link

PROBE_INTERVAL_SECONDS = 60.0
# The firmware restarts up to seven seconds after some changes. Many boards keep their USB
# connection open meanwhile and then stay silent, so only another probe finds the restart.
RESTART_PROBE_SECONDS = 15.0
PROBE_COVERAGE_THRESHOLD_SECONDS = 1.0
CACHE_QUEUE_RESERVE = 16
INITIAL_CACHE_LIMIT = QUEUE_CAPACITY - CACHE_QUEUE_RESERVE
# A radio sends its whole list faster than the database takes it. Its 250 radios have up to
# four records each, and the rest is room for a larger list.
CACHE_BACKLOG_LIMIT = 2048


class DirectCollector(ObservationCollector):
    def __init__(
        self,
        database: Database,
        source: RuntimeSource,
        spool: ObservationSpool,
        admission_allowed: Callable[[], bool] = lambda: True,
        *,
        fingerprinter: HmacObservationFingerprinter,
        bluetooth_reserved: bool = False,
        runtime_dir: Path | None = None,
        tested_radios: TestedRadios | None = None,
        saved_endpoint: str | None = None,
    ) -> None:
        if not isinstance(source.settings, DirectSettings):
            raise SourceError("source_kind_mismatch")
        # Ownership never returns to a passive session, even when its supervisor recovers.
        self._passive = False
        self._supervisor_owns = admission_allowed
        self._backlog: deque[tuple[MeshObservation, datetime]] = deque()
        super().__init__(
            source,
            spool,
            PostgresIngestionRepository(database),
            SourceRuntimeRepository(database),
            self._owned,
            fingerprinter=fingerprinter,
        )
        self.settings = source.settings
        # A container can reach a port at another path. An enrollment names the saved one.
        self._saved_endpoint = saved_endpoint or self.settings.endpoint
        self.bluetooth_reserved = bluetooth_reserved and self.settings.transport == "ble"
        self._session = RadioSession(
            self.settings.expected_node_id,
            retain_mqtt=self.settings.mqtt_command_radio or self.settings.mqtt_proxy_enabled,
        )
        self._owner_stop: asyncio.Event | None = None
        settings_lock = asyncio.Lock()
        tested = tested_radios or {}
        self._qualified = qualified_radios(tested, self.settings.transport)
        self._owner = (
            LocalOwnerDriver(
                PostgresOwnerManagement(database, tested),
                source.generation,
                source.epoch,
                settings_lock,
                self._owner_binding,
                lambda: self._session.local_public_key,
                lambda: self._session.starts,
                # A finished change also needs time to apply, and then a new read of the settings.
                waiting=lambda: self._apps.editing or self._apps.reread_at is not None,
                changed=lambda: self._apps.changed(),
                remote_tested=qualified_radios(tested, "mesh"),
            )
            if self._qualified and source.epoch
            else None
        )
        commands = PostgresCommandRepository(database)
        self._apps = VirtualNodeSource(
            socket_path(runtime_dir) if runtime_dir is not None else None,
            source,
            self._session,
            commands,
            PostgresVirtualNodeRepository(database),
            self._owned,
            settings_lock=settings_lock if self._owner else None,
        )
        self._commands = CommandDispatcher(
            commands,
            source,
            self._session,
            self._owned,
            mqtt_connected=lambda: self._mqtt_proxy.connected,
            apps=self._apps,
            settings_lock=settings_lock if self._owner else None,
        )
        self._mqtt_proxy = RadioMqttProxy(
            self.settings, self._session, self._owned, self._commands.broker_ack
        )
        self.health = replace(
            self.health,
            transport=self.settings.transport,
            note="Waiting for a verified radio session.",
        )

    def _owner_binding(self) -> OwnerProfile | None:
        session = self._session
        if (
            not self._owned()
            or self._owner_stop is None
            or self._owner_stop.is_set()
            or not session.ready
            or session.pending_probe
            or session.node_id is None
            or session.board is None
            or session.firmware is None
            or session.role is None
            or f"!{session.node_id:08x}" != self.settings.expected_node_id
        ):
            return None
        profile = OwnerProfile(
            self.source.id,
            self.settings.network_id,
            self.settings.expected_node_id,
            self.settings.transport,
            self._saved_endpoint,
            self.settings.port,
            session.board,
            session.firmware,
            session.role,
        )
        return profile if profile.qualification in self._qualified else None

    @property
    def serves_apps(self) -> bool:
        return self._apps.serving and self._session.ready

    def _owned(self) -> bool:
        return not self._passive and self._supervisor_owns()

    def _may_continue(self) -> bool:
        """Decide whether to keep reading. Every write needs `_owned` instead.

        A database outage ends ownership, but the private locks of this process still keep
        any other process away from the radio. Connected apps can therefore keep receiving.
        Ownership never returns to this session: the supervisor starts a new one.
        """
        if self._owned():
            return True
        if not self.serves_apps or not parent_alive():
            return False
        if not self._passive:
            self._passive = True
            self._apps.suspend()
        return True

    def on_admitted(self, item: IngestionDelivery) -> None:
        self._session.acknowledge_cache(item.observation)

    async def _limit_slow_probe(self, started: float | None) -> None:
        if (
            started is not None
            and not self.health.probe_coverage_limited
            and time.monotonic() - started >= PROBE_COVERAGE_THRESHOLD_SECONDS
        ):
            self.health = replace(self.health, probe_coverage_limited=True)
            await self.report()

    async def _queue_observation(self, observation: MeshObservation, at: datetime) -> None:
        transport = self.settings.transport
        connection = "bluetooth" if transport == "ble" else transport
        await self.on_decoded(DecodeResult(replace(observation, connection=connection)), at)

    async def _offer_backlog(self) -> None:
        """Queue stored radio lists as room appears. Live packets keep a reserve.

        Records that wait for the database count too. Otherwise a long list pushes a live
        packet out of the fresh ones, and rules never see it.
        """
        room = QUEUE_CAPACITY - CACHE_QUEUE_RESERVE
        while self._backlog and self.queue.qsize() + len(self.fresh) < room:
            await self._queue_observation(*self._backlog.popleft())

    async def receive(self, stop: asyncio.Event) -> None:
        session = self._session
        self._owner_stop = stop
        reader: asyncio.Task[bytes] | None = None
        commands: asyncio.Task[None] | None = None
        proxy: asyncio.Task[None] | None = None
        apps: asyncio.Task[None] | None = None
        stopping = asyncio.create_task(stop.wait())
        probe_started: float | None = None
        failure: tuple[str, datetime] | None = None
        initial: list[MeshObservation] = []
        try:
            if not self.admission_allowed():
                raise SourceError("supervisor_ownership_lost", 409)
            async with open_link(
                self.settings,
                ble_recovery_allowed=(lambda: not stop.is_set() and self.admission_allowed())
                if self.bluetooth_reserved
                else None,
            ) as link:
                if not self.admission_allowed():
                    raise SourceError("supervisor_ownership_lost", 409)
                self.transport_state = "handshake"
                if self._owner is not None:
                    self._owner.new_connection()
                initial_request = session.start()
                startup_retries = 2 if self.settings.transport == "serial" else 0
                await link.write(initial_request)
                commands = asyncio.create_task(self._commands.run(link, stop))
                proxy = asyncio.create_task(self._mqtt_proxy.run(link, stop))
                apps = asyncio.create_task(self._apps.run(link))
                deadline = time.monotonic() + self.settings.handshake_timeout_seconds
                next_probe = float("inf")
                changed = False
                sequence = session.liveness_sequence
                slow = 0
                slow_until = 0.0
                live_held = 0
                self._backlog.clear()
                window_start, window_count = time.monotonic(), 0
                while not stop.is_set():
                    if not self._may_continue():
                        raise SourceError("supervisor_ownership_lost", 409)
                    await self._offer_backlog()
                    now = time.monotonic()
                    if session.pending_probe and now >= deadline:
                        raise SourceError("radio_probe_timeout")
                    # After an app changed a setting, an earlier probe could still read the old
                    # value. The probe then waits until the radio had time to store the change.
                    if self._owner is not None:
                        await self._owner.poll(link)
                    reread_at = self._apps.reread_at
                    if (
                        session.ready
                        and not session.pending_probe
                        and not (self._owner and self._owner.active)
                        and now >= (next_probe if reread_at is None else reread_at)
                        and self._owned()
                    ):
                        changed = reread_at is not None
                        self._apps.reread_at = None
                        # The radio sends again what was not stored yet.
                        self._backlog.clear()
                        await link.write(session.probe())
                        deadline = now + self.settings.handshake_timeout_seconds
                        probe_started = time.monotonic()
                        self.health = replace(
                            self.health,
                            probe_active=True,
                            probe_coverage_limited=False,
                            probe_started_at=utc_now(),
                            code="radio_probe_pending",
                            note="Radio probe pending; packet classification is conservative.",
                        )
                        await self.report()
                    await self._limit_slow_probe(probe_started)
                    if reader is None:
                        reader = asyncio.create_task(link.read())
                    done, _ = await asyncio.wait(
                        (reader, stopping), timeout=0.5, return_when=asyncio.FIRST_COMPLETED
                    )
                    if stopping in done:
                        break
                    if reader not in done:
                        continue
                    try:
                        raw = reader.result()
                    except RadioTransportError as error:
                        if error.code != "read_timeout":
                            raise
                        if (
                            startup_retries > 0
                            and session.node_id is None
                            and session.firmware is None
                            and not stop.is_set()
                            and self.admission_allowed()
                            and (remaining := deadline - time.monotonic()) > 0
                        ):
                            startup_retries -= 1
                            # A blocked retry must not outlive the original deadline.
                            # The link closes itself when its write is interrupted.
                            budget = asyncio.timeout(remaining)
                            try:
                                async with budget:
                                    await link.write(initial_request)
                            except TimeoutError:
                                if not budget.expired():
                                    raise
                                raise SourceError("radio_probe_timeout") from None
                        continue
                    finally:
                        reader = None
                    if self._owner is not None and await self._owner.receive(link, raw):
                        continue
                    received_at = utc_now()
                    await self._limit_slow_probe(probe_started)
                    demotions_before = session.probe_demotions
                    skipped_before = self._invalid(session)
                    observations = session.consume(raw, received_at)
                    self._mqtt_proxy.offer(raw)
                    completed = session.liveness_sequence != sequence
                    self._apps.receive(raw, completed=completed)
                    self._commands.observe(raw, observations, received_at)
                    skipped = self._invalid(session) - skipped_before
                    if skipped:
                        self.health = replace(self.health, invalid=self.health.invalid + skipped)
                    probe_demoted = (
                        probe_started is not None
                        and session.pending_probe
                        and session.probe_demotions > demotions_before
                    )
                    if probe_demoted:
                        self.health = replace(self.health, probe_coverage_limited=True)
                    if completed:
                        sequence = session.liveness_sequence
                        next_probe = time.monotonic() + (
                            RESTART_PROBE_SECONDS if changed else PROBE_INTERVAL_SECONDS
                        )
                        if probe_started is not None:
                            self.health = replace(
                                self.health,
                                probe_active=False,
                                probe_coverage_limited=False,
                                probe_duration_seconds=time.monotonic() - probe_started,
                            )
                            probe_started = None
                    if not session.ready:
                        for observation in observations:
                            cached = observation.ingest_class == "device_cache"
                            if (
                                len(initial) - live_held < CACHE_BACKLOG_LIMIT
                                if cached
                                else live_held < INITIAL_CACHE_LIMIT
                            ):
                                initial.append(observation)
                                live_held += not cached
                            else:
                                self.transport_dropped += 1
                                self._loss("initial_catalog_limited", received_at, received_at)
                        observations = ()
                    elif initial:
                        observations = (*initial, *observations)
                        initial.clear()
                        live_held = 0
                    for observation in observations:
                        if observation.ingest_class == "device_cache":
                            if len(self._backlog) >= CACHE_BACKLOG_LIMIT:
                                self.transport_dropped += 1
                                self._loss("snapshot_queue_limited", received_at, received_at)
                            else:
                                self._backlog.append((observation, received_at))
                            continue
                        if time.monotonic() - window_start >= 1:
                            window_start, window_count = time.monotonic(), 0
                        window_count += 1
                        if window_count > self.settings.ingress_per_second:
                            self.transport_dropped += 1
                            self._loss("transport_limited", received_at, received_at)
                            continue
                        await self._queue_observation(observation, received_at)
                    await self._offer_backlog()
                    if link.health.slow_operations > slow:
                        slow_until = time.monotonic() + 30
                        self.limited_until = max(self.limited_until, slow_until)
                        slow = link.health.slow_operations
                    self.transport_state = "connected" if session.ready else "handshake"
                    self.health = replace(
                        self.health,
                        radio_node_id=f"!{session.node_id:08x}" if session.node_id else None,
                        radio_firmware=session.firmware,
                        radio_firmware_reported_at=session.firmware_reported_at,
                        radio_board=session.board,
                        radio_role=session.role,
                        radio_hop_limit=session.command_hop_limit,
                        radio_tx_enabled=session.command_tx_enabled,
                        radio_modem_preset=session.modem_preset,
                        radio_channel_utilization=session.channel_utilization,
                        radio_channel_utilization_at=session.channel_utilization_at,
                        radio_channel_indices=tuple(sorted(session.command_channels)),
                        radio_channel_names={
                            str(index): name
                            for index, name in sorted(session.channel_names().items())
                            if index in session.command_channels
                        },
                        mqtt_uplink_channels=session.mqtt_uplink_channels(),
                        mqtt_command_channels=session.mqtt_command_readiness(
                            proxy_connected=self._mqtt_proxy.connected
                        )[0],
                        mqtt_command_reason=session.mqtt_command_readiness(
                            proxy_connected=self._mqtt_proxy.connected
                        )[1],
                        mqtt_proxy_state=self._mqtt_proxy.state,
                        mqtt_proxy_code=self._mqtt_proxy.code,
                        radio_verified_at=session.last_liveness_at,
                        slow_operations=slow,
                        last_operation_seconds=link.health.last_operation_seconds,
                        probe_active=session.ready and session.pending_probe,
                        demotion_counts=dict(session.demotion_counts),
                        snapshot_suppressed=session.snapshot_suppressed,
                        unusable_snapshots=session.unusable_snapshots,
                        radio_time_untrusted=session.radio_time_untrusted,
                        code="radio_probe_pending"
                        if session.ready and session.pending_probe
                        else "radio_time_untrusted"
                        if session.radio_time_untrusted
                        else "transport_slow"
                        if time.monotonic() < slow_until
                        else "observation_buffer_limited"
                        if time.monotonic() < self.limited_until
                        else None,
                        note="Radio probe pending; packet classification is conservative."
                        if session.ready and session.pending_probe
                        else "Reported time is untrusted; delay or clock error can exclude packets."
                        if session.radio_time_untrusted
                        else "Radio session verified. Transport health is separate from RF signal."
                        if session.ready
                        else "Waiting for the expected radio and configuration.",
                    )
                    self.health = RadioHealth.of(self.health, session.settings_key)
                    if completed or probe_demoted:
                        await self.report()
        except (RadioTransportError, SessionError, SourceError) as error:
            failure = (error.code, utc_now())
        finally:
            if self._owner is not None:
                await uninterrupted(self._owner.close())
            tasks = [task for task in (proxy, commands, apps, reader, stopping) if task is not None]
            await uninterrupted(self._end_receive(tasks, failure, stop, initial))

    @staticmethod
    def _invalid(session: RadioSession) -> int:
        return session.malformed_frames + session.unknown_frames + session.rejected_packets

    async def _end_receive(
        self,
        tasks: Sequence[asyncio.Task[Any]],
        failure: tuple[str, datetime] | None,
        stop: asyncio.Event,
        initial: list[MeshObservation],
    ) -> None:
        """Join the session's tasks, and only then report that the session has ended.

        The dispatcher records its queued replies while it ends. The command maintenance
        settles the dispatches of an inactive source, so an earlier report could end a
        command as unknown whose reply was already received.
        """
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.admission_allowed():
            await self._offer_backlog()
        for reason, times in (
            ("initial_catalog_limited", [record.received_at for record in initial]),
            ("snapshot_queue_limited", [record.received_at for record, _ in self._backlog]),
        ):
            if times:
                self.transport_dropped += len(times)
                self._loss(reason, min(times), max(times), len(times))
        self._backlog.clear()
        if failure is not None:
            code, detected_at = failure
            self.transport_state = "upstream_unavailable"
            self.health = replace(
                self.health,
                state=self.transport_state,
                code=code,
                radio_verified_at=self._session.last_liveness_at,
                failure_detected_at=detected_at,
                probe_active=False,
                probe_coverage_limited=False,
                note="Radio or gateway unavailable. Reconnection uses bounded backoff.",
            )
        if stop.is_set():
            self.transport_state = "stopped"
            self.health = replace(self.health, probe_active=False, probe_coverage_limited=False)

    async def run(self, stop: asyncio.Event, heartbeat: Callable[[], None]) -> None:
        def pulse() -> None:
            channels, reason = self._session.mqtt_command_readiness(
                proxy_connected=self._mqtt_proxy.connected
            )
            self.health = replace(
                self.health,
                mqtt_command_channels=channels,
                mqtt_command_reason=reason,
                mqtt_proxy_state=self._mqtt_proxy.state,
                mqtt_proxy_code=self._mqtt_proxy.code,
            )
            if not self._may_continue():
                self.health = replace(
                    self.health,
                    code="supervisor_ownership_lost",
                    note="Source ownership is unavailable; radio collection is stopping.",
                )
                stop.set()
            heartbeat()

        await self.run_session(stop, pulse, lambda: self.receive(stop))
