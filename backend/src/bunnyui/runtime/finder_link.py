"""The app's side of the private socket to the finder."""

import json
import socket
from contextlib import suppress
from pathlib import Path
from typing import Any, cast

from bunnyui.domain.radio_settings import RadioTransport
from bunnyui.domain.radio_setup import (
    MAX_FOUND,
    SEARCH_STATES,
    USB_PORT_NAME,
    FoundRadio,
    RadioSearch,
    display_name,
)
from bunnyui.domain.sources import SourceError, node_number

MAX_REQUEST_BYTES = 256
MAX_ANSWER_BYTES = 65_536
SEARCH_LIMIT_SECONDS = 20.0
_ANSWER_SECONDS = SEARCH_LIMIT_SECONDS + 5


def finder_path(directory: Path) -> Path:
    return directory / "finder.sock"


def _ask(directory: Path, way: str, seconds: float) -> dict[str, Any]:
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(seconds)
        connection.connect(str(finder_path(directory)))
        connection.sendall(json.dumps({"search": way}).encode() + b"\n")
        answer = bytearray()
        while not answer.endswith(b"\n"):
            part = connection.recv(8192)
            if not part or len(answer) + len(part) > MAX_ANSWER_BYTES:
                raise ValueError("incomplete answer")
            answer += part
    value: object = json.loads(answer)
    if not isinstance(value, dict):
        raise ValueError("unknown answer")
    return cast(dict[str, Any], value)


def ping(directory: Path) -> bool:
    try:
        return _ask(directory, "none", 3)["state"] == "ready"
    except OSError, ValueError, KeyError:
        return False


def _number(value: object, low: int, high: int) -> int | None:
    return value if type(value) is int and low <= value <= high else None


def _radio(way: RadioTransport, value: dict[str, Any]) -> FoundRadio:
    """Check everything again. The names come from devices that anyone can bring near."""
    ending, node_id = value.get("serial_ending"), value.get("node_id")
    if ending is not None and not (
        isinstance(ending, str) and len(ending) <= 4 and ending.isascii() and ending.isalnum()
    ):
        raise ValueError("unknown serial number")
    if node_id is not None:
        node_number(node_id)
    port_name = value.get("port_name")
    if port_name is not None and not USB_PORT_NAME.fullmatch(port_name):
        raise ValueError("unknown port")
    radio = FoundRadio(
        way,
        value["endpoint"],
        display_name(value["name"]) or "Radio",
        port=value["port"],
        serial_ending=ending,
        port_name=port_name,
        node_id=node_id,
        signal=_number(value.get("signal"), -200, 50),
    )
    # The address has the rules of a saved source, or it is refused.
    _ = radio.address
    return radio


def _radios(way: RadioTransport, values: object) -> tuple[FoundRadio, ...]:
    """Leave out what cannot be used, so that one strange device does not hide the others."""
    if not isinstance(values, list):
        raise ValueError("unknown answer")
    radios: list[FoundRadio] = []
    for value in cast(list[Any], values)[:MAX_FOUND]:
        with suppress(ValueError, KeyError, TypeError, AttributeError, SourceError):
            radios.append(_radio(way, value))
    return tuple(radios)


class SocketFinder:
    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def search(self, transport: RadioTransport) -> RadioSearch:
        try:
            answer = _ask(self._directory, transport, _ANSWER_SECONDS)
            if answer["state"] not in SEARCH_STATES:
                raise ValueError("unknown state")
            radios = _radios(transport, answer["radios"])
        except OSError, ValueError, KeyError, TypeError:
            return RadioSearch(transport, "unavailable")
        return RadioSearch(transport, answer["state"], radios)
