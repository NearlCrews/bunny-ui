"""MeshCore sessions on the shared bounded collection lifecycle.

MeshCore has no correlated liveness reply. Verification therefore means that the local
radio reported the expected public key and a supported firmware version, not that it
proved possession of the key.
"""

import asyncio
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Protocol

from bunnyui.domain.ingestion import DecodeResult, MeshObservation
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.observations import utc_now
from bunnyui.domain.owner_management import OwnerProfile, TestedRadios, qualified_radios
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import SourceError
from bunnyui.runtime.command_dispatch import uninterrupted
from bunnyui.runtime.local_meshcore import MeshCoreSettingDriver
from bunnyui.runtime.observation_collector import QUEUE_CAPACITY, ObservationCollector
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.storage.database import Database
from bunnyui.storage.ingestion import PostgresIngestionRepository
from bunnyui.storage.owner_management import PostgresOwnerManagement
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui_meshcore.repeater import RepeaterSession
from bunnyui_meshcore.session import CompanionSession, ContactState
from bunnyui_meshcore.transport import LinkHealth, MeshCoreLink, open_link
from bunnyui_radio_io.errors import TransportError

PROBE_INTERVAL_SECONDS = 60.0
# A repeater console reads one line per pass, so queued commands could be merged.
CONSOLE_SPACING_SECONDS = 0.25
SLOW_LINK_SECONDS = 30.0
STORED_QUEUE_RESERVE = 16
# Opening a serial port can restart the board, which then never sees the request.
SERIAL_START_RETRIES = 2
# A repeater greeting is one short local read, so it can outlast a slower restart.
SERIAL_GREETING_RETRIES = 5
# A probe ends a contact listing, so a progressing listing can defer it. The largest
# listing a session accepts takes about 160 seconds at 9,600 baud.
CONTACT_CATALOG_SECONDS = 180.0
CONTACT_STALL_SECONDS = 30.0
_FINITE_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_CONTACT_STATUS: dict[ContactState, tuple[str, str]] = {
    "partial": (
        "contact_catalog_partial",
        "Radio verified. Its contact list has missing or unreadable records.",
    ),
    "unavailable": (
        "contact_catalog_unavailable",
        "Radio verified. It rejected the contact list request; packet collection continues.",
    ),
    "interrupted": (
        "contact_catalog_interrupted",
        "Radio verified. Its contact list stopped before the end; packet collection continues.",
    ),
    "expired": (
        "contact_catalog_interrupted",
        "Radio verified. Its contact list exceeded the time limit; packet collection continues.",
    ),
}


class MeshCoreSession(Protocol):
    """What the lifecycle needs from either kind of protocol session."""

    @property
    def ready(self) -> bool: ...
    @property
    def public_key(self) -> str | None: ...
    @property
    def firmware(self) -> str | None: ...
    @property
    def firmware_reported_at(self) -> datetime | None: ...
    @property
    def board(self) -> str | None: ...
    @property
    def role(self) -> str | None: ...

    # Requests that still wait for an answer.
    @property
    def outstanding(self) -> int: ...
    @property
    def liveness_sequence(self) -> int: ...

    # Cumulative counts, which stay readable after consume raises.
    @property
    def invalid_records(self) -> int: ...
    @property
    def startup_dropped(self) -> int: ...
    @property
    def packet_log_records_seen(self) -> int: ...

    # First and last receive times behind startup_dropped.
    @property
    def startup_loss(self) -> tuple[datetime, datetime] | None: ...

    def start(self) -> tuple[bytes, ...]: ...
    def retry_start(self) -> tuple[bytes, ...]: ...
    def follow_up(self) -> tuple[bytes, ...]: ...
    def probe(self) -> tuple[bytes, ...]: ...
    async def consume(self, payload: bytes, at: datetime, /) -> tuple[MeshObservation, ...]: ...

    # Counts observations still held for verification as dropped, at most once.
    def close(self) -> None: ...


def _session_failure(error: Exception) -> SourceError:
    """Keep a finite code only. Other text can contain radio output."""
    code: object = getattr(error, "code", None)
    if isinstance(code, str) and _FINITE_CODE.fullmatch(code):
        return SourceError(code)
    return SourceError("radio_session_failed")


def _requests(build: Callable[[], tuple[bytes, ...]]) -> tuple[bytes, ...]:
    try:
        return build()
    except Exception as error:
        raise _session_failure(error) from None


class MeshCoreCollector(ObservationCollector):
    def __init__(
        self,
        database: Database,
        source: RuntimeSource,
        spool: ObservationSpool,
        admission_allowed: Callable[[], bool] = lambda: True,
        *,
        fingerprinter: HmacObservationFingerprinter,
        bluetooth_reserved: bool = False,
        tested_radios: TestedRadios | None = None,
        saved_endpoint: str | None = None,
    ) -> None:
        if not isinstance(source.settings, MeshCoreSettings):
            raise SourceError("source_kind_mismatch")
        super().__init__(
            source,
            spool,
            PostgresIngestionRepository(database),
            SourceRuntimeRepository(database),
            admission_allowed,
            fingerprinter=fingerprinter,
        )
        self.settings = source.settings
        self.bluetooth_reserved = bluetooth_reserved and self.settings.transport == "ble"
        connection = "bluetooth" if self.settings.transport == "ble" else self.settings.transport
        self._companion: CompanionSession | None = None
        self._session: MeshCoreSession
        if self.settings.source_type == "companion":
            self._companion = CompanionSession(self.settings.expected_public_key, connection)
            self._session = self._companion
        else:
            self._session = RepeaterSession(
                self.settings.expected_public_key, self.settings.source_type, connection
            )
        self._outbound: deque[bytes] = deque()
        self._next_write = 0.0
        self._window_start: datetime | None = None
        self._window_count = 0
        self._slow_until = 0.0
        self._opened_at: datetime | None = None
        self._link_slow = self._link_dropped = 0
        self._invalid_records = self._startup_dropped = self._startup_recorded = 0
        self._contact_deadline = self._contact_progress_at = 0.0
        self._contact_progress: tuple[ContactState, int] | None = None
        self._traffic_observed = False
        # A container can reach a port at another path. An enrollment names the saved one.
        self._saved_endpoint = saved_endpoint or self.settings.endpoint
        self._stop: asyncio.Event | None = None
        self._name_changed = False
        tested = tested_radios or {}
        self._qualified = qualified_radios(tested, self.settings.transport)
        self._owner = (
            MeshCoreSettingDriver(
                PostgresOwnerManagement(database, tested),
                source.generation,
                source.epoch,
                asyncio.Lock(),
                self._owner_binding,
                # The protocol has no request numbers, so an exchange needs a quiet radio.
                waiting=lambda: bool(self._outbound or self._session.outstanding),
                changed=self._reread,
            )
            if self._qualified and source.epoch
            else None
        )
        self.health = replace(
            self.health,
            transport=self.settings.transport,
            note="Waiting for a verified MeshCore session.",
        )

    def _reread(self) -> None:
        """Let the next probe start soon, so that every view gets the new name."""
        self._name_changed = True

    def _owner_binding(self) -> OwnerProfile | None:
        session = self._session
        if (
            not self.admission_allowed()
            or self._stop is None
            or self._stop.is_set()
            or not session.ready
            or self.health.probe_active
            or session.public_key is None
            or session.board is None
            or session.firmware is None
            or session.role is None
        ):
            return None
        profile = OwnerProfile(
            self.source.id,
            self.settings.network_id,
            session.public_key,
            self.settings.transport,
            self._saved_endpoint,
            self.settings.port,
            session.board,
            session.firmware,
            session.role,
        )
        return profile if profile.qualification in self._qualified else None

    async def _send(self, link: MeshCoreLink) -> None:
        """Write queued requests in order, spaced for a line-based console."""
        while self._outbound and time.monotonic() >= self._next_write:
            await link.write(self._outbound.popleft())
            if self._companion is None:
                self._next_write = time.monotonic() + CONSOLE_SPACING_SECONDS

    def _wait_seconds(self) -> float:
        if not self._outbound:
            return 0.5
        return min(0.5, max(0.0, self._next_write - time.monotonic()))

    def _check_link(self, health: LinkHealth, *, unread: int = 0) -> None:
        """Turn transport pressure into limited coverage and counted losses.

        A frame that a finished read holds has left the link, so the caller counts it.
        """
        if health.slow_operations > self._link_slow:
            self._link_slow = health.slow_operations
            self._slow_until = time.monotonic() + SLOW_LINK_SECONDS
            self.limited_until = max(self.limited_until, self._slow_until)
        if (lost := health.dropped_frames - self._link_dropped + unread) > 0:
            self._link_dropped = health.dropped_frames
            self.transport_dropped += lost
            now = utc_now()
            since = self.health.last_received_at or self._opened_at or now
            self._loss("transport_limited", since, now, lost)
        self.health = replace(
            self.health,
            slow_operations=self._link_slow,
            last_operation_seconds=health.last_operation_seconds,
        )

    def _status(self, *, probing: bool) -> tuple[str | None, str]:
        """Explain what a verified session does and does not establish."""
        now = time.monotonic()
        if not self._session.ready:
            return None, "Waiting for the expected MeshCore radio and firmware."
        if now < self._slow_until:
            return "transport_slow", "MeshCore radio operations are slow; collection is limited."
        if now < self.limited_until:
            return "observation_buffer_limited", "Collection has recorded dropped observations."
        if not self.settings.observes_traffic:
            return (
                "status_only",
                "Repeater status verified. This source does not collect packet traffic.",
            )
        if not self._traffic_observed:
            if self._session.packet_log_records_seen > 0:
                return (
                    "packet_log_invalid",
                    "Radio verified. Packet log records arrived, but none could be decoded.",
                )
            if self.settings.source_type == "repeater_log":
                return (
                    "packet_log_unobserved",
                    "Repeater verified. No packet log line yet; "
                    "a packet-logging build is required.",
                )
        if self._companion is not None and self._companion.contact_state in _CONTACT_STATUS:
            return _CONTACT_STATUS[self._companion.contact_state]
        if probing:
            return "radio_probe_pending", "Radio probe pending; packet collection continues."
        return None, "The local radio reported the expected key. RF coverage is unknown."

    def _within_ingress_limit(self, received_at: datetime) -> bool:
        """Count receptions by when they arrived, not by when a startup batch was released.

        A host clock that steps backward starts a new window instead of extending one.
        """
        start = self._window_start
        if start is None or not timedelta(0) <= received_at - start < timedelta(seconds=1):
            self._window_start, self._window_count = received_at, 0
        self._window_count += 1
        return self._window_count <= self.settings.ingress_per_second

    async def _deliver(self, observations: tuple[MeshObservation, ...]) -> None:
        """Queue live receptions within the ingress limit, and stored state within a reserve."""
        for observation in observations:
            # Packets held during startup keep their own receive times.
            received_at = observation.received_at
            if observation.ingest_class != "live":
                if self.queue.qsize() >= QUEUE_CAPACITY - STORED_QUEUE_RESERVE:
                    self.transport_dropped += 1
                    self._loss("snapshot_queue_limited", received_at, received_at)
                    continue
            else:
                self._traffic_observed = True
                if not self._within_ingress_limit(received_at):
                    self.transport_dropped += 1
                    self._loss("transport_limited", received_at, received_at)
                    continue
            await self.on_decoded(DecodeResult(observation), received_at)

    def _account_session(self) -> None:
        """Move the session's new counts into health, including those of a failing frame."""
        session = self._session
        if (invalid := session.invalid_records - self._invalid_records) > 0:
            self._invalid_records += invalid
            self.health = replace(self.health, invalid=self.health.invalid + invalid)
        if (lost := session.startup_dropped - self._startup_dropped) > 0:
            self._startup_dropped += lost
            self.transport_dropped += lost
        if session.ready:
            self._record_startup_loss()

    def _record_startup_loss(self) -> None:
        """Record one gap for the whole startup, dated by the packets that were lost.

        The gap describes this configured source only. It names no verified radio.
        """
        count, loss = self._startup_dropped - self._startup_recorded, self._session.startup_loss
        if count > 0 and loss is not None:
            self._startup_recorded += count
            self._loss("initial_catalog_limited", *loss, count)

    def _request_contacts(self, companion: CompanionSession) -> None:
        """List contacts once per connection. They are stored state, not traffic."""
        self._outbound.append(companion.contacts_request())
        self._contact_progress_at = time.monotonic()
        self._contact_deadline = self._contact_progress_at + CONTACT_CATALOG_SECONDS

    def _contacts_progressing(self, now: float) -> bool:
        """Report whether an advancing contact listing should still defer the next probe."""
        companion = self._companion
        if companion is None or not companion.listing_contacts:
            return False
        if now >= self._contact_deadline:
            companion.expire_contacts()
            return False
        progress = (companion.contact_state, companion.contact_records)
        if progress != self._contact_progress:
            self._contact_progress, self._contact_progress_at = progress, now
        return now - self._contact_progress_at < CONTACT_STALL_SECONDS

    async def _consume(self, raw: bytes, received_at: datetime) -> tuple[MeshObservation, ...]:
        was_ready = self._session.ready
        try:
            observations = await self._session.consume(raw, received_at)
        except Exception as error:
            raise _session_failure(error) from None
        finally:
            self._account_session()
        if not self._session.ready and (was_ready or observations):
            # Nothing may be attributed to a radio whose identity is not established.
            raise SourceError("radio_verification_lost")
        return observations

    async def receive(self, stop: asyncio.Event) -> None:
        session = self._session
        opened: MeshCoreLink | None = None
        reader: asyncio.Task[bytes] | None = None
        stopping = asyncio.create_task(stop.wait())
        verified_at: datetime | None = None
        try:
            if not self.admission_allowed():
                raise SourceError("supervisor_ownership_lost", 409)
            # A radio can notify while its link is still opening.
            self._opened_at = utc_now()
            self._stop = stop
            if self._owner is not None:
                self._owner.new_connection()
            async with open_link(
                self.settings,
                ble_recovery_allowed=(lambda: not stop.is_set() and self.admission_allowed())
                if self.bluetooth_reserved
                else None,
                # A failed open yields no link, so nothing below counts its losses again.
                ble_open_failed=self._check_link,
            ) as link:
                opened = link
                self.transport_state = "handshake"
                self._outbound.extend(_requests(session.start))
                started = requested = time.monotonic()
                retries = 0
                if self.settings.transport == "serial":
                    companion = self._companion is not None
                    retries = SERIAL_START_RETRIES if companion else SERIAL_GREETING_RETRIES
                # Every retry must fit within the original handshake deadline.
                retry_seconds = min(
                    self.settings.operation_timeout_seconds,
                    self.settings.handshake_timeout_seconds / (retries + 1),
                )
                # Only a pending request has a deadline.
                deadline = started + self.settings.handshake_timeout_seconds
                next_probe = float("inf")
                sequence = session.liveness_sequence
                while not stop.is_set():
                    if not self.admission_allowed():
                        raise SourceError("supervisor_ownership_lost", 409)
                    now = time.monotonic()
                    if now >= deadline:
                        raise SourceError("radio_probe_timeout")
                    # A restart can lose any part of the startup, so a partial answer
                    # must not end the retries. Only a verified radio does.
                    if retries > 0 and not session.ready and now - requested >= retry_seconds:
                        retries -= 1
                        requested = now
                        self._outbound.clear()
                        self._outbound.extend(_requests(session.retry_start))
                    managing = False
                    if self._owner is not None:
                        await self._owner.poll(link)
                        managing = self._owner.active
                        if self._name_changed and not managing:
                            self._name_changed, next_probe = False, now
                    if not managing and not self._contacts_progressing(now) and now >= next_probe:
                        self._outbound.extend(_requests(session.probe))
                        next_probe = float("inf")
                        started = now
                        deadline = now + self.settings.handshake_timeout_seconds
                        self.health = replace(
                            self.health, probe_active=True, probe_started_at=utc_now()
                        )
                    await self._send(link)
                    if reader is None:
                        reader = asyncio.create_task(link.read())
                    done, _ = await asyncio.wait(
                        (reader, stopping),
                        timeout=self._wait_seconds(),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if stopping in done:
                        break
                    self._check_link(link.health)
                    if reader in done:
                        try:
                            raw = reader.result()
                        except TransportError as error:
                            # A quiet radio is not a failed one. The deadline decides.
                            if error.code != "read_timeout":
                                raise
                            continue
                        finally:
                            reader = None
                        received_at = utc_now()
                        observations = await self._consume(raw, received_at)
                        if self._owner is not None:
                            await self._owner.answer(link, raw)
                        if follow_up := session.follow_up():
                            self._outbound.extend(follow_up)
                            requested = time.monotonic()
                        if session.ready and (
                            verified_at is None or session.liveness_sequence != sequence
                        ):
                            if verified_at is None and self._companion is not None:
                                self._request_contacts(self._companion)
                            elif self.health.probe_active:
                                self.health = replace(
                                    self.health, probe_duration_seconds=time.monotonic() - started
                                )
                            sequence = session.liveness_sequence
                            verified_at = received_at
                            deadline = float("inf")
                            next_probe = time.monotonic() + PROBE_INTERVAL_SECONDS
                            self.transport_state = "connected"
                            self.health = replace(self.health, probe_active=False)
                        await self._deliver(observations)
                    code, note = self._status(probing=self.health.probe_active)
                    self.health = replace(
                        self.health,
                        radio_node_id="meshcore:" + session.public_key
                        if session.public_key
                        else None,
                        radio_firmware=session.firmware,
                        radio_firmware_reported_at=session.firmware_reported_at,
                        radio_board=session.board,
                        radio_role=session.role,
                        radio_verified_at=verified_at,
                        code=code,
                        note=note,
                    )
        except (TransportError, SourceError) as error:
            self.transport_state = "upstream_unavailable"
            self.health = replace(
                self.health,
                state=self.transport_state,
                code=error.code,
                radio_verified_at=verified_at,
                failure_detected_at=utc_now(),
                probe_active=False,
                note="MeshCore radio or gateway unavailable. Reconnection uses bounded backoff.",
            )
        finally:
            # The link is closed, so its final counts include frames nobody read. A session
            # that never verified its radio still holds packets that nobody may use. Count
            # both before any await, because this task can already be canceled.
            session.close()
            self._account_session()
            self._stop = None
            if opened is not None:
                unread = (
                    reader is not None
                    and reader.done()
                    and not reader.cancelled()
                    and reader.exception() is None
                )
                self._check_link(opened.health, unread=int(unread))
            self._record_startup_loss()
            if reader is not None:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            stopping.cancel()
            await asyncio.gather(stopping, return_exceptions=True)
            if self._owner is not None:
                await uninterrupted(self._owner.close())
            if stop.is_set():
                self.transport_state = "stopped"
                self.health = replace(self.health, probe_active=False)

    async def run(self, stop: asyncio.Event, heartbeat: Callable[[], None]) -> None:
        def pulse() -> None:
            if not self.admission_allowed():
                self.health = replace(
                    self.health,
                    code="supervisor_ownership_lost",
                    note="Source ownership is unavailable; radio collection is stopping.",
                )
                stop.set()
            heartbeat()

        await self.run_session(stop, pulse, lambda: self.receive(stop))
