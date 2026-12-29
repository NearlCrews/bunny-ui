"""One application-port rule for packets from radios and from MQTT."""

from bunnyui_meshtastic.generated.meshtastic import portnums_pb2

# The schema reserves this range for private applications and names only a few of its ports.
PRIVATE_PORTS = range(256, 512)
_KNOWN_PORTS = frozenset(int(port) for port in portnums_pb2.PortNum.values())


def admissible_port(port: int) -> bool:
    """Accept every named port and the private range. Port zero means no port was set."""
    return port != portnums_pb2.UNKNOWN_APP and (port in _KNOWN_PORTS or port in PRIVATE_PORTS)
