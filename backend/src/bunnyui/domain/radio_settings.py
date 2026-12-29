"""Connection bounds shared by every direct radio, without any protocol identity."""

import ipaddress
import math
import re
import unicodedata
from typing import Literal

from bunnyui.domain.sources import SourceError, identifier

RadioTransport = Literal["serial", "tcp", "ble"]

# Controls, surrogates, and line or paragraph separators. Joiners inside emoji stay valid.
_UNPRINTABLE_CATEGORIES = frozenset({"Cc", "Cs", "Zl", "Zp"})


def _unprintable(value: str) -> bool:
    return any(unicodedata.category(character) in _UNPRINTABLE_CATEGORIES for character in value)


def _whole_number(value: object) -> bool:
    """Exclude booleans, which Python otherwise accepts as the integers 0 and 1."""
    return isinstance(value, int) and not isinstance(value, bool)


def validate_radio_label(name: str, network_id: str) -> None:
    # The raw length is bounded, because the name is stored without being stripped.
    if not 1 <= len(name) <= 120 or not name.strip() or _unprintable(name):
        raise SourceError("invalid_source_name")
    identifier(network_id)


def _is_device_path(endpoint: str) -> bool:
    """Accept an unambiguous path below /dev, including persistent aliases.

    Only the text is checked. Opening a device is left to its collector.
    """
    return endpoint.startswith("/dev/") and all(
        component not in {"", ".", ".."} for component in endpoint.split("/")[2:]
    )


def validate_radio_endpoint(
    transport: RadioTransport, endpoint: str, *, port: int, baudrate: int
) -> None:
    """Check one explicit endpoint. The port and baud rate are checked for every transport."""
    if transport not in {"serial", "tcp", "ble"}:
        raise SourceError("invalid_transport")
    if (
        not 1 <= len(endpoint) <= 253
        or any(c.isspace() for c in endpoint)
        or _unprintable(endpoint)
    ):
        raise SourceError("invalid_radio_endpoint")
    if transport == "serial":
        if not _is_device_path(endpoint):
            raise SourceError("invalid_radio_endpoint")
    elif transport == "ble":
        if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", endpoint):
            raise SourceError("invalid_radio_endpoint")
    else:
        try:
            ipaddress.ip_address(endpoint)
        except ValueError:
            if not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?", endpoint):
                raise SourceError("invalid_radio_endpoint") from None
    if not _whole_number(port) or not 1 <= port <= 65535:
        raise SourceError("invalid_radio_endpoint")
    if not _whole_number(baudrate) or baudrate not in {9600, 38400, 57600, 115200}:
        raise SourceError("invalid_radio_endpoint")


def validate_radio_limits(
    *,
    ingress_per_second: int,
    operation_timeout_seconds: float,
    handshake_timeout_seconds: float,
) -> None:
    if not _whole_number(ingress_per_second) or not 1 <= ingress_per_second <= 1000:
        raise SourceError("invalid_ingress_limit")
    for value, low, high in (
        (operation_timeout_seconds, 2, 60),
        (handshake_timeout_seconds, 15, 300),
    ):
        if isinstance(value, bool) or not math.isfinite(value) or not low <= value <= high:
            raise SourceError("invalid_radio_timeout")
    if handshake_timeout_seconds < operation_timeout_seconds:
        raise SourceError("invalid_radio_timeout")
