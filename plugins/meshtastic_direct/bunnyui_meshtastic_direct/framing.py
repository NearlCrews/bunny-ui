"""Bounded framing shared by serial and TCP byte streams."""

from dataclasses import dataclass, field

MAGIC = b"\x94\xc3"
MAX_PAYLOAD = 512


class FramingError(ValueError):
    """The peer exceeded its framing error budget or closed a partial frame."""


def frame(payload: bytes) -> bytes:
    """Wrap one protobuf payload without decoding it."""
    if not 1 <= len(payload) <= MAX_PAYLOAD:
        raise FramingError("payload must contain between 1 and 512 bytes")
    return MAGIC + len(payload).to_bytes(2, "big") + payload


@dataclass
class FrameDecoder:
    """Consume arbitrary chunks while retaining at most one bounded frame.

    Startup console noise has a larger bounded resynchronization budget. After
    synchronization, valid frames reset the consecutive error budget. A framing
    error permanently closes this decoder. Payload bytes remain opaque.
    """

    max_errors: int = 64
    startup_errors: int = 4096
    errors: int = field(default=0, init=False)
    closed: bool = field(default=False, init=False)
    _buffer: bytearray = field(default_factory=bytearray, init=False, repr=False)
    _expected: int | None = field(default=None, init=False, repr=False)
    _consecutive_errors: int = field(default=0, init=False, repr=False)
    _synchronized: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        if min(self.max_errors, self.startup_errors) < 1:
            raise ValueError("framing budgets must be positive")

    @property
    def buffered_bytes(self) -> int:
        """Expose memory occupancy for deterministic bounds checks."""
        return len(self._buffer)

    def _error(self) -> None:
        self.errors += 1
        self._consecutive_errors += 1
        budget = self.max_errors if self._synchronized else self.startup_errors
        if self._consecutive_errors >= budget:
            self.closed = True
            self._buffer.clear()
            raise FramingError("framing error budget exhausted")

    def feed(self, chunk: bytes) -> list[bytes]:
        """Return complete payloads; never buffer the caller's entire chunk.

        If the error budget runs out after this chunk already completed a frame,
        return those payloads with closed set. The next feed raises.
        """
        if self.closed:
            raise FramingError("decoder is closed")
        payloads: list[bytes] = []
        try:
            self._consume(chunk, payloads)
        except FramingError:
            if not payloads:
                raise
        return payloads

    def _consume(self, chunk: bytes, payloads: list[bytes]) -> None:
        for value in chunk:
            self._buffer.append(value)
            if self._expected is not None:
                if len(self._buffer) == self._expected + 4:
                    payloads.append(bytes(self._buffer[4:]))
                    self._buffer.clear()
                    self._expected = None
                    self._synchronized = True
                    self._consecutive_errors = 0
                continue
            if len(self._buffer) == 1 and value != MAGIC[0]:
                self._buffer.clear()
                self._error()
            elif len(self._buffer) == 2 and value != MAGIC[1]:
                self._buffer[:] = bytes([value]) if value == MAGIC[0] else b""
                self._error()
            elif len(self._buffer) == 4:
                length = int.from_bytes(self._buffer[2:4], "big")
                if 1 <= length <= MAX_PAYLOAD:
                    self._expected = length
                else:
                    # Header bytes can themselves end in a new magic prefix.
                    tail = bytes(self._buffer[2:4])
                    self._buffer.clear()
                    self._error()
                    if tail == MAGIC:
                        self._buffer.extend(MAGIC)
                    elif tail[-1:] == MAGIC[:1]:
                        self._buffer.extend(MAGIC[:1])

    def finish(self) -> None:
        """Treat an incomplete header or payload at EOF as a truncated frame."""
        self.closed = True
        if self._buffer:
            self._buffer.clear()
            raise FramingError("truncated frame at EOF")
