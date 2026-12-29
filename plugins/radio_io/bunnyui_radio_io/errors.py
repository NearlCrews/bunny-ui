"""Finite shared radio-transport failures without backend exception text."""

from typing import Literal

ErrorCode = Literal[
    "connect_failed",
    "connect_timeout",
    "read_failed",
    "read_timeout",
    "write_failed",
    "write_timeout",
    "disconnected",
    "closed",
    "invalid_frame",
    "invalid_payload",
    "ble_device_unavailable",
    "ble_device_in_use",
    "ble_pairing_required",
    "ble_recovery_failed",
    "ble_code_refused",
    "ble_code_missing",
    "ble_pairing_failed",
    "close_timeout",
    "close_failed",
]


class RadioTransportError(Exception):
    """A finite diagnostic code without endpoint, packet, or backend exception text."""

    def __init__(self, code: ErrorCode) -> None:
        self.code = code
        super().__init__(code)


# Protocol-neutral name; the original adapter export remains the same exception.
TransportError = RadioTransportError
