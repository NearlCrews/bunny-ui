"""Bounded passive companion session with an explicit local command allowlist."""

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Literal, NoReturn

from bunnyui.domain.ingestion import MeshObservation, PublicKeyClaim
from meshcore.events import EventType
from meshcore.packets import PacketType

from bunnyui_meshcore.codec import (
    CodecError,
    DeviceInfo,
    SelfInfo,
    contact_observation,
    decode_packet,
    full_public_key,
    local_observation,
    parse_contact,
    parse_device_info,
    parse_self_info,
)
from bunnyui_meshcore.framing import MAX_PAYLOAD

# These three requests are the only bytes this session can produce. Each is
# answered by the connected radio itself and changes no setting, clock, or queue.
DEVICE_QUERY = b"\x16\x03"
APP_START = b"\x01\x03      BunnyUI"
CONTACTS_REQUEST = b"\x04"

MAX_STARTUP_RECORDS = 4096
MAX_STARTUP_BYTES = 1024 * 1024
MAX_BUFFERED_OBSERVATIONS = 128
# DEVICE_INFO can describe at most 510 contacts. The margin allows later builds.
MAX_CONTACTS = 1024

_KNOWN_CODES = frozenset(item.value for item in PacketType)
_MESSAGE_CODES = frozenset(
    {
        PacketType.CONTACT_MSG_RECV.value,
        PacketType.CHANNEL_MSG_RECV.value,
        PacketType.CONTACT_MSG_RECV_V3.value,
        PacketType.CHANNEL_MSG_RECV_V3.value,
        PacketType.CHANNEL_DATA_RECV.value,
    }
)
_SECRET_CODES = frozenset(
    {
        PacketType.PRIVATE_KEY.value,
        PacketType.CHANNEL_INFO.value,
        PacketType.DEFAULT_FLOOD_SCOPE.value,
    }
)

ContactState = Literal[
    "not_requested",
    "requested",
    "receiving",
    "complete",
    "partial",
    "interrupted",
    "expired",
    "unavailable",
]
_LISTING_STATES = frozenset({"requested", "receiving"})
# Records already in flight can still arrive after a probe or deadline ends a listing.
_RECORD_STATES = frozenset({"receiving", "interrupted", "expired"})


class SessionError(ValueError):
    """Finite protocol failure without radio fields, bodies, or configuration."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def expected_identity(value: str) -> str:
    key = full_public_key(value)
    if key is None:
        raise SessionError("invalid_expected_identity")
    return key


def require_receive_time(received_at: datetime) -> None:
    if received_at.tzinfo is None or received_at.utcoffset() != timedelta(0):
        raise SessionError("invalid_receive_time")


class StartupBuffer:
    """Hold bounded normalized observations until the radio's identity is verified.

    Every observation is either released once or counted once as dropped.
    """

    def __init__(self) -> None:
        self._held: list[MeshObservation] = []
        self._records = self._bytes = 0
        self.dropped = 0
        # First and last receive times of the dropped observations.
        self.loss: tuple[datetime, datetime] | None = None

    def require_budget(self) -> None:
        """Refuse every record after the one that crossed the budget, before any decoding."""
        if self._records > MAX_STARTUP_RECORDS or self._bytes > MAX_STARTUP_BYTES:
            raise SessionError("handshake_budget_exceeded")

    def account(self, size: int, observations: tuple[MeshObservation, ...]) -> None:
        """Hold one interpreted record, then end a startup whose budget it crossed.

        The crossing record already left the link, so it is held and lost like the others.
        """
        self.hold(observations)
        self._records += 1
        self._bytes += size
        try:
            self.require_budget()
        except SessionError:
            self.discard()
            raise

    def hold(self, observations: tuple[MeshObservation, ...]) -> None:
        for value in observations:
            if len(self._held) >= MAX_BUFFERED_OBSERVATIONS:
                self._drop(value)
                continue
            notes = (*value.notes, "received_before_identity_verification")
            self._held.append(replace(value, notes=notes))

    def release(self) -> tuple[MeshObservation, ...]:
        held = tuple(self._held)
        self._held.clear()
        return held

    def discard(self) -> None:
        """Drop what is still held, because no verified radio can claim it."""
        for value in self.release():
            self._drop(value)

    def _drop(self, value: MeshObservation) -> None:
        self.dropped += 1
        since, until = self.loss or (value.received_at, value.received_at)
        self.loss = (min(since, value.received_at), max(until, value.received_at))


class CompanionSession:
    """Interpret companion frames for one explicitly expected radio.

    The protocol has no nonce, so a completed probe shows that the expected radio
    answered after the request. It does not prove which request caused an answer.
    """

    def __init__(self, expected_public_key: str, connection: str) -> None:
        self._expected = expected_identity(expected_public_key)
        self._connection = connection
        self._started = self._pending = self._closed = False
        self._self_info: SelfInfo | None = None
        self._device_info: DeviceInfo | None = None
        self._reported: tuple[SelfInfo, str] | None = None
        self._startup = StartupBuffer()
        self._contact_count = 0
        self._contact_keys: set[str] = set()
        self._contacts_announced: int | None = None
        self._contacts_listed: set[str] = set()
        self._contacts_damaged = False
        self.contact_state: ContactState = "not_requested"
        self.ready = False
        self.public_key: str | None = None
        self.firmware: str | None = None
        self.board: str | None = None
        self.firmware_reported_at: datetime | None = None
        self.last_reason: str | None = None
        self.liveness_sequence = 0
        self.last_liveness_at: datetime | None = None
        self.packet_logs = 0
        self.packet_log_records_seen = 0
        self.malformed_frames = 0
        self.unknown_frames = 0

    @property
    def role(self) -> str:
        """The firmware type that this protocol belongs to."""
        return "companion"

    @property
    def outstanding(self) -> int:
        """Count the requests that still wait for an answer."""
        return int(self._pending or self.listing_contacts)

    @property
    def pending_probe(self) -> bool:
        return self._pending

    @property
    def invalid_records(self) -> int:
        """Count frames that produced nothing because they were damaged or unknown."""
        return self.malformed_frames + self.unknown_frames

    @property
    def contact_records(self) -> int:
        """Count listed contact frames, damaged or not, so a caller can see progress."""
        return self._contact_count

    @property
    def listing_contacts(self) -> bool:
        return self.contact_state in _LISTING_STATES

    @property
    def startup_dropped(self) -> int:
        """Count observations lost before verification, so the runtime can record a gap."""
        return self._startup.dropped

    @property
    def startup_loss(self) -> tuple[datetime, datetime] | None:
        """Return when the first and last of those lost observations were received."""
        return self._startup.loss

    def _begin(self) -> tuple[bytes, ...]:
        self._pending = True
        self._self_info = self._device_info = None
        return (DEVICE_QUERY, APP_START)

    def start(self) -> tuple[bytes, ...]:
        if self._started:
            raise SessionError("session_already_started")
        self._started = True
        return self._begin()

    def retry_start(self) -> tuple[bytes, ...]:
        """Repeat both startup reads. A radio that restarted can have answered only one."""
        if not self._started or self._closed or self.ready:
            raise SessionError("startup_not_pending")
        return (DEVICE_QUERY, APP_START)

    def follow_up(self) -> tuple[bytes, ...]:
        """Return requests that the last reply unlocked. A companion has none."""
        return ()

    def probe(self) -> tuple[bytes, ...]:
        """Repeat the local startup reads. APP_START ends an unfinished contact listing."""
        if not self.ready:
            raise SessionError("session_not_ready")
        if self._pending:
            raise SessionError("probe_in_progress")
        if self.listing_contacts:
            self.contact_state = "interrupted"
        return self._begin()

    def expire_contacts(self) -> None:
        """End a listing that outlived its caller's deadline, before the next probe."""
        if self.listing_contacts:
            self.contact_state = "expired"

    def contacts_request(self) -> bytes:
        """Return the one contact listing request allowed for a verified session."""
        if not self.ready:
            raise SessionError("session_not_ready")
        if self.contact_state != "not_requested":
            raise SessionError("contacts_already_requested")
        self.contact_state = "requested"
        return CONTACTS_REQUEST

    async def consume(self, payload: bytes, at: datetime) -> tuple[MeshObservation, ...]:
        self.last_reason = None
        if not self._started:
            raise SessionError("session_not_started")
        if self._closed:
            raise SessionError("session_closed")
        require_receive_time(at)
        if not 0 < len(payload) <= MAX_PAYLOAD:
            self.malformed_frames += 1
            raise SessionError("radio_frame_size_limit")
        if not self.ready:
            self._startup.require_budget()
        observations = await self._dispatch(payload, at)
        if not self.ready:
            self._startup.account(len(payload), observations)
            return ()
        return (*self._startup.release(), *observations)

    async def _dispatch(self, payload: bytes, at: datetime) -> tuple[MeshObservation, ...]:
        code = payload[0]
        if code == PacketType.LOG_DATA.value:
            return await self._packet_log(payload, at)
        if code in {PacketType.SELF_INFO.value, PacketType.DEVICE_INFO.value}:
            return await self._identity(payload, at)
        if code in {PacketType.CONTACT.value, PacketType.PUSH_CODE_NEW_ADVERT.value}:
            return await self._contact(payload, at)
        if code == PacketType.CONTACT_START.value:
            self._contacts_started(payload)
        elif code == PacketType.CONTACT_END.value:
            self._contacts_ended()
        elif code == PacketType.CONTACT_DELETED.value:
            self._contact_keys.discard(payload[1:33].hex())
        elif code == PacketType.ERROR.value:
            self._command_error()
        elif code in _MESSAGE_CODES:
            self.last_reason = "message_body_discarded"
        elif code in _SECRET_CODES:
            self.last_reason = "secret_frame_discarded"
        elif code in _KNOWN_CODES:
            self.last_reason = "unrequested_frame_discarded"
        else:
            self.unknown_frames += 1
            self.last_reason = "unsupported_radio_frame"
        return ()

    def _malformed(self, reason: str | None) -> tuple[MeshObservation, ...]:
        self.malformed_frames += 1
        self.last_reason = reason
        return ()

    def _command_error(self) -> None:
        if self.contact_state == "requested":
            self.contact_state = "unavailable"
            self.last_reason = "contact_catalog_unavailable"
        elif not self.ready:
            self._fail("radio_command_rejected")
        else:
            self.last_reason = "radio_command_rejected"

    async def _packet_log(self, payload: bytes, at: datetime) -> tuple[MeshObservation, ...]:
        """Read the logged SNR, RSSI, and packet. Malformed RF data never ends a session."""
        self.packet_log_records_seen += 1
        if len(payload) < 4:
            return self._malformed("packet_log_truncated")
        rssi = int.from_bytes(payload[2:3], signed=True)
        # The radio narrows RSSI to one byte, so a value below -128 dBm wraps upward.
        plausible = rssi < 0
        notes = ("companion_packet_log",)
        result = await decode_packet(
            payload[3:],
            at,
            gateway_key=self._expected,
            connection=self._connection,
            snr_db=int.from_bytes(payload[1:2], signed=True) / 4,
            rssi_dbm=float(rssi) if plausible else None,
            known_keys=self._contact_keys,
            extra_notes=notes if plausible else (*notes, "rssi_out_of_range"),
        )
        if result.observation is None:
            return self._malformed(result.reason)
        self.packet_logs += 1
        self.last_reason = result.reason
        return (result.observation,)

    async def _identity(self, payload: bytes, at: datetime) -> tuple[MeshObservation, ...]:
        try:
            if payload[0] == PacketType.SELF_INFO.value:
                info = await parse_self_info(payload)
                if info.public_key != self._expected:
                    self._fail("radio_identity_mismatch")
                self.public_key, self._self_info = info.public_key, info
            else:
                device = await parse_device_info(payload)
                if self.firmware not in {None, device.firmware}:
                    self._fail("radio_firmware_changed")
                self.firmware, self._device_info = device.firmware, device
                self.board = device.board
                self.firmware_reported_at = at
        except CodecError as error:
            # An unsupported release is a readable reply, not a damaged one.
            self.malformed_frames += error.code != "unsupported_firmware"
            self._fail(error.code)
        return self._complete(at)

    def close(self) -> None:
        """End the session, and count held observations as lost. Repeating it is safe."""
        self._closed = True
        self.ready = self._pending = False
        self._startup.discard()

    def _fail(self, code: str) -> NoReturn:
        """Close the session so nothing buffered can be attributed to this radio."""
        self.close()
        raise SessionError(code)

    def _complete(self, at: datetime) -> tuple[MeshObservation, ...]:
        info, device = self._self_info, self._device_info
        if not self._pending or info is None or device is None:
            return ()
        self._pending = False
        self.ready = True
        self.liveness_sequence += 1
        self.last_liveness_at = at
        if self._reported == (info, device.firmware):
            return ()
        self._reported = (info, device.firmware)
        claim = PublicKeyClaim(
            public_key=info.public_key, name=info.name, firmware=device.firmware, role=info.role
        )
        return (local_observation(claim, at, connection=self._connection, position=info.position),)

    def _contacts_started(self, payload: bytes) -> None:
        if self.contact_state != "requested":
            self.last_reason = "unrequested_frame_discarded"
            return
        self.contact_state = "receiving"
        if len(payload) != 5:
            # The records can still be read, but nothing can prove that they are all there.
            self._malformed("malformed_contact_start")
            return
        announced = int.from_bytes(payload[1:5], "little")
        if announced > MAX_CONTACTS:
            self._fail("contact_catalog_limit")
        self._contacts_announced = announced

    def _contacts_ended(self) -> None:
        """Compare the finished listing with the count that the radio announced.

        The end frame shows only that the radio's iterator finished. Distinct keys are
        compared, so a repeated record cannot stand in for a missing one.
        """
        if self.contact_state != "requested" and self.contact_state not in _RECORD_STATES:
            self.last_reason = "unrequested_frame_discarded"
            return
        announced = self._contacts_announced
        if announced is None or self._contacts_damaged or len(self._contacts_listed) < announced:
            self.contact_state = "partial"
            self.last_reason = "contact_catalog_partial"
        else:
            self.contact_state = "complete"

    async def _contact(self, payload: bytes, at: datetime) -> tuple[MeshObservation, ...]:
        listed = payload[0] == PacketType.CONTACT.value
        if listed:
            if self.contact_state == "requested":
                # The start frame was lost, so the announced count stays unknown.
                self.contact_state = "receiving"
            elif self.contact_state not in _RECORD_STATES:
                self.last_reason = "unrequested_frame_discarded"
                return ()
            self._contact_count += 1
            if self._contact_count > MAX_CONTACTS:
                self._fail("contact_catalog_limit")
        try:
            contact = await parse_contact(
                payload, EventType.NEXT_CONTACT if listed else EventType.NEW_CONTACT
            )
        except CodecError as error:
            self._contacts_damaged |= listed
            return self._malformed(error.code)
        if listed:
            self._contacts_listed.add(contact.public_key)
        if contact.transient:
            self.last_reason = "transient_contact_skipped"
            return ()
        if len(self._contact_keys) < MAX_CONTACTS:
            self._contact_keys.add(contact.public_key)
        return (
            contact_observation(
                contact, at, gateway_key=self._expected, connection=self._connection
            ),
        )
