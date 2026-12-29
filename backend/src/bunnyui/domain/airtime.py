"""Estimate how long one packet occupies the channel.

The formula is the one that Semtech publishes for LoRa. The result is an estimate for a
budget: it covers the packet that a radio sends and the reply that the packet asks for. It
does not cover the copies that other nodes repeat.
"""

import math
from dataclasses import dataclass

from bunnyui.domain.command_routing import Operation

PREAMBLE_SYMBOLS = 16
# The packet header that Meshtastic sends before the encrypted payload.
HEADER_BYTES = 16
MAX_PACKET_BYTES = 255


@dataclass(frozen=True)
class Modem:
    spreading_factor: int
    bandwidth_hz: int
    # The coding rate is 4 divided by this number.
    coding_denominator: int


# The names are those that the radio session derives from the modem preset.
PRESETS: dict[str, Modem] = {
    "ShortTurbo": Modem(7, 500_000, 5),
    "ShortFast": Modem(7, 250_000, 5),
    "ShortSlow": Modem(8, 250_000, 5),
    "MediumFast": Modem(9, 250_000, 5),
    "MediumSlow": Modem(10, 250_000, 5),
    "LongTurbo": Modem(11, 500_000, 8),
    "LongFast": Modem(11, 250_000, 5),
    "LongMod": Modem(11, 125_000, 8),
    "LongSlow": Modem(12, 125_000, 8),
}
# A custom or newer preset can be slower than any known one, so it is charged as the slowest
# preset that Meshtastic ever defined. The budget then permits less, never more.
SLOWEST = Modem(12, 62_500, 8)

# Encoded payload sizes: what the radio sends, and a large ordinary reply.
_REQUEST_BYTES: dict[Operation, tuple[int, int]] = {
    Operation.TRACEROUTE: (12, 90),
    Operation.REQUEST_NODE_INFO: (12, 110),
    Operation.REQUEST_POSITION: (12, 60),
    Operation.REQUEST_TELEMETRY: (16, 50),
    Operation.REQUEST_NEIGHBOR_INFO: (12, 160),
}
# The port, the reply reference, and the tapback flag around the text.
_MESSAGE_OVERHEAD = 12


def packet_airtime_ms(payload_bytes: int, modem: Modem) -> int:
    size = min(HEADER_BYTES + payload_bytes, MAX_PACKET_BYTES)
    factor = modem.spreading_factor
    symbol_ms = (1 << factor) * 1000 / modem.bandwidth_hz
    # Radios enable this correction when one symbol takes longer than 16 milliseconds.
    correction = 2 if symbol_ms > 16 else 0
    bits = 8 * size - 4 * factor + 28 + 16
    symbols = 8 + max(
        math.ceil(bits / (4 * (factor - correction))) * modem.coding_denominator,
        0,
    )
    return math.ceil((PREAMBLE_SYMBOLS + 4.25 + symbols) * symbol_ms)


def operation_airtime_ms(operation: Operation, preset: str | None, text_bytes: int = 0) -> int:
    """Estimate one operation, including the reply that a request asks for."""
    modem = PRESETS.get(preset or "", SLOWEST)
    sizes = _REQUEST_BYTES.get(operation)
    if sizes is None:
        return packet_airtime_ms(_MESSAGE_OVERHEAD + text_bytes, modem)
    return sum(packet_airtime_ms(size, modem) for size in sizes)
