"""The Meshtastic modem presets that native management can name and offer."""

# The value for a radio with its own bandwidth and spreading factor. It is no preset number.
CUSTOM = -1
# From this number on, a preset belongs to one region, and a change can change the region too.
REGIONAL = 10
PRESETS = {
    CUSTOM: "Custom radio settings",
    0: "Long Fast",
    1: "Long Slow",
    2: "Very Long Slow",
    3: "Medium Slow",
    4: "Medium Fast",
    5: "Short Slow",
    6: "Short Fast",
    7: "Long Moderate",
    8: "Short Turbo",
    9: "Long Turbo",
    10: "Lite Fast",
    11: "Lite Slow",
    12: "Narrow Fast",
    13: "Narrow Slow",
}
# From the longest range to the fastest. Some regions do not allow the turbo presets, and the
# firmware marks the two slowest ones as deprecated.
OFFERED = (7, 0, 3, 4, 5, 6)


def preset_name(value: int) -> str:
    return PRESETS.get(value, f"Preset {value}")
