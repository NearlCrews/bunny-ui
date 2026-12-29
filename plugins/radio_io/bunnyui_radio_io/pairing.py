"""Pair one named Bluetooth device after a person asked for it.

The radio shows its code only after pairing has begun, so the code is asked for in between.
"""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import TYPE_CHECKING, Any, cast

from .bluez import known_device
from .errors import ErrorCode, RadioTransportError

if TYPE_CHECKING:
    from dbus_fast import Message
    from dbus_fast.aio import MessageBus
    from dbus_fast.service import ServiceInterface

AGENT_PATH = "/org/bunnyui/pairing"
SERVICE, DEVICE = "org.bluez", "org.bluez.Device1"
SEARCH_SECONDS = 20.0
# The radio ends an attempt without a code after 30 seconds. The host also needs time.
PAIR_SECONDS = 60.0
DISCONNECT_SECONDS = 10.0
_REFUSED = frozenset(
    {"org.bluez.Error.AuthenticationFailed", "org.bluez.Error.AuthenticationRejected"}
)
_LATE = frozenset(
    {"org.bluez.Error.AuthenticationCanceled", "org.bluez.Error.AuthenticationTimeout"}
)

type AskCode = Callable[[], Awaitable[int | None]]


class _Answers:
    """What happened to the code of this one attempt."""

    def __init__(self, ask: AskCode) -> None:
        self.ask = ask
        self.asked = self.given = False


def _agent(path: str, answers: _Answers) -> ServiceInterface:
    """Answer only for the picked device. Every other request is refused."""
    from dbus_fast import DBusError
    from dbus_fast.annotations import DBusObjectPath, DBusStr, DBusUInt16, DBusUInt32
    from dbus_fast.service import ServiceInterface, dbus_method

    def refuse() -> DBusError:
        return DBusError("org.bluez.Error.Rejected", "refused")

    class PairingAgent(ServiceInterface):
        def __init__(self) -> None:
            super().__init__("org.bluez.Agent1")

        @dbus_method()
        async def RequestPasskey(self, device: DBusObjectPath) -> DBusUInt32:
            if device != path or answers.asked:
                raise refuse()
            answers.asked = True
            code = await answers.ask()
            if code is None:
                raise DBusError("org.bluez.Error.Canceled", "no code")
            answers.given = True
            return code

        @dbus_method()
        def RequestAuthorization(self, device: DBusObjectPath) -> None:
            # A radio without a code. The person picked this device, which is the consent.
            if device != path:
                raise refuse()

        @dbus_method()
        def RequestPinCode(self, device: DBusObjectPath) -> DBusStr:
            raise refuse()

        @dbus_method()
        def RequestConfirmation(self, device: DBusObjectPath, passkey: DBusUInt32) -> None:
            raise refuse()

        @dbus_method()
        def AuthorizeService(self, device: DBusObjectPath, uuid: DBusStr) -> None:
            raise refuse()

        @dbus_method()
        def DisplayPasskey(
            self, device: DBusObjectPath, passkey: DBusUInt32, entered: DBusUInt16
        ) -> None:
            pass

        @dbus_method()
        def Cancel(self) -> None:
            pass

        @dbus_method()
        def Release(self) -> None:
            pass

    return PairingAgent()


async def _call(
    bus: MessageBus, path: str, interface: str, member: str, signature: str = "", *body: Any
) -> Message:
    from dbus_fast import Message

    return await bus.call(
        Message(
            destination=SERVICE,
            path=path,
            interface=interface,
            member=member,
            signature=signature,
            body=list(body),
        )
    )


def _failed(reply: Message) -> str | None:
    from dbus_fast import MessageType

    if reply.message_type == MessageType.METHOD_RETURN:
        return None
    return reply.error_name or "unknown"


async def _find(endpoint: str, seconds: float) -> None:
    """The host forgets an unpaired device soon after a search, so look for it once more."""
    from bleak import BleakScanner

    if await BleakScanner.find_device_by_address(endpoint, timeout=seconds) is None:
        raise RadioTransportError("ble_device_unavailable")


@asynccontextmanager
async def _registered(bus: MessageBus, agent: ServiceInterface) -> AsyncGenerator[None]:
    bus.export(AGENT_PATH, agent)
    manager = ("/org/bluez", "org.bluez.AgentManager1")
    try:
        # BlueZ asks this agent only about a pairing that this connection began.
        reply = await _call(bus, *manager, "RegisterAgent", "os", AGENT_PATH, "KeyboardOnly")
        if _failed(reply):
            raise RadioTransportError("ble_pairing_failed")
        yield
    finally:
        with suppress(Exception):
            await _call(bus, *manager, "UnregisterAgent", "o", AGENT_PATH)
        bus.unexport(AGENT_PATH, agent)


async def _release(bus: MessageBus, endpoint: str, path: str) -> None:
    """Pairing leaves the device connected, and the collector opens only a free one."""
    async with asyncio.timeout(DISCONNECT_SECONDS):
        await _call(bus, path, DEVICE, "Disconnect")
        while (await known_device(bus, endpoint)).properties.get("Connected") is not False:
            await asyncio.sleep(0.2)


async def _pair(bus: MessageBus, endpoint: str, path: str, ask: AskCode) -> None:
    answers = _Answers(ask)
    async with _registered(bus, _agent(path, answers)):
        try:
            async with asyncio.timeout(PAIR_SECONDS):
                error = _failed(await _call(bus, path, DEVICE, "Pair"))
        except BaseException as reason:
            # Also after a cancellation, so that the radio stops showing a code.
            with suppress(Exception):
                await _call(bus, path, DEVICE, "CancelPairing")
            if isinstance(reason, TimeoutError):
                raise RadioTransportError("ble_code_missing") from None
            raise
    if error is None or error == "org.bluez.Error.AlreadyExists":
        return
    code: ErrorCode = "ble_pairing_failed"
    if answers.given and error in _REFUSED:
        code = "ble_code_refused"
    elif (answers.asked and not answers.given) or error in _LATE:
        code = "ble_code_missing"
    elif error == "org.bluez.Error.ConnectionAttemptFailed":
        code = "ble_device_unavailable"
    raise RadioTransportError(code)


async def pair_device(endpoint: str, ask: AskCode) -> None:
    """Leave the device paired and disconnected. An already paired one stays as it is."""
    from dbus_fast import BusType
    from dbus_fast.aio import MessageBus

    bus = MessageBus(bus_type=BusType.SYSTEM)
    try:
        await bus.connect()
        try:
            device = await known_device(bus, endpoint)
        except RadioTransportError:
            await _find(endpoint, SEARCH_SECONDS)
            device = await known_device(bus, endpoint)
        if device.properties.get("Paired") is True:
            return
        if device.properties.get("Connected") is True:
            raise RadioTransportError("ble_device_in_use")
        await _pair(bus, endpoint, device.path, ask)
        await _release(bus, endpoint, device.path)
    except RadioTransportError:
        raise
    except Exception:
        # An upstream message can contain the address.
        raise RadioTransportError(cast(ErrorCode, "ble_pairing_failed")) from None
    finally:
        bus.disconnect()
