"""Bounded passive repeater console session for status and optional packet logs.

The repeater console has no nonce, and its log lines carry no signal values. A
session therefore reports a local identity, not a proven one, and leaves signal
values unknown instead of borrowing a nearby statistics sample.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, NoReturn, cast

from bunnyui.domain.ingestion import MeshObservation, PublicKeyClaim, TelemetryValue

from bunnyui_meshcore.codec import (
    MAX_PACKET,
    board_name,
    decode_packet,
    display_name,
    full_public_key,
    local_observation,
    supported_release,
)
from bunnyui_meshcore.framing import MAX_LINE
from bunnyui_meshcore.session import (
    SessionError,
    StartupBuffer,
    expected_identity,
    require_receive_time,
)

RepeaterSourceType = Literal["repeater_log", "repeater_status"]
Outcome = Literal["value", "rejected", "unanswered"]

# The firmware matches some commands by prefix, and sibling "get" commands return
# passwords and the private key. Only these exact requests are ever produced.
VERSION, PUBLIC_KEY, ROLE = "ver", "get public.key", "get role"
NAME, REPEAT, BOARD = "get name", "get repeat", "board"
CORE_STATS, RADIO_STATS, PACKET_STATS = "stats-core", "stats-radio", "stats-packets"
REQUIRED_QUERIES = (VERSION, PUBLIC_KEY, ROLE)
QUERIES = (*REQUIRED_QUERIES, NAME, REPEAT, CORE_STATS, RADIO_STATS, PACKET_STATS, BOARD)

_VERSION_REPLY = re.compile(r"(\S{1,48}) \(Build: [0-9A-Za-z :.-]{1,32}\)")
_ERROR_REPLIES = ("Unknown command", "??:", "Error", "ERR", "Err")
_LOG_MARKER = b" RAW: "
_LOG_LINE = re.compile(
    rb"([a-z.\- ]{0,16})\d{2}:\d{2}:\d{2} - \d{1,2}/\d{1,2}/\d{4} U RAW: ([0-9A-Fa-f]+)"
)


@dataclass(frozen=True)
class _Metric:
    name: str
    unit: str
    scale: float = 1
    minimum: int = 0
    maximum: int = 0xFFFFFFFF


# The radio reply also holds its last RSSI and SNR. They belong to no identified
# packet, so they are deliberately absent here.
_STATS: dict[str, dict[str, _Metric]] = {
    CORE_STATS: {
        "battery_mv": _Metric("voltage", "V", 0.001, minimum=1, maximum=0xFFFF),
        "uptime_secs": _Metric("uptime", "s"),
        "queue_len": _Metric("transmit_queue", "1"),
    },
    RADIO_STATS: {
        "noise_floor": _Metric("noise_floor", "dBm", minimum=-200, maximum=-1),
        "tx_air_secs": _Metric("transmit_airtime", "s"),
        "rx_air_secs": _Metric("receive_airtime", "s"),
    },
    PACKET_STATS: {
        "recv": _Metric("packets_received", "1"),
        "sent": _Metric("packets_sent", "1"),
        "flood_tx": _Metric("flood_packets_sent", "1"),
        "direct_tx": _Metric("direct_packets_sent", "1"),
        "flood_rx": _Metric("flood_packets_received", "1"),
        "direct_rx": _Metric("direct_packets_received", "1"),
        "recv_errors": _Metric("receive_errors", "1"),
    },
}


def _commands(queries: tuple[str, ...]) -> tuple[bytes, ...]:
    # Only a carriage return ends a console command. Never send a bare one: it
    # would commit a region load that someone else left unfinished.
    return tuple(query.encode() + b"\r" for query in queries)


def _version(reply: str) -> str | None:
    match = _VERSION_REPLY.fullmatch(reply)
    return match[1] if match else None


def _setting(reply: str) -> str | None:
    return reply[2:] if reply.startswith("> ") else None


def _stats_text(reply: str) -> str | None:
    return reply if reply.startswith("{") and reply.endswith("}") else None


def _board(reply: str) -> str | None:
    """The only reply without a shape of its own, so it must not look like another one."""
    if reply.startswith((*_ERROR_REPLIES, "> ", "{")):
        return None
    return board_name(reply.encode())


def _reply_value(query: str, reply: str) -> str | None:
    """Return the reply text only when it has the shape this query produces."""
    shape: Callable[[str], str | None] = _setting
    if query == VERSION:
        shape = _version
    elif query in _STATS:
        shape = _stats_text
    elif query == BOARD:
        shape = _board
    return shape(reply)


def _telemetry(query: str, text: str) -> tuple[TelemetryValue, ...]:
    """Keep only named integer counters within the range their field can hold."""
    try:
        parsed: object = json.loads(text)
    except ValueError, RecursionError:
        return ()
    if not isinstance(parsed, dict):
        return ()
    fields = cast(dict[str, object], parsed)
    values: list[TelemetryValue] = []
    for field, metric in _STATS[query].items():
        number = fields.get(field)
        if (
            isinstance(number, int)
            and not isinstance(number, bool)
            and metric.minimum <= number <= metric.maximum
        ):
            values.append(TelemetryValue(metric.name, float(number * metric.scale), metric.unit))
    return tuple(values)


class RepeaterSession:
    """Interpret one repeater's console lines without changing its logging state.

    Opening a serial port can restart the board, which then loses or truncates early
    commands. A serial session therefore greets with the version query alone. Until
    that query is answered, console errors and boot text prove nothing. The console
    runs commands in order, so the first version reply also marks where later replies
    begin. A TCP gateway does not restart the board, so its session starts strictly.
    """

    def __init__(
        self, expected_public_key: str, source_type: RepeaterSourceType, connection: str
    ) -> None:
        self._expected = expected_identity(expected_public_key)
        if source_type not in {"repeater_log", "repeater_status"}:
            raise SessionError("invalid_repeater_source_type")
        self._source_type = source_type
        self._connection = connection
        self._started = self._closed = False
        self._greeting: tuple[str, ...] = (VERSION,) if connection == "serial" else QUERIES
        self._queries: list[str] = []
        self._follow_up: tuple[bytes, ...] = ()
        self._verified: set[str] = set()
        self._name: str | None = None
        self._reported: PublicKeyClaim | None = None
        self._startup = StartupBuffer()
        self.ready = False
        self.public_key: str | None = None
        self.firmware: str | None = None
        self.firmware_reported_at: datetime | None = None
        self.role: str | None = None
        self.board: str | None = None
        self.repeat_enabled: bool | None = None
        self.last_reason: str | None = None
        self.liveness_sequence = 0
        self.last_liveness_at: datetime | None = None
        self.packet_logs = 0
        self.packet_log_records_seen = 0
        self.malformed_lines = 0
        self.unanswered_queries = 0

    @property
    def invalid_records(self) -> int:
        """Count damaged records. Boot text and other console noise are not records."""
        return self.malformed_lines

    @property
    def pending_probe(self) -> bool:
        """Report whether the current requests still lack a verified identity."""
        return self._started and not self._closed and len(self._verified) < len(REQUIRED_QUERIES)

    @property
    def outstanding(self) -> int:
        """Count unanswered queries, so a caller can send the next one after a reply."""
        return len(self._queries)

    @property
    def startup_dropped(self) -> int:
        """Count observations lost before verification, so the runtime can record a gap."""
        return self._startup.dropped

    @property
    def startup_loss(self) -> tuple[datetime, datetime] | None:
        """Return when the first and last of those lost observations were received."""
        return self._startup.loss

    def _begin(self, queries: tuple[str, ...] = QUERIES) -> tuple[bytes, ...]:
        self._queries = list(queries)
        self._follow_up = ()
        self._verified.clear()
        return _commands(queries)

    def start(self) -> tuple[bytes, ...]:
        if self._started:
            raise SessionError("session_already_started")
        self._started = True
        return self._begin(self._greeting)

    def retry_start(self) -> tuple[bytes, ...]:
        """Greet again, even after a partial identity, because the board can have restarted."""
        if not self._started or self._closed or self.ready:
            raise SessionError("startup_not_pending")
        self.unanswered_queries += len(self._queries)
        return self._begin(self._greeting)

    def follow_up(self) -> tuple[bytes, ...]:
        """Return, once, the remaining reads that a serial version reply unlocked."""
        requests, self._follow_up = self._follow_up, ()
        return requests

    def probe(self) -> tuple[bytes, ...]:
        """Repeat the same local reads. Optional replies still missing are abandoned."""
        if not self.ready:
            raise SessionError("session_not_ready")
        if self.pending_probe:
            raise SessionError("probe_in_progress")
        self.unanswered_queries += len(self._queries)
        return self._begin()

    async def consume(self, line: bytes, at: datetime) -> tuple[MeshObservation, ...]:
        self.last_reason = None
        if not self._started:
            raise SessionError("session_not_started")
        if self._closed:
            raise SessionError("session_closed")
        require_receive_time(at)
        if len(line) > MAX_LINE:
            self.malformed_lines += 1
            raise SessionError("console_line_size_limit")
        if not self.ready:
            self._startup.require_budget()
        observations = await self._dispatch(line.strip(b"\r\n"), at)
        if not self.ready:
            self._startup.account(len(line), observations)
            return ()
        return (*self._startup.release(), *observations)

    async def _dispatch(self, line: bytes, at: datetime) -> tuple[MeshObservation, ...]:
        text = line.decode("utf-8", "ignore").strip()
        replied = text.startswith("-> ")
        if not replied and _LOG_MARKER in line:
            return await self._packet_log(line, at)
        if not replied and text in self._queries:
            return self._echo(text, at)
        return self._reply(text.removeprefix("-> ").strip(), replied, at)

    def close(self) -> None:
        """End the session, and count held observations as lost. Repeating it is safe."""
        self._closed = True
        self.ready = False
        self._startup.discard()

    def _fail(self, code: str) -> NoReturn:
        """Close the session so nothing buffered can be attributed to this repeater."""
        self.close()
        raise SessionError(code)

    async def _packet_log(self, line: bytes, at: datetime) -> tuple[MeshObservation, ...]:
        """Decode one logged packet. The line's clock is unverified and is not used."""
        if self._source_type != "repeater_log":
            self.last_reason = "packet_log_ignored_in_status_mode"
            return ()
        self.packet_log_records_seen += 1
        match = _LOG_LINE.fullmatch(line)
        if match is None:
            return self._malformed("malformed_packet_log")
        echo, digits = match[1].decode(), match[2].decode()
        # The console echoes typed characters, so part of a pending command can
        # precede a log line. Any other prefix means the line was damaged.
        if echo and not any(query.startswith(echo) for query in self._queries):
            return self._malformed("malformed_packet_log")
        if len(digits) % 2 or len(digits) > MAX_PACKET * 2:
            return self._malformed("malformed_packet_log")
        result = await decode_packet(
            bytes.fromhex(digits),
            at,
            gateway_key=self._expected,
            connection=self._connection,
            extra_notes=("repeater_packet_log",),
        )
        if result.observation is None:
            return self._malformed(result.reason)
        self.packet_logs += 1
        self.last_reason = result.reason
        return (result.observation,)

    def _malformed(self, reason: str | None) -> tuple[MeshObservation, ...]:
        self.malformed_lines += 1
        self.last_reason = reason
        return ()

    def _echo(self, query: str, at: datetime) -> tuple[MeshObservation, ...]:
        """Use the echoed command to mark which query the next reply answers.

        The console runs commands in order, so replies to earlier queries are lost.
        """
        observations: list[MeshObservation] = []
        while self._queries[0] != query:
            observations.extend(self._resolve("unanswered", "", at))
        return tuple(observations)

    def _reply(self, reply: str, replied: bool, at: datetime) -> tuple[MeshObservation, ...]:
        if not self._queries:
            self.last_reason = "unrequested_line_discarded"
            return ()
        query = self._queries[0]
        # Any printed line could pass for a board, so only a marked reply names one.
        value = _reply_value(query, reply) if replied or query != BOARD else None
        if value is not None:
            return self._resolve("value", value, at)
        # Only a serial greeting waits for the version alone. An error then can answer
        # a command that the restarting board truncated, so the caller asks again.
        greeting = self._queries == [VERSION]
        # A late reply to an earlier probe must not end a verified session, so an
        # identity query fails only when the console reports an error for it.
        if (
            replied
            and not greeting
            and (query not in REQUIRED_QUERIES or reply.startswith(_ERROR_REPLIES))
        ):
            return self._resolve("rejected", "", at)
        # Boot text and debug output share this console and answer nothing.
        self.last_reason = "unrequested_line_discarded"
        return ()

    def _resolve(self, outcome: Outcome, value: str, at: datetime) -> tuple[MeshObservation, ...]:
        """Finish the oldest query, whatever its outcome."""
        query = self._queries.pop(0)
        if outcome != "value":
            self.unanswered_queries += 1
            self.last_reason = f"query_{outcome}"
            if query in REQUIRED_QUERIES:
                self._fail("repeater_identity_unavailable")
        elif query in REQUIRED_QUERIES:
            self._verify(query, value, at)
        elif query == BOARD:
            self.board = value
        elif query == REPEAT:
            self.repeat_enabled = {"on": True, "off": False}.get(value)
        elif query in _STATS:
            return self._status(query, value, at)
        if query == NAME:
            if outcome == "value":
                self._name = display_name(value)
            return self._identity(at)
        return ()

    def _verify(self, query: str, value: str, at: datetime) -> None:
        if query == VERSION:
            if not supported_release(value):
                self._fail("unsupported_firmware")
            if self.firmware not in {None, value}:
                self._fail("radio_firmware_changed")
            self.firmware = value
            self.firmware_reported_at = at
            if not self._queries:
                # The serial greeting was answered, so the other reads can follow.
                self._queries = list(QUERIES[1:])
                self._follow_up = _commands(QUERIES[1:])
        elif query == PUBLIC_KEY:
            key = full_public_key(value)
            if key != self._expected:
                self._fail("radio_identity_mismatch")
            self.public_key = key
        else:
            if value != "repeater":
                self._fail("unsupported_repeater_role")
            self.role = value
        self._verified.add(query)
        if len(self._verified) == len(REQUIRED_QUERIES):
            self.ready = True
            self.liveness_sequence += 1
            self.last_liveness_at = at

    def _claim(self) -> PublicKeyClaim:
        return PublicKeyClaim(
            public_key=self._expected, name=self._name, firmware=self.firmware, role=self.role
        )

    def _identity(self, at: datetime) -> tuple[MeshObservation, ...]:
        claim = self._claim()
        if claim == self._reported:
            return ()
        self._reported = claim
        return (local_observation(claim, at, connection=self._connection),)

    def _status(self, query: str, text: str, at: datetime) -> tuple[MeshObservation, ...]:
        telemetry = _telemetry(query, text)
        if not telemetry:
            return self._malformed("malformed_status_reply")
        return (
            local_observation(self._claim(), at, connection=self._connection, telemetry=telemetry),
        )
