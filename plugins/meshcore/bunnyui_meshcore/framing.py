"""Bounded companion framing and repeater line splitting for byte streams.

Bluetooth delivers one whole companion frame per notification, so only serial and
TCP streams use these decoders. Contents stay opaque to this module.
"""

from dataclasses import dataclass, field

INCOMING_MARKER = b">"
OUTGOING_MARKER = b"<"
HEADER_BYTES = 3
MAX_PAYLOAD = 512
MAX_LINE = 4096


class FramingError(ValueError):
    """The peer exceeded its framing error budget or closed a partial record."""


def frame(payload: bytes) -> bytes:
    """Wrap one companion command for a serial or TCP stream."""
    if not 1 <= len(payload) <= MAX_PAYLOAD:
        raise FramingError("payload must contain between 1 and 512 bytes")
    return OUTGOING_MARKER + len(payload).to_bytes(2, "little") + payload


@dataclass
class FrameDecoder:
    """Consume arbitrary chunks while retaining at most one bounded frame.

    The one-byte marker is weak, because console text also contains it. An
    impossible length therefore skips only the marker and rescans the bytes after
    it. A valid frame resets the consecutive error budget. Exhausting the budget
    permanently closes this decoder.
    """

    max_errors: int = 64
    startup_errors: int = 4096
    errors: int = field(default=0, init=False)
    closed: bool = field(default=False, init=False)
    _buffer: bytearray = field(default_factory=bytearray, init=False, repr=False)
    _consecutive_errors: int = field(default=0, init=False, repr=False)
    _synchronized: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        if min(self.max_errors, self.startup_errors) < 1:
            raise ValueError("framing budgets must be positive")

    @property
    def buffered_bytes(self) -> int:
        """Expose memory occupancy for deterministic bounds checks."""
        return len(self._buffer)

    def _skip(self) -> None:
        del self._buffer[0]
        self.errors += 1
        self._consecutive_errors += 1
        budget = self.max_errors if self._synchronized else self.startup_errors
        if self._consecutive_errors >= budget:
            self.closed = True
            self._buffer.clear()
            raise FramingError("framing error budget exhausted")

    def feed(self, data: bytes) -> tuple[bytes, ...]:
        """Return complete payloads; never buffer the caller's entire chunk.

        If the error budget runs out after this chunk already completed a frame,
        return those payloads with closed set. The next feed raises.
        """
        if self.closed:
            raise FramingError("decoder is closed")
        payloads: list[bytes] = []
        try:
            for value in data:
                self._buffer.append(value)
                self._advance(payloads)
        except FramingError:
            if not payloads:
                raise
        return tuple(payloads)

    def _advance(self, payloads: list[bytes]) -> None:
        while self._buffer:
            if self._buffer[0] != INCOMING_MARKER[0]:
                self._skip()
                continue
            if len(self._buffer) < HEADER_BYTES:
                return
            length = int.from_bytes(self._buffer[1:HEADER_BYTES], "little")
            if not 1 <= length <= MAX_PAYLOAD:
                self._skip()
                continue
            if len(self._buffer) == HEADER_BYTES + length:
                payloads.append(bytes(self._buffer[HEADER_BYTES:]))
                self._buffer.clear()
                self._synchronized = True
                self._consecutive_errors = 0
            return

    def finish(self) -> None:
        """Treat an incomplete header or payload at EOF as a truncated frame."""
        self.closed = True
        if self._buffer:
            self._buffer.clear()
            raise FramingError("truncated frame at EOF")


@dataclass
class LineDecoder:
    """Split repeater console output without ever returning part of a line.

    A line longer than the limit is noise. Its bytes are discarded up to the next
    terminator, so a tail can never be mistaken for a complete record.
    """

    max_line: int = MAX_LINE
    errors: int = field(default=0, init=False)
    closed: bool = field(default=False, init=False)
    _buffer: bytearray = field(default_factory=bytearray, init=False, repr=False)
    _discarding: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        if not 1 <= self.max_line <= MAX_LINE:
            raise ValueError("line limit must be between 1 and 4096 bytes")

    @property
    def buffered_bytes(self) -> int:
        """Expose memory occupancy for deterministic bounds checks."""
        return len(self._buffer)

    def feed(self, data: bytes) -> tuple[bytes, ...]:
        """Return complete nonempty lines without their CR or LF terminators."""
        if self.closed:
            raise FramingError("decoder is closed")
        lines: list[bytes] = []
        for value in data:
            if value in b"\r\n":
                if self._buffer:
                    lines.append(bytes(self._buffer))
                    self._buffer.clear()
                self._discarding = False
            elif self._discarding:
                continue
            elif len(self._buffer) == self.max_line:
                self._buffer.clear()
                self._discarding = True
                self.errors += 1
            else:
                self._buffer.append(value)
        return tuple(lines)

    def finish(self) -> None:
        """Treat an unterminated line at EOF as truncated."""
        self.closed = True
        if self._buffer or self._discarding:
            self._buffer.clear()
            raise FramingError("truncated line at EOF")
