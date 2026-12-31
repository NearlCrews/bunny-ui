"""Read the name of a repeater that the connected companion reaches over the mesh.

The companion signs in without a password, so the repeater decides what the companion may do.
It then asks for the repeater's public information. Both replies come back encrypted for the
companion alone. A change would need the repeater's console, whose replies arrive as ordinary
messages in the companion's inbox. An app can read that inbox first, so this only reads.
"""

from typing import Literal

from meshcore.packets import PacketType

from bunnyui_meshcore.local_name import NameExchange, shown
from bunnyui_meshcore.session import expected_identity

SIGN_IN, REQUEST = b"\x1a", b"\x32"
_PUBLIC_INFORMATION = b"\x07"
# The first level of the repeater's requests that includes its public information.
_LEVEL = 2
_NOT_FOUND = 2


class RemoteNameExchange(NameExchange):
    def __init__(self, target_key: str, *, revision_key: bytes) -> None:
        super().__init__(target_key, revision_key=revision_key)
        self._key = bytes.fromhex(expected_identity(target_key))
        self._awaiting: Literal["sent", "session", "accepted", "answer"] = "sent"
        self._tag = b""

    def start(self) -> bytes:
        return SIGN_IN + self._key

    def receive(self, frame: bytes, /) -> tuple[bytes, ...]:
        if self.result is not None or not frame:
            return ()
        code, waiting = frame[0], self._awaiting
        if waiting in ("sent", "accepted"):
            if code == PacketType.ERROR.value:
                unknown = frame[1:2] == bytes([_NOT_FOUND])
                self._end("rejected", code="owner_remote_unknown" if unknown else "radio_refused")
            elif code == PacketType.MSG_SENT.value and len(frame) >= 6:
                self._tag = frame[2:6]
                self._awaiting = "session" if waiting == "sent" else "answer"
        elif waiting == "session" and frame[2:8] == self._key[:6]:
            if code == PacketType.LOGIN_FAILED.value:
                self._end("rejected", code="owner_remote_unauthorized")
            elif code == PacketType.LOGIN_SUCCESS.value:
                if len(frame) < 14 or frame[13] < _LEVEL:
                    self._end("rejected", code="owner_remote_unsupported")
                else:
                    self._awaiting = "accepted"
                    return (REQUEST + self._key + _PUBLIC_INFORMATION,)
        elif (
            waiting == "answer"
            and code == PacketType.BINARY_RESPONSE.value
            and frame[2:6] == self._tag
        ):
            # The firmware, the name, and a note for people. BunnyUI keeps only the name.
            parts = frame[6:].rstrip(b"\0").split(b"\n", 2)
            if len(parts) < 2:
                self._end("rejected", code="owner_remote_unsupported")
            else:
                raw = parts[1]
                self._end("read", shown(raw), self._revision(raw), "owner_setting_read_only")
        return ()
