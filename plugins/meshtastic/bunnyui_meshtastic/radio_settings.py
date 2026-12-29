"""One local key for the LoRa settings of a radio, so that a change without a name is noticed."""

import hashlib
import json

from bunnyui_meshtastic.generated.meshtastic import config_pb2

_LORA = config_pb2.Config.LoRaConfig
# The coding rate of each preset in firmware 2.8. All other presets use 5.
_PRESET_RATES = {
    _LORA.LONG_SLOW: 8,
    _LORA.LONG_MODERATE: 8,
    _LORA.LONG_TURBO: 8,
    _LORA.NARROW_FAST: 6,
    _LORA.NARROW_SLOW: 6,
    _LORA.TINY_SLOW: 6,
}


def settings_key(
    lora: config_pb2.Config.LoRaConfig, primary_channel: str | None, default_channel: str | None
) -> str | None:
    """Return equal keys only for settings that hear and reach other radios in the same way.

    These fields count:
    - region, frequency slot, override, and offset: the frequency
    - preset, or bandwidth, spreading factor, and coding rate: the sensitivity and the airtime
    - transmit power and whether the radio transmits: how other radios hear this one
    - receiver gain and amplifier: how this radio hears others
    - ignored nodes and ignored MQTT copies: which of the received packets it reports

    The hop limit, the duty cycle, the fan, and the consent to MQTT change no link. Values that
    the firmware ignores or replaces do not count either. The key is None while the frequency
    follows from the name of a primary channel that the radio did not report.
    """
    if lora.override_frequency:
        frequency = ["override", lora.override_frequency]
    elif lora.channel_num:
        frequency = ["slot", lora.channel_num]
    elif primary_channel is not None:
        frequency = ["name", primary_channel or default_channel or ""]
    else:
        return None
    rate = lora.coding_rate
    if lora.use_preset:
        own = _PRESET_RATES.get(lora.modem_preset, 5)
        # Only a higher rate replaces the one of the preset.
        modem = ["preset", lora.modem_preset, rate if own < rate <= 8 else own]
    else:
        spread = lora.spread_factor
        modem = [
            "manual",
            lora.bandwidth,
            spread if 5 <= spread <= 12 else 11,
            rate if 4 <= rate <= 8 else 5,
        ]
    parts = [
        lora.region,
        frequency,
        lora.frequency_offset,
        modem,
        lora.tx_enabled,
        lora.tx_power,
        lora.sx126x_rx_boosted_gain,
        lora.fem_lna_mode,
        sorted(set(lora.ignore_incoming)),
        lora.ignore_mqtt,
    ]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()
