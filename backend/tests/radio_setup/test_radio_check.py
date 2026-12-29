"""One picked radio is opened, read, and closed. Every radio here is fictional."""

import asyncio
import fcntl
import os
import tty
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.domain.radio_runtime import ble_endpoint_lock_key, tcp_endpoint_lock_key
from bunnyui.domain.radio_setup import (
    CHECK_PERIOD,
    RadioAddress,
    RadioCheck,
    RadioFacts,
    RadioInUse,
)
from bunnyui.domain.secrets import SealedSecret, SecretBinding, SecretError
from bunnyui.runtime import device_access, radio_check
from bunnyui.runtime.config import Config
from bunnyui.runtime.radio_check import OPERATION_SECONDS, RadioCheckRun, follow_check
from bunnyui.runtime.source_supervisor import source_process_lock
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2
from bunnyui_meshtastic.identify import IdentityError, IdentityReader, advertised_id
from bunnyui_meshtastic_direct.framing import FrameDecoder, frame
from bunnyui_meshtastic_direct.transport import LinkSettings
from bunnyui_radio_io.errors import ErrorCode, RadioTransportError
from direct.fake_gateway import LOCAL, FakeGateway
from sqlalchemy.engine import URL

CHECK = "fictional-check"
OWNER = "fictional-owner"
PORT = "usb-Fictional_Board_0001-if00"
OTHER_PORT = "usb-Fictional_Board_0002-if00"
BY_ID = "/dev/serial/by-id/"
BLUETOOTH = "02:00:00:00:00:01"
IDENTITY = f"!{LOCAL:08x}"


class Runtime:
    """What the connectors keep in the database, in memory."""

    def __init__(self, *used: RadioInUse) -> None:
        self.used = used
        self.states: list[str] = []
        self.facts: RadioFacts | None = None
        self.failure: tuple[str, str | None] | None = None
        self.code: SealedSecret | None = None
        self.present = True

    def advance(self, check_id: str, owner: str, state: str) -> bool:
        assert (check_id, owner) == (CHECK, OWNER)
        if self.present:
            self.states.append(state)
        return self.present

    def waiting(self, check_id: str, owner: str) -> bool:
        return self.present

    def take_code(self, check_id: str, owner: str) -> SealedSecret | None:
        code, self.code = self.code, None
        return code

    def succeed(self, check_id: str, owner: str, facts: RadioFacts) -> bool:
        self.facts = facts
        return True

    def fail(self, check_id: str, owner: str, code: str, source_id: str | None = None) -> bool:
        self.failure = (code, source_id)
        return True

    def radios_in_use(self) -> tuple[RadioInUse, ...]:
        return self.used


class Opener:
    def open(self, secret: SealedSecret, binding: SecretBinding) -> bytes:
        assert binding == SecretBinding("bluetooth_code", "radio_check", CHECK)
        return secret.ciphertext.rstrip()


class Radio(FakeGateway):
    def answers(self) -> list[mesh_pb2.FromRadio]:
        return self._handshake(69420)


class OldRadio(FakeGateway):
    def _handshake(self, nonce: int) -> list[mesh_pb2.FromRadio]:
        metadata = mesh_pb2.DeviceMetadata(firmware_version="1.2.65")
        return [
            mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL)),
            mesh_pb2.FromRadio(metadata=metadata),
        ]


type Pair = Callable[[str, Callable[[], Awaitable[int | None]]], Awaitable[None]]


def check(address: RadioAddress) -> RadioCheck:
    return RadioCheck(CHECK, "opening", address, utc_now(), utc_now() + CHECK_PERIOD)


async def no_pairing(_endpoint: str, _ask: object) -> None:
    raise AssertionError("only Bluetooth needs pairing")


def run(
    address: RadioAddress, runtime: Runtime, config: Config, pair: Pair = no_pairing
) -> RadioCheckRun:
    return RadioCheckRun(check(address), OWNER, runtime, config, Opener, pair)


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(radio_check, "OPEN_PAUSE_SECONDS", 0.02)
    monkeypatch.setattr(radio_check, "OPERATION_SECONDS", {"serial": 0.3, "tcp": 0.3, "ble": 0.3})
    monkeypatch.setattr(radio_check, "ANSWER_SECONDS", {"serial": 1.5, "tcp": 1.5, "ble": 1.5})


@pytest.fixture
def config(tmp_path: Path) -> Config:
    (tmp_path / "radio-locks").mkdir(mode=0o700)
    return Config(
        URL.create("postgresql+psycopg"),
        "fixture",
        runtime_dir=tmp_path,
        device_root=tmp_path / "dev",
        bluetooth_enabled=True,
    )


def locked(config: Config, key: str) -> bool:
    assert config.runtime_dir is not None
    try:
        os.close(source_process_lock(config.runtime_dir / "radio-locks", key))
    except Exception:
        return True
    return False


def test_a_network_radio_says_who_it_is(config: Config) -> None:
    runtime = Runtime()

    async def scenario() -> FakeGateway:
        async with FakeGateway(live_once=False) as gateway:
            address = RadioAddress("tcp", "127.0.0.1", gateway.port)
            await run(address, runtime, config).run()
            await asyncio.sleep(0.05)
        return gateway

    gateway = asyncio.run(scenario())
    assert runtime.failure is None and runtime.states == ["reading"]
    assert runtime.facts == RadioFacts(IDENTITY, "Fictional Radio", "2.8.3.65961e2")
    # It asked once, for the configuration without the list of nodes, and said goodbye.
    assert [(item.variant, item.nonce) for item in gateway.outbound] == [
        ("want_config_id", 69420),
        ("disconnect", None),
    ]
    assert not locked(config, tcp_endpoint_lock_key("127.0.0.1", gateway.port))


def test_a_radio_with_an_existing_address_is_never_opened(config: Config) -> None:
    async def scenario() -> tuple[Runtime, int]:
        async with FakeGateway() as gateway:
            address = RadioAddress("tcp", "127.0.0.1", gateway.port)
            # The match is not the first radio in use.
            runtime = Runtime(
                RadioInUse("source-1", "!00000001", RadioAddress("ble", BLUETOOTH)),
                RadioInUse("source-2", "!00000002", address),
                RadioInUse("source-3", "!00000003", RadioAddress("tcp", "three.invalid", 4403)),
            )
            await run(address, runtime, config).run()
            return runtime, gateway.connections

    runtime, connections = asyncio.run(scenario())
    assert runtime.failure == ("radio_already_connected", "source-2")
    assert connections == 0 and runtime.states == []


def test_a_radio_is_not_opened_under_another_name_of_its_host(config: Config) -> None:
    async def scenario(port_offset: int) -> tuple[Runtime, int]:
        async with FakeGateway() as gateway:
            used = RadioAddress("tcp", "localhost", gateway.port + port_offset)
            runtime = Runtime(RadioInUse("source-1", "!00000001", used))
            await run(RadioAddress("tcp", "127.0.0.1", gateway.port), runtime, config).run()
            return runtime, gateway.connections

    runtime, connections = asyncio.run(scenario(0))
    assert runtime.failure == ("radio_already_connected", "source-1") and connections == 0
    # Another port of the same host is another radio.
    runtime, connections = asyncio.run(scenario(1))
    assert runtime.failure is None and connections == 1


def test_a_host_without_an_address_is_not_a_used_one(config: Config) -> None:
    used = RadioInUse("source-1", "!00000001", RadioAddress("tcp", "one.invalid", 4403))
    runtime = Runtime(used)
    asyncio.run(run(RadioAddress("tcp", "two.invalid", 4403), runtime, config).run())
    assert runtime.failure == ("radio_unavailable", None)


def test_the_same_radio_at_another_address_is_recognized(config: Config) -> None:
    runtime = Runtime(
        RadioInUse("source-1", "!00000001", RadioAddress("ble", "02:00:00:00:00:02")),
        RadioInUse("source-2", IDENTITY.upper(), RadioAddress("ble", BLUETOOTH)),
    )

    async def scenario() -> None:
        async with FakeGateway() as gateway:
            await run(RadioAddress("tcp", "127.0.0.1", gateway.port), runtime, config).run()

    asyncio.run(scenario())
    assert runtime.failure == ("radio_already_connected", "source-2") and runtime.facts is None


def test_a_radio_that_a_collector_holds_is_not_opened(config: Config) -> None:
    async def scenario() -> tuple[Runtime, int]:
        runtime = Runtime()
        async with FakeGateway() as gateway:
            assert config.runtime_dir is not None
            held = source_process_lock(
                config.runtime_dir / "radio-locks", tcp_endpoint_lock_key("127.0.0.1", gateway.port)
            )
            try:
                address = RadioAddress("tcp", "127.0.0.1", gateway.port)
                await run(address, runtime, config).run()
            finally:
                os.close(held)
            return runtime, gateway.connections

    runtime, connections = asyncio.run(scenario())
    assert runtime.failure == ("radio_in_use", None) and connections == 0


def test_a_check_waits_for_the_one_that_it_replaces(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(radio_check, "OPEN_PAUSE_SECONDS", 0.2)
    runtime = Runtime()

    async def scenario() -> None:
        async with FakeGateway(live_once=False) as gateway:
            assert config.runtime_dir is not None
            key = tcp_endpoint_lock_key("127.0.0.1", gateway.port)
            held = source_process_lock(config.runtime_dir / "radio-locks", key)
            address = RadioAddress("tcp", "127.0.0.1", gateway.port)
            work = asyncio.create_task(run(address, runtime, config).run())
            await asyncio.sleep(0.1)
            assert not gateway.connections and not work.done()
            os.close(held)
            await work

    asyncio.run(scenario())
    assert runtime.failure is None and runtime.facts is not None


def test_failures_have_a_reason(config: Config) -> None:
    async def silent() -> Runtime:
        runtime = Runtime()
        async with FakeGateway() as gateway:
            gateway.backend_answers = False
            await run(RadioAddress("tcp", "127.0.0.1", gateway.port), runtime, config).run()
            # A board that restarts after its port was opened needs the question again.
            assert len(gateway.outbound) > 1
        return runtime

    assert asyncio.run(silent()).failure == ("radio_no_answer", None)

    async def absent() -> Runtime:
        runtime = Runtime()
        async with FakeGateway() as gateway:
            port = gateway.port
        await run(RadioAddress("tcp", "127.0.0.1", port), runtime, config).run()
        return runtime

    assert asyncio.run(absent()).failure == ("radio_unavailable", None)

    async def old() -> Runtime:
        runtime = Runtime()
        async with OldRadio() as gateway:
            await run(RadioAddress("tcp", "127.0.0.1", gateway.port), runtime, config).run()
        return runtime

    assert asyncio.run(old()).failure == ("unsupported_firmware", None)


@pytest.fixture
def usb(config: Config, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[int, Path]]:
    """A pseudoterminal that the fictional host names twice."""
    controller, port = os.openpty()
    tty.setraw(port)
    os.set_blocking(controller, False)
    monkeypatch.setattr(
        device_access, "USB_SERIAL_MAJORS", frozenset({os.major(os.fstat(port).st_rdev)})
    )
    assert config.device_root is not None
    directory = config.device_root / "serial" / "by-id"
    directory.mkdir(parents=True)
    for name in (PORT, OTHER_PORT):
        (directory / name).symlink_to(os.ttyname(port))
    yield controller, directory
    os.close(controller)
    os.close(port)


async def usb_radio(controller: int) -> None:
    """Answer the first question that arrives on the port."""
    decoder = FrameDecoder()
    while True:
        with suppress(BlockingIOError):
            for payload in decoder.feed(os.read(controller, 1024)):
                request = mesh_pb2.ToRadio.FromString(payload)
                if request.WhichOneof("payload_variant") == "want_config_id":
                    for answer in Radio().answers():
                        os.write(controller, frame(answer.SerializeToString()))
        await asyncio.sleep(0.01)


def test_a_usb_radio_says_who_it_is(config: Config, usb: tuple[int, Path]) -> None:
    runtime = Runtime()

    async def scenario() -> None:
        radio = asyncio.create_task(usb_radio(usb[0]))
        await run(RadioAddress("serial", BY_ID + PORT), runtime, config).run()
        radio.cancel()

    asyncio.run(scenario())
    assert runtime.failure is None
    assert runtime.facts == RadioFacts(IDENTITY, "Fictional Radio", "2.8.3.65961e2")


def test_two_names_of_one_port_are_one_radio(config: Config, usb: tuple[int, Path]) -> None:
    used = RadioInUse("source-1", "!00000001", RadioAddress("serial", BY_ID + OTHER_PORT))
    runtime = Runtime(used)
    asyncio.run(run(RadioAddress("serial", BY_ID + PORT), runtime, config).run())
    assert runtime.failure == ("radio_already_connected", "source-1") and runtime.states == []


def test_a_port_that_another_program_holds_is_in_use(config: Config, usb: tuple[int, Path]) -> None:
    held = os.open(usb[1] / PORT, os.O_RDWR | os.O_NOCTTY)
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    runtime = Runtime()
    try:
        asyncio.run(run(RadioAddress("serial", BY_ID + PORT), runtime, config).run())
    finally:
        os.close(held)
    assert runtime.failure == ("radio_in_use", None)


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        (BY_ID + "usb-Gone_Board_0009-if00", "radio_unavailable"),
        (BY_ID + "usb-Fictional_Disk-if00", "radio_not_allowed"),
        ("/dev/null", "radio_not_allowed"),
        ("/dev/ttyACM0", "radio_not_allowed"),
    ],
)
def test_only_usb_serial_ports_can_be_picked(
    config: Config, usb: tuple[int, Path], endpoint: str, expected: str
) -> None:
    (usb[1] / "usb-Fictional_Disk-if00").symlink_to("/dev/null")
    runtime = Runtime()
    asyncio.run(run(RadioAddress("serial", endpoint), runtime, config).run())
    assert runtime.failure == (expected, None)


class BluetoothLink:
    """The answers of a paired radio, one frame for each read."""

    def __init__(self) -> None:
        self.answers = [value.SerializeToString() for value in Radio().answers()]
        self.asked = False

    async def write(self, payload: bytes) -> None:
        kind = mesh_pb2.ToRadio.FromString(payload).WhichOneof("payload_variant")
        self.asked = self.asked or kind == "want_config_id"

    async def read(self) -> bytes:
        assert self.asked
        return self.answers.pop(0)


@pytest.fixture
def paired(monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def link(settings: LinkSettings) -> AsyncGenerator[BluetoothLink]:
        assert (settings.transport, settings.endpoint) == ("ble", BLUETOOTH)
        yield BluetoothLink()

    monkeypatch.setattr(radio_check, "open_link", link)


@pytest.mark.usefixtures("paired")
def test_the_code_of_a_bluetooth_radio_is_asked_for_and_used_once(config: Config) -> None:
    runtime = Runtime()
    used: list[int | None] = []

    async def pair(endpoint: str, ask: Callable[[], Awaitable[int | None]]) -> None:
        assert endpoint == BLUETOOTH and locked(config, ble_endpoint_lock_key(BLUETOOTH))
        question = asyncio.ensure_future(ask())
        while runtime.states != ["code_needed"]:
            await asyncio.sleep(0.01)
        runtime.code = SealedSecret("fictional-key", b"012345".ljust(49))
        used.append(await question)

    asyncio.run(run(RadioAddress("ble", BLUETOOTH), runtime, config, pair).run())
    assert used == [12345] and runtime.code is None
    assert runtime.states == ["code_needed", "reading"] and runtime.facts is not None
    assert not locked(config, ble_endpoint_lock_key(BLUETOOTH))


def test_a_slow_bluetooth_radio_gets_time_and_another_try(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Connecting and finding the services of the radio is one operation.
    assert OPERATION_SECONDS["ble"] >= 15
    limits: list[float] = []

    @asynccontextmanager
    async def link(settings: LinkSettings) -> AsyncGenerator[BluetoothLink]:
        limits.append(settings.operation_timeout_seconds)
        if len(limits) < 3:
            raise RadioTransportError("connect_timeout")
        yield BluetoothLink()

    async def paired_before(_endpoint: str, _ask: object) -> None:
        pass

    monkeypatch.setattr(radio_check, "open_link", link)
    monkeypatch.setattr(radio_check, "OPERATION_SECONDS", {"ble": 17.0})
    runtime = Runtime()
    asyncio.run(run(RadioAddress("ble", BLUETOOTH), runtime, config, paired_before).run())
    assert limits == [17.0] * 3 and runtime.failure is None and runtime.facts is not None


def test_a_code_that_cannot_be_read_is_not_called_late(config: Config) -> None:
    class Closed(Opener):
        def open(self, secret: SealedSecret, binding: SecretBinding) -> bytes:
            raise SecretError("key_unavailable")

    async def pair(_endpoint: str, ask: Callable[[], Awaitable[int | None]]) -> None:
        # The Bluetooth service hears only that there is no code.
        assert await ask() is None
        raise RadioTransportError("ble_code_missing")

    runtime = Runtime()
    runtime.code = SealedSecret("fictional-key", b"012345".ljust(49))
    address = RadioAddress("ble", BLUETOOTH)
    asyncio.run(RadioCheckRun(check(address), OWNER, runtime, config, Closed, pair).run())
    assert runtime.failure == ("check_failed", None)


def test_a_late_code_ends_the_attempt(config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(radio_check, "CODE_SECONDS", 0.1)
    monkeypatch.setattr(radio_check, "CODE_POLL_SECONDS", 0.02)
    runtime = Runtime()

    async def pair(_endpoint: str, ask: Callable[[], Awaitable[int | None]]) -> None:
        assert await ask() is None
        raise RadioTransportError("ble_code_missing")

    asyncio.run(run(RadioAddress("ble", BLUETOOTH), runtime, config, pair).run())
    assert runtime.failure == ("bluetooth_code_late", None)


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("ble_code_refused", "bluetooth_code_wrong"),
        ("ble_pairing_failed", "bluetooth_pairing_failed"),
        ("ble_device_unavailable", "radio_unavailable"),
        ("ble_device_in_use", "radio_in_use"),
        ("connect_failed", "radio_unavailable"),
        ("read_failed", "radio_no_answer"),
    ],
)
def test_bluetooth_failures_have_a_reason(config: Config, code: ErrorCode, expected: str) -> None:
    async def pair(_endpoint: str, _ask: object) -> None:
        raise RadioTransportError(code)

    runtime = Runtime()
    asyncio.run(run(RadioAddress("ble", BLUETOOTH), runtime, config, pair).run())
    assert runtime.failure == (expected, None)


def test_a_host_without_bluetooth_refuses_it(config: Config) -> None:
    runtime = Runtime()
    without = replace(config, bluetooth_enabled=False)
    asyncio.run(run(RadioAddress("ble", BLUETOOTH), runtime, without).run())
    assert runtime.failure == ("radio_not_allowed", None)


def test_the_check_ends_when_the_person_goes_away(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(radio_check, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(radio_check, "ANSWER_SECONDS", {"tcp": 30.0})
    runtime = Runtime()

    async def scenario() -> None:
        async with FakeGateway() as gateway:
            gateway.backend_answers = False
            work = run(RadioAddress("tcp", "127.0.0.1", gateway.port), runtime, config)
            followed = asyncio.create_task(
                follow_check(work, lambda: runtime.waiting(CHECK, OWNER), asyncio.Event())
            )
            while not gateway.outbound:
                await asyncio.sleep(0.01)
            runtime.present = False
            async with asyncio.timeout(2):
                await followed
            await asyncio.sleep(0.05)
            assert not gateway.writers

    asyncio.run(scenario())
    assert runtime.facts is None and runtime.failure is None


def encoded(**fields: object) -> bytes:
    return mesh_pb2.FromRadio(**fields).SerializeToString()  # type: ignore[arg-type]


def test_the_identity_belongs_to_the_radio_that_answers() -> None:
    reader = IdentityReader()
    metadata = mesh_pb2.DeviceMetadata(firmware_version="2.8.3.65961e2")
    # Neither another radio's name nor a version before the ID says who this is.
    assert reader.read(encoded(metadata=metadata)) is None
    assert reader.read(b"\xff\xff") is None
    assert reader.read(encoded(my_info=mesh_pb2.MyNodeInfo(my_node_num=LOCAL))) is None
    other = mesh_pb2.NodeInfo(num=1)
    other.user.long_name = "Somebody else"
    assert reader.read(encoded(node_info=other)) is None
    own = mesh_pb2.NodeInfo(num=LOCAL)
    own.user.short_name = "HL"
    assert reader.read(encoded(node_info=own)) is None
    identity = reader.read(encoded(metadata=metadata))
    assert identity is not None and (identity.node_id, identity.name) == (IDENTITY, "HL")
    with pytest.raises(IdentityError):
        IdentityReader().read(encoded(my_info=mesh_pb2.MyNodeInfo(my_node_num=0xFFFFFFFF)))


def test_an_announced_id_has_one_form() -> None:
    assert advertised_id("!AABBCCDD") == "!aabbccdd"
    for value in (None, "", "aabbccdd", "!123", "!aabbccdd0", "!00000000", "!FFFFFFFF"):
        assert advertised_id(value) is None
