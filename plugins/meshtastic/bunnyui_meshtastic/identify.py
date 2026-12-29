"""Read who a radio is, for a radio whose ID nobody knows yet."""

import re
from dataclasses import dataclass

from google.protobuf.message import DecodeError

from bunnyui_meshtastic.generated.meshtastic import mesh_pb2
from bunnyui_meshtastic.session import MAX_FRAME, supported_firmware

# The firmware answers this value without its list of other nodes.
ONLY_CONFIGURATION = 69420
# Nobody, and everybody.
NO_RADIO = frozenset({0, 0xFFFFFFFF})
# A radio sends its identity first. Logs and packets can come between.
MAX_FRAMES = 2_000


class IdentityError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class RadioIdentity:
    node_id: str
    name: str
    firmware: str


class IdentityReader:
    """Collect the ID, the own name, and the firmware version from the first answers."""

    def __init__(self) -> None:
        self._number: int | None = None
        self._name = ""
        self._frames = 0

    @staticmethod
    def request() -> bytes:
        """Ask the radio for its configuration. Nothing is transmitted over the mesh."""
        return mesh_pb2.ToRadio(want_config_id=ONLY_CONFIGURATION).SerializeToString()

    @staticmethod
    def goodbye() -> bytes:
        return mesh_pb2.ToRadio(disconnect=True).SerializeToString()

    def read(self, payload: bytes) -> RadioIdentity | None:
        self._frames += 1
        if self._frames > MAX_FRAMES or len(payload) > MAX_FRAME:
            raise IdentityError("radio_no_answer")
        try:
            frame = mesh_pb2.FromRadio.FromString(payload)
        except DecodeError:
            return None
        variant = frame.WhichOneof("payload_variant")
        if variant == "my_info":
            number = frame.my_info.my_node_num
            if number in NO_RADIO:
                raise IdentityError("radio_no_answer")
            self._number, self._name = number, ""
        elif variant == "node_info" and frame.node_info.num == self._number:
            user = frame.node_info.user
            self._name = user.long_name or user.short_name
        elif variant == "metadata" and self._number is not None:
            version = frame.metadata.firmware_version
            if not supported_firmware(version):
                raise IdentityError("unsupported_firmware")
            return RadioIdentity(f"!{self._number:08x}", self._name, version)
        return None


def advertised_id(value: str | None) -> str | None:
    """Accept a radio ID from an announcement, in the one form that is stored."""
    if value is None or re.fullmatch(r"![0-9a-fA-F]{8}", value) is None:
        return None
    if int(value[1:], 16) in NO_RADIO:
        return None
    return value.lower()
