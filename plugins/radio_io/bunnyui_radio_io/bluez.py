"""Cached, paired BlueZ access with explicit host-reserved recovery authority."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, cast

from .errors import RadioTransportError

if TYPE_CHECKING:
    from dbus_fast.aio import MessageBus


class NotifyingBleClient(Protocol):
    """The operations that every radio protocol needs from one paired device."""

    @property
    def is_connected(self) -> bool: ...

    async def connect(self) -> None: ...

    async def disconnect(self) -> None: ...

    async def start_notify(
        self, characteristic: str, callback: Callable[[object, bytearray], None]
    ) -> None: ...

    async def write_gatt_char(
        self, characteristic: str, data: bytes, *, response: bool
    ) -> None: ...


class BleClient(NotifyingBleClient, Protocol):
    """A client that can also read a value, for a radio that queues its records."""

    async def read_gatt_char(self, characteristic: str) -> bytearray: ...


@dataclass(frozen=True)
class _BluezDevice:
    owner: str | None  # Unique bus name of the daemon that described the device.
    path: str
    properties: dict[str, object]


async def known_device(
    bus: MessageBus, endpoint: str, *, allow_autostart: bool = True
) -> _BluezDevice:
    """Read one known device without StartDiscovery or Pair."""
    from dbus_fast import Message, MessageFlag, MessageType, Variant

    reply = await bus.call(
        Message(
            destination="org.bluez",
            path="/",
            interface="org.freedesktop.DBus.ObjectManager",
            member="GetManagedObjects",
            flags=MessageFlag.NONE if allow_autostart else MessageFlag.NO_AUTOSTART,
        )
    )
    if reply.message_type != MessageType.METHOD_RETURN or not reply.body:
        raise RadioTransportError("ble_device_unavailable")
    objects = cast(dict[str, dict[str, dict[str, Variant]]], reply.body[0])
    matches: list[str] = []
    for path, interfaces in objects.items():
        address = interfaces.get("org.bluez.Device1", {}).get("Address")
        if address is not None and str(address.value).casefold() == endpoint.casefold():
            matches.append(path)
    if len(matches) != 1:
        raise RadioTransportError("ble_device_unavailable")
    (path,) = matches
    device = objects[path]["org.bluez.Device1"]
    return _BluezDevice(reply.sender, path, {name: value.value for name, value in device.items()})


async def recover_device(
    bus: MessageBus, device: _BluezDevice, endpoint: str, allowed: Callable[[], bool]
) -> _BluezDevice:
    """Disconnect one paired, host-reserved device once, then confirm it is free.

    Permission is the operator's statement that no other program uses this device.
    BlueZ cannot identify a connection's user, so nothing here proves ownership.
    """
    from dbus_fast import Message, MessageType

    if device.owner is None or not device.owner.startswith(":"):
        raise RadioTransportError("ble_recovery_failed")
    request = Message(
        destination=device.owner,
        path=device.path,
        interface="org.bluez.Device1",
        member="Disconnect",
    )
    # Permission can expire. Do not await anything between this check and the call.
    if not allowed():
        raise RadioTransportError("ble_device_in_use")
    try:
        reply = await bus.call(request)
        if (
            reply.message_type != MessageType.METHOD_RETURN
            and reply.error_name != "org.bluez.Error.NotConnected"
        ):
            raise RadioTransportError("ble_recovery_failed")
        # A reply alone is not proof. Never start a replacement daemon to ask again.
        confirmed = await known_device(bus, endpoint, allow_autostart=False)
    except Exception:
        raise RadioTransportError("ble_recovery_failed") from None
    if (
        confirmed.owner != device.owner
        or confirmed.path != device.path
        or confirmed.properties.get("Paired") is not True
        or confirmed.properties.get("Connected") is not False
    ):
        raise RadioTransportError("ble_recovery_failed")
    return confirmed


async def ble_client(
    endpoint: str,
    disconnected: Callable[[object], None],
    *,
    recovery_allowed: Callable[[], bool] | None = None,
) -> BleClient:
    from bleak import BleakClient
    from bleak.backends.device import BLEDevice
    from dbus_fast import BusType
    from dbus_fast.aio import MessageBus

    bus = MessageBus(bus_type=BusType.SYSTEM)
    try:
        await bus.connect()
        device = await known_device(bus, endpoint)
        if (
            recovery_allowed is not None
            and device.properties.get("Connected") is True
            and device.properties.get("Paired") is True
        ):
            device = await recover_device(bus, device, endpoint, recovery_allowed)
    finally:
        bus.disconnect()
    connected = device.properties.get("Connected")
    if connected is True:
        # BlueZ does not report which program uses a connection, so one left by a
        # killed collector looks like anyone else's. Leave a shared device alone.
        raise RadioTransportError("ble_device_in_use")
    if connected is not False:
        raise RadioTransportError("ble_device_unavailable")
    if device.properties.get("Paired") is not True:
        raise RadioTransportError("ble_pairing_required")
    # Another program can still connect after this check. Reserving the device is a
    # deployment requirement, not something this check can enforce.
    # BLEDevice prevents Bleak's address-string discovery fallback.
    details = {"path": device.path, "props": device.properties}
    return cast(
        BleClient,
        BleakClient(
            BLEDevice(endpoint, None, details), disconnected_callback=disconnected, pair=False
        ),
    )
