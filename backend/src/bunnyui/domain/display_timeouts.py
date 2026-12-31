"""Validation for the Meshtastic display timeout accepted by native management."""

# The firmware counts in milliseconds and stops at the largest signed 32-bit number of them.
MAX_DISPLAY_SECONDS = 2_147_483
# The protocol's own value for "always on". The tested builds shorten it to the same limit.
ALWAYS_ON = 0xFFFFFFFF


def valid_display_timeout(seconds: int) -> bool:
    """Zero asks for the firmware's default."""
    return 0 <= seconds <= MAX_DISPLAY_SECONDS or seconds == ALWAYS_ON
