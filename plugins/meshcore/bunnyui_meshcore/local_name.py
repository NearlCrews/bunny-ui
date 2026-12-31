"""Read or change the name of one connected radio with the commands of its own protocol.

The replies carry no request number, so the connector starts an exchange only while nothing
else waits for an answer. The radio answers in order. A reply that arrives while another one
is due is therefore older, or it is a push that no request caused.
"""

import hmac
from typing import Literal

from bunnyui.domain.radio_names import valid_meshcore_name
from bunnyui.domain.setting_exchange import ExchangeResult, ExchangeState, require_revision
from meshcore.packets import PacketType

from bunnyui_meshcore.codec import MAX_NAME_BYTES, SELF_INFO_BYTES
from bunnyui_meshcore.session import APP_START, expected_identity

SET_NAME = b"\x08"
READ_KEY, READ_NAME = b"get public.key\r", b"get name\r"
_VALUE = b"-> > "


def shown(raw: bytes) -> str:
    """Show a saved name, even one that another program stored with unusable characters."""
    return "".join(
        "\ufffd" if ord(char) < 32 or 127 <= ord(char) < 160 else char
        for char in raw.decode("utf-8", "replace")
    )


class NameExchange:
    """The identity, revision, and result that every name exchange shares."""

    def __init__(self, public_key: str, *, revision_key: bytes) -> None:
        if len(revision_key) != 32:
            raise ValueError("invalid_owner_revision_key")
        self._identity = expected_identity(public_key)
        self._revision_key = revision_key
        self.write_started = False
        self.result: ExchangeResult | None = None

    def _revision(self, raw: bytes) -> str:
        body = bytes.fromhex(self._identity) + raw
        return hmac.digest(self._revision_key, body, "sha256").hex()

    def _end(
        self,
        state: ExchangeState,
        value: str | None = None,
        revision: str | None = None,
        code: str | None = None,
    ) -> None:
        self.result = ExchangeResult(state, value, revision, code)


class CompanionNameExchange(NameExchange):
    """Read the name with the identity, and check a change with a second read."""

    def __init__(
        self,
        public_key: str,
        *,
        revision_key: bytes,
        expected_revision: str | None = None,
        name: str | None = None,
    ) -> None:
        super().__init__(public_key, revision_key=revision_key)
        if name is not None:
            require_revision(expected_revision)
            if not valid_meshcore_name(name):
                raise ValueError("invalid_owner_name")
        self._expected, self._name = expected_revision, name
        self._awaiting: Literal["reading", "saving", "checking"] = "reading"

    def start(self) -> bytes:
        return APP_START

    def receive(self, frame: bytes, /) -> tuple[bytes, ...]:
        if self.result is not None or not frame:
            return ()
        code = frame[0]
        if code == PacketType.ERROR.value:
            # An error after the accepted write leaves the saved name unproven.
            checking = self._awaiting == "checking"
            self._end(
                "unknown" if checking else "rejected",
                code="owner_outcome_unknown" if checking else "radio_refused",
            )
        elif self._awaiting == "saving":
            if code == PacketType.OK.value:
                self._awaiting = "checking"
                return (APP_START,)
        elif code == PacketType.SELF_INFO.value:
            return self._read(frame)
        return ()

    def _read(self, frame: bytes) -> tuple[bytes, ...]:
        raw = frame[SELF_INFO_BYTES:]
        if (
            len(frame) < SELF_INFO_BYTES
            or len(raw) > MAX_NAME_BYTES
            or frame[4:36].hex() != self._identity
        ):
            self._end(
                "unknown" if self.write_started else "rejected", code="owner_identity_mismatch"
            )
            return ()
        value, revision = shown(raw), self._revision(raw)
        if self._name is None:
            self._end("read", value, revision)
        elif self._awaiting == "checking":
            same = raw == self._name.encode()
            self._end("verified" if same else "mismatch", value, revision)
        elif revision != self._expected:
            self._end("rejected", value, revision, "owner_changed")
        else:
            self._awaiting, self.write_started = "saving", True
            return (SET_NAME + self._name.encode(),)
        return ()


class RepeaterNameExchange(NameExchange):
    """Read the name on a repeater's console. No tested console confirms a change."""

    def __init__(self, public_key: str, *, revision_key: bytes) -> None:
        super().__init__(public_key, revision_key=revision_key)
        self._identified = False

    def start(self) -> bytes:
        return READ_KEY

    def receive(self, line: bytes, /) -> tuple[bytes, ...]:
        text = line.strip(b"\r\n").lstrip()
        if self.result is not None or not text.startswith(_VALUE):
            return ()
        raw = text.removeprefix(_VALUE)
        if self._identified:
            self._end("read", shown(raw), self._revision(raw), "owner_setting_read_only")
        elif raw.strip().lower() == self._identity.encode():
            self._identified = True
            return (READ_NAME,)
        elif len(raw.strip()) == len(self._identity):
            self._end("rejected", code="owner_identity_mismatch")
        return ()
