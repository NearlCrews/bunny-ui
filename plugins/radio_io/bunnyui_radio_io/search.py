"""Name Bluetooth devices that advertise one service. Nothing is connected or paired."""

from dataclasses import dataclass


@dataclass(frozen=True)
class SeenDevice:
    address: str
    name: str
    signal: int


async def search_bluetooth(service: str, seconds: float) -> tuple[SeenDevice, ...]:
    from bleak import BleakScanner

    seen = await BleakScanner.discover(seconds, return_adv=True, service_uuids=[service])
    return tuple(
        SeenDevice(
            device.address, advertisement.local_name or device.name or "", advertisement.rssi
        )
        for device, advertisement in seen.values()
        # The host also returns what it knew before, whatever it advertises.
        if service in advertisement.service_uuids
    )
