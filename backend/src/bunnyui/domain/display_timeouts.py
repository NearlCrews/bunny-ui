"""Validation for the Meshtastic display timeout accepted by native management."""

# The firmware counts in milliseconds and stops at the largest signed 32-bit number of them.
MAX_DISPLAY_SECONDS = 2_147_483
# The protocol's own value for "always on". The tested builds shorten it to the same limit.
ALWAYS_ON = 0xFFFFFFFF


def same_display_timeout(wanted: int, reported: int) -> bool:
    """Whether the radio keeps the chosen value, which it can have shortened."""
    return reported == wanted or (wanted == ALWAYS_ON and reported == MAX_DISPLAY_SECONDS)


def valid_display_timeout(seconds: int) -> bool:
    """Zero asks for the firmware's default."""
    return 0 <= seconds <= MAX_DISPLAY_SECONDS or seconds == ALWAYS_ON
