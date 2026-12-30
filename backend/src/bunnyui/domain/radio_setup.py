"""Adding a radio in steps: what a search finds, and the check of the one picked radio."""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from bunnyui.domain.radio_settings import RadioTransport, validate_radio_endpoint
from bunnyui.domain.sources import SourceError

USB_PORT_NAME = re.compile(r"tty(?:ACM|USB)[0-9]{1,3}")
CHECK_PERIOD = timedelta(minutes=5)
CHECK_RETENTION = timedelta(days=1)
# The states in which a process of the connectors works on the check.
OPEN_STATES = ("opening", "code_needed", "pairing", "reading")
UNFINISHED_STATES = ("queued", *OPEN_STATES)
FAILURES = frozenset(
    {
        "radio_unavailable",
        "radio_not_allowed",
        "radio_in_use",
        "radio_no_answer",
        "radio_already_connected",
        "unsupported_firmware",
        "bluetooth_code_wrong",
        "bluetooth_code_late",
        "bluetooth_pairing_failed",
        "check_failed",
        "check_expired",
    }
)
MAX_FOUND = 32
MAX_NAME = 60
DEFAULT_NETWORK = "My mesh"
SEARCH_STATES = frozenset({"ready", "not_set_up", "unavailable"})
SEARCHABLE: tuple[RadioTransport, ...] = ("serial", "ble", "tcp")
# Bluetooth can take minutes the first time. The other ways answer soon or not at all.
HANDSHAKE_SECONDS: dict[RadioTransport, float] = {"serial": 90, "tcp": 90, "ble": 300}

# The Meshtastic project publishes this server, name, and password for everyone.
PUBLIC_SERVER = "mqtt.meshtastic.org"
PUBLIC_USERNAME, PUBLIC_PASSWORD = "meshdev", "large4cats"
PUBLIC_CHANNEL = "LongFast"
MAX_TOPIC_ROOT_BYTES = 31
# The key that every radio has for its first channel, in the short form of the firmware.
PUBLIC_CHANNEL_KEY = "AQ=="
# The names that the firmware uses in a topic, without amateur radio bands.
REGIONS = (
    "US",
    "EU_868",
    "EU_433",
    "ANZ",
    "ANZ_433",
    "BR_902",
    "CN",
    "IN",
    "JP",
    "KR",
    "KZ_433",
    "KZ_863",
    "LORA_24",
    "MY_433",
    "MY_919",
    "NP_865",
    "NZ_865",
    "PH_433",
    "PH_868",
    "PH_915",
    "RU",
    "SG_923",
    "TH",
    "TW",
    "UA_433",
    "UA_868",
)


def display_name(value: object) -> str:
    """Make a name that another device chose safe to store and to show."""
    if not isinstance(value, str):
        return ""
    # Controls, surrogates, and separators. Joiners inside emoji stay.
    visible = "".join(
        " " if unicodedata.category(character) in {"Cc", "Cs", "Zl", "Zp"} else character
        for character in value[: 4 * MAX_NAME]
    )
    return " ".join(visible.split())[:MAX_NAME].strip()


def pairing_code(value: str) -> str:
    # Some screens show the code in two groups, and people type it that way.
    code = "".join(value.split())
    if re.fullmatch(r"[0-9]{6}", code) is None:
        raise SourceError("invalid_bluetooth_code")
    return code


def public_topics(region: str, area: str | None = None) -> tuple[str, ...]:
    """Name the default channel of a region or of one area in it, and of the places below."""
    if region not in REGIONS:
        raise SourceError("invalid_region")
    root = f"msh/{region}"
    if area is not None:
        root = f"{root}/{area}"
        levels = area.split("/")
        # The rules of the firmware for the first part of a topic.
        if (
            not all(levels)
            or levels[-1] == "2"
            or not area.isprintable()
            or any(character in "+#" or character.isspace() for character in area)
            or len(root.encode()) > MAX_TOPIC_ROOT_BYTES
        ):
            raise SourceError("invalid_area")
    return tuple(f"{place}/2/e/{PUBLIC_CHANNEL}/#" for place in (root, f"{root}/+"))


@dataclass(frozen=True)
class RadioAddress:
    """Where one radio answers. The port and the speed matter only for some ways."""

    transport: RadioTransport
    endpoint: str
    port: int = 4403
    baudrate: int = 115200

    def __post_init__(self) -> None:
        validate_radio_endpoint(
            self.transport, self.endpoint, port=self.port, baudrate=self.baudrate
        )

    @property
    def key(self) -> str:
        """Compare addresses as saved sources are compared, so without case where it is free."""
        if self.transport == "ble":
            return self.endpoint.upper()
        if self.transport == "tcp":
            return f"{self.endpoint.lower()}:{self.port}"
        return self.endpoint


@dataclass(frozen=True)
class RadioInUse:
    """The radio of an enabled source."""

    source_id: str
    # A node ID, or the public key of a MeshCore radio.
    identity: str
    address: RadioAddress


@dataclass(frozen=True)
class SavedRadio(RadioInUse):
    """The radio of any source, with the name that a person gave it."""

    name: str
    enabled: bool


@dataclass(frozen=True)
class FoundRadio:
    """What a radio says about itself before BunnyUI opens it. All of it is unproven."""

    transport: RadioTransport
    endpoint: str
    name: str
    port: int = 4403
    # The end of a number that only this board has. The whole number stays private.
    serial_ending: str | None = None
    # The present name of its USB port, such as ttyACM0. It can change with each plug.
    port_name: str | None = None
    node_id: str | None = None
    signal: int | None = None
    # The source that already uses this radio, as far as its address or ID shows.
    source_id: str | None = None
    # The name of that source. Without a source ID, it is a source that is turned off.
    source_name: str | None = None

    @property
    def address(self) -> RadioAddress:
        return RadioAddress(self.transport, self.endpoint, self.port)

    def known_from(self, saved: Iterable[SavedRadio]) -> FoundRadio:
        """Add the source that uses this radio, or the one that is turned off."""
        key = self.address.key
        used: list[SavedRadio] = []
        off: list[SavedRadio] = []
        for radio in saved:
            same_id = self.node_id is not None and radio.identity == self.node_id
            same_address = radio.address.transport == self.transport and radio.address.key == key
            if radio.enabled and (same_id or same_address):
                # The radio at this very address says more than an announced ID.
                used.insert(0 if same_address else len(used), radio)
            elif same_id or (same_address and self._address_is_its_own):
                off.append(radio)
        if used:
            return replace(self, source_id=used[0].source_id, source_name=used[0].name)
        # Two names for one radio would be a guess.
        return replace(self, source_name=off[0].name) if len(off) == 1 else self

    @property
    def _address_is_its_own(self) -> bool:
        """Say whether no other radio can have this address later."""
        return self.transport == "ble" or self.serial_ending is not None


@dataclass(frozen=True)
class RadioSearch:
    transport: RadioTransport
    state: str
    radios: tuple[FoundRadio, ...] = ()


@dataclass(frozen=True)
class RadioCheck:
    id: str
    state: str
    address: RadioAddress
    created_at: datetime
    expires_at: datetime
    code: str | None = None
    node_id: str | None = None
    name: str | None = None
    firmware: str | None = None
    # The new source, or the one that already uses this radio.
    source_id: str | None = None
    # The mesh of the source that a found radio had before.
    network_id: str | None = None


@dataclass(frozen=True)
class RadioFacts:
    """What the opened radio reported about itself."""

    node_id: str
    name: str
    firmware: str


@dataclass(frozen=True)
class RadioConnection:
    source_id: str
    revision: int
    network_id: str


def internet_step_key(request_key: str, step: str) -> str:
    """Keep the work keys of internet connections saved by earlier releases."""
    return uuid5(NAMESPACE_URL, f"{request_key}:{step}").hex
