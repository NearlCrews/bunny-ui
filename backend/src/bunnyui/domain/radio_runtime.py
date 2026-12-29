"""Exclusive radio ownership, independent of protocols, processes, and storage."""

from dataclasses import dataclass

from bunnyui.domain.radio_settings import RadioTransport


def ble_endpoint_lock_key(endpoint: str) -> str:
    """Case-normalized lock key for one Bluetooth radio endpoint."""
    return "ble:" + endpoint.upper()


def tcp_endpoint_lock_key(host: str, port: int) -> str:
    """Lock key for one gateway port.

    Host names are compared without case, as saved sources are. They are never
    resolved, so two names for one address remain distinct.
    """
    return f"tcp:{host.lower()}:{port}"


@dataclass(frozen=True)
class RadioBinding:
    """The physical radio and endpoint that one source process must own alone."""

    identity: str
    transport: RadioTransport
    endpoint: str
    # Only a TCP endpoint uses its port.
    port: int

    @property
    def lock_keys(self) -> tuple[str, ...]:
        """Name every lock that fences this radio, whichever protocol it speaks.

        The shared serial opener locks the device itself, so a serial path needs no key.
        """
        if self.transport == "ble":
            return (self.identity, ble_endpoint_lock_key(self.endpoint))
        if self.transport == "tcp":
            return (self.identity, tcp_endpoint_lock_key(self.endpoint, self.port))
        return (self.identity,)
