"""Finite client-proxy configuration, with no broker or radio I/O."""

from dataclasses import dataclass, field
from urllib.parse import urlsplit

from bunnyui.domain.sources import MqttSettings, SourceError


def broker_authority(value: str, *, tls: bool) -> tuple[str, int]:
    """Accept a host or host:port, never a URL carrying credentials or a path."""
    try:
        parsed = urlsplit("//" + value)
        host = parsed.hostname
        port = parsed.port if parsed.port is not None else (8883 if tls else 1883)
        if (
            not value
            or len(value) > 260
            or host is None
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError
        MqttSettings("Proxy", "proxy", host, ("proxy/+",), port, tls, not tls)
    except ValueError:
        raise SourceError("invalid_proxy_broker") from None
    return host.lower(), port


@dataclass(frozen=True)
class FirmwareMqtt:
    """Only the owning connector retains the firmware's account, in memory."""

    enabled: bool
    encryption: bool
    proxy: bool
    tls: bool
    address: str = field(repr=False)
    root: str = field(repr=False)
    username: str = field(repr=False)
    password: str = field(repr=False)
