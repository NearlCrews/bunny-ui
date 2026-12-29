"""Open the one radio that a person picked, read who it is, and close it again.

Each check runs in its own short process, so a port that hangs cannot stop anything else. An
address that an existing source uses is never opened: names, host addresses, and device numbers
are compared before. A radio that a source reaches in another way, or by a name that nobody can
look up now, is recognized by its ID, so only after it answered.
"""

import asyncio
import json
import multiprocessing
import os
import signal
import socket
import sys
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from multiprocessing.process import BaseProcess
from threading import Event, Thread
from uuid import uuid4

from bunnyui.domain.radio_runtime import ble_endpoint_lock_key, tcp_endpoint_lock_key
from bunnyui.domain.radio_settings import RadioTransport
from bunnyui.domain.radio_setup import (
    CHECK_PERIOD,
    RadioAddress,
    RadioCheck,
    RadioFacts,
    RadioInUse,
    display_name,
)
from bunnyui.domain.secrets import SecretError
from bunnyui.domain.sources import SourceError
from bunnyui.ports.radio_setup import RadioCheckRuntime
from bunnyui.ports.secrets import SecretOpener
from bunnyui.runtime.config import Config
from bunnyui.runtime.device_access import port_number, serial_path
from bunnyui.runtime.source_supervisor import secret_opener, source_process_lock
from bunnyui.runtime.virtual_node_link import parent_alive
from bunnyui.services.radio_setup import code_binding
from bunnyui.storage.database import Database
from bunnyui.storage.radio_setup import PostgresRadioChecks
from bunnyui_meshtastic.identify import IdentityError, IdentityReader, RadioIdentity
from bunnyui_meshtastic_direct.transport import RadioLink, RadioTransportError, open_link
from bunnyui_radio_io.pairing import pair_device
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError

MAX_CHECKS = 2
POLL_SECONDS = 1.0
# One operation. For Bluetooth, connecting and finding the services of the radio is one, and a
# weak signal makes it slow.
OPERATION_SECONDS: dict[RadioTransport, float] = {"serial": 5.0, "tcp": 10.0, "ble": 20.0}
# Opening a USB port restarts some boards, which then need time before they answer.
ANSWER_SECONDS: dict[RadioTransport, float] = {"serial": 45.0, "tcp": 30.0, "ble": 60.0}
# An earlier check of the same radio can still be closing it.
OPEN_ATTEMPTS = 3
OPEN_PAUSE_SECONDS = 2.0
# The radio ends the attempt after 30 seconds. A later code would only confuse.
CODE_SECONDS = 28.0
CODE_POLL_SECONDS = 0.4
# Long enough for a second name server after the first one was silent.
NAME_SECONDS = 12.0
STOP_SECONDS = 12.0

_LINK_FAILURES = {
    "ble_device_unavailable": "radio_unavailable",
    "ble_device_in_use": "radio_in_use",
    "ble_code_refused": "bluetooth_code_wrong",
    "ble_code_missing": "bluetooth_code_late",
    "ble_pairing_failed": "bluetooth_pairing_failed",
    "ble_pairing_required": "bluetooth_pairing_failed",
    "connect_timeout": "radio_no_answer",
}
_POLICY_FAILURES = {
    "serial_device_unavailable": "radio_unavailable",
    "serial_device_not_mapped": "radio_not_allowed",
    "bluetooth_not_enabled": "radio_not_allowed",
}


class CheckFailed(Exception):
    def __init__(self, code: str, source_id: str | None = None) -> None:
        self.code, self.source_id = code, source_id
        super().__init__(code)


@dataclass(frozen=True)
class _Link:
    """What a radio without a source needs to be opened."""

    transport: RadioTransport
    endpoint: str
    port: int
    baudrate: int
    operation_timeout_seconds: float


async def _host_addresses(host: str) -> frozenset[str]:
    """Look up a host. An unknown one has no address, and connecting to it then says why."""
    try:
        async with asyncio.timeout(NAME_SECONDS):
            found = await asyncio.get_running_loop().getaddrinfo(
                host, None, type=socket.SOCK_STREAM
            )
    except OSError, TimeoutError, UnicodeError:
        return frozenset()
    return frozenset(str(address[0]) for *_, address in found)


class RadioCheckRun:
    """One check, from the picked address to the name of the radio."""

    def __init__(
        self,
        check: RadioCheck,
        owner: str,
        runtime: RadioCheckRuntime,
        config: Config,
        opener: Callable[[], SecretOpener],
        pair: Callable[[str, Callable[[], Awaitable[int | None]]], Awaitable[None]] = pair_device,
    ) -> None:
        self._check, self._owner = check, owner
        self._runtime, self._config = runtime, config
        self._opener, self._pair = opener, pair
        self._code_unreadable = False

    async def run(self) -> None:
        try:
            identity = await self._identify()
            self._refuse_known(
                lambda radio: radio.identity.lower() == identity.node_id, await self._in_use()
            )
        except CheckFailed as error:
            await self._fail(error.code, error.source_id)
        except (IdentityError, RadioTransportError) as error:
            await self._fail(self._meaning(error.code))
        except SourceError as error:
            await self._fail(_POLICY_FAILURES.get(error.code, "check_failed"))
        else:
            name = display_name(identity.name) or "Radio " + identity.node_id[-4:]
            await asyncio.to_thread(
                self._runtime.succeed,
                self._check.id,
                self._owner,
                RadioFacts(identity.node_id, name, identity.firmware),
            )

    async def _fail(self, code: str, source_id: str | None = None) -> None:
        await asyncio.to_thread(self._runtime.fail, self._check.id, self._owner, code, source_id)

    def _meaning(self, code: str) -> str:
        """Say in the terms of a person why the radio could not be read."""
        if code == "connect_failed":
            # A port that exists and does not open is most likely held by another program.
            serial = self._check.address.transport == "serial"
            return "radio_in_use" if serial else "radio_unavailable"
        if code == "unsupported_firmware":
            return code
        return _LINK_FAILURES.get(code, "radio_no_answer")

    async def _in_use(self) -> tuple[RadioInUse, ...]:
        return await asyncio.to_thread(self._runtime.radios_in_use)

    async def _moved(self, state: str) -> bool:
        """Record a step. False means that nobody waits for this check any more."""
        return await asyncio.to_thread(self._runtime.advance, self._check.id, self._owner, state)

    @staticmethod
    def _refuse_known(same: Callable[[RadioInUse], bool], radios: Iterable[RadioInUse]) -> None:
        for radio in radios:
            if same(radio):
                raise CheckFailed("radio_already_connected", radio.source_id)

    def _allowed(self, address: RadioAddress) -> _Link:
        """Apply the policy of this host before anything is opened."""
        endpoint = address.endpoint
        if address.transport == "serial":
            endpoint = serial_path(self._config, endpoint)
        elif address.transport == "ble" and not self._config.bluetooth_enabled:
            raise SourceError("bluetooth_not_enabled")
        seconds = OPERATION_SECONDS[address.transport]
        return _Link(address.transport, endpoint, address.port, address.baudrate, seconds)

    async def _refuse_used(self, address: RadioAddress) -> None:
        """Refuse the place of an existing source, also under another name."""
        used = [
            radio for radio in await self._in_use() if radio.address.transport == address.transport
        ]
        self._refuse_known(lambda radio: radio.address.key == address.key, used)
        if address.transport == "serial":
            number = port_number(self._config, address.endpoint)
            self._refuse_known(
                lambda radio: (
                    number is not None
                    and port_number(self._config, radio.address.endpoint) == number
                ),
                used,
            )
        elif address.transport == "tcp":
            used = [radio for radio in used if radio.address.port == address.port]
            hosts = {address.endpoint, *(radio.address.endpoint for radio in used)} if used else ()
            places = dict(
                zip(hosts, await asyncio.gather(*map(_host_addresses, hosts)), strict=True)
            )
            self._refuse_known(
                lambda radio: bool(places[radio.address.endpoint] & places[address.endpoint]), used
            )

    async def _identify(self) -> RadioIdentity:
        address = self._check.address
        link = self._allowed(address)
        await self._refuse_used(address)
        lock = await self._lock(address)
        try:
            if link.transport == "ble":
                await self._pair_radio(address.endpoint)
            return await self._read(link)
        finally:
            if lock is not None:
                os.close(lock)

    async def _pair_radio(self, endpoint: str) -> None:
        try:
            await self._pair(endpoint, self._code)
        except RadioTransportError:
            # The Bluetooth service only learned that there is no code, not why.
            if self._code_unreadable:
                raise CheckFailed("check_failed") from None
            raise

    async def _lock(self, address: RadioAddress) -> int | None:
        """Hold the same lock as a collector. The shared opener locks a serial port itself."""
        if address.transport == "serial" or self._config.runtime_dir is None:
            return None
        key = (
            ble_endpoint_lock_key(address.endpoint)
            if address.transport == "ble"
            else tcp_endpoint_lock_key(address.endpoint, address.port)
        )
        for attempt in range(1, OPEN_ATTEMPTS + 1):
            try:
                return source_process_lock(self._config.runtime_dir / "radio-locks", key)
            except SourceError:
                if attempt == OPEN_ATTEMPTS:
                    raise CheckFailed("radio_in_use") from None
            await asyncio.sleep(OPEN_PAUSE_SECONDS)
        raise AssertionError("unreachable")

    async def _code(self) -> int | None:
        """Show the field for the code, and wait for it as long as the radio does."""
        if not await self._moved("code_needed"):
            return None
        deadline = time.monotonic() + CODE_SECONDS
        while time.monotonic() < deadline:
            sealed = await asyncio.to_thread(self._runtime.take_code, self._check.id, self._owner)
            if sealed is not None:
                try:
                    return int(self._opener().open(sealed, code_binding(self._check.id)))
                except SecretError, ValueError:
                    self._code_unreadable = True
                    return None
            await asyncio.sleep(CODE_POLL_SECONDS)
        return None

    async def _read(self, settings: _Link) -> RadioIdentity:
        again = {"connect_failed"}
        if settings.transport == "ble":
            again.add("connect_timeout")
        for attempt in range(1, OPEN_ATTEMPTS + 1):
            try:
                async with open_link(settings) as link:
                    if not await self._moved("reading"):
                        raise CheckFailed("check_expired")
                    identity = await self._ask(link)
                    # The radio then stops sending the rest of its configuration.
                    with suppress(RadioTransportError):
                        await link.write(IdentityReader.goodbye())
                    return identity
            except RadioTransportError as error:
                if error.code not in again or attempt == OPEN_ATTEMPTS:
                    raise
            await asyncio.sleep(OPEN_PAUSE_SECONDS)
        raise AssertionError("unreachable")

    async def _ask(self, link: RadioLink) -> RadioIdentity:
        reader = IdentityReader()
        try:
            async with asyncio.timeout(ANSWER_SECONDS[self._check.address.transport]):
                await link.write(reader.request())
                while True:
                    try:
                        identity = reader.read(await link.read())
                    except RadioTransportError as error:
                        if error.code != "read_timeout":
                            raise
                        # A board that restarted has forgotten the question.
                        await link.write(reader.request())
                        continue
                    if identity is not None:
                        return identity
        except TimeoutError:
            raise CheckFailed("radio_no_answer") from None


async def follow_check(
    run: RadioCheckRun, waiting: Callable[[], bool], stop: asyncio.Event
) -> None:
    """End the check when the person went away, the role stops, or the parent died."""
    work = asyncio.create_task(run.run())
    while not work.done() and not stop.is_set():
        await asyncio.wait((work,), timeout=POLL_SECONDS)
        if not work.done() and not (parent_alive() and await asyncio.to_thread(waiting)):
            break
    if not work.done():
        work.cancel()
    with suppress(asyncio.CancelledError):
        await work


def _child(config: Config, url: URL, schema: str, check: RadioCheck, owner: str) -> None:
    """Spawn entry. It never prints an address, a name, or the text of an exception."""
    database = Database(url, schema=schema)
    runtime = PostgresRadioChecks(database)

    async def session() -> None:
        stop = asyncio.Event()
        for number in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(number, stop.set)
        run = RadioCheckRun(check, owner, runtime, config, lambda: secret_opener(config))
        await follow_check(run, lambda: runtime.waiting(check.id, owner), stop)

    try:
        asyncio.run(session())
    except Exception:
        with suppress(Exception):
            runtime.fail(check.id, owner, "check_failed")
    finally:
        database.dispose()


@dataclass
class _Running:
    process: BaseProcess
    kill_at: float


class RadioCheckKeeper:
    """Start a process for each new check, and end what does not end by itself."""

    def __init__(
        self,
        config: Config,
        database: Database,
        ready: Callable[[], bool],
    ) -> None:
        self._config, self._database, self._ready = config, database, ready
        self._runtime = PostgresRadioChecks(database)
        self._owner = "radio-checks-" + uuid4().hex
        self._running: dict[str, _Running] = {}
        # Claimed, but without a process so far. Only a failed start leaves one here.
        self._unstarted: set[str] = set()
        self._cleaned_at = float("-inf")
        self._thread: Thread | None = None

    def start(self, stop: Event) -> None:
        # Fictional data has no radio, and the app refuses a check there.
        if self._config.fixture_mode:
            return
        self._thread = Thread(target=self._run, args=(stop,), name="radio-checks", daemon=True)
        self._thread.start()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self, stop: Event) -> None:
        try:
            while not stop.wait(POLL_SECONDS):
                if not self._ready():
                    continue
                try:
                    self.step()
                except SQLAlchemyError:
                    continue
                except Exception as error:
                    event = {"event": "radio_check_failed", "error": type(error).__name__}
                    print(json.dumps(event), file=sys.stderr)
        finally:
            self.close()

    def step(self) -> None:
        now = time.monotonic()
        for check_id, running in tuple(self._running.items()):
            if running.process.is_alive():
                if now >= running.kill_at:
                    running.process.kill()
                continue
            running.process.close()
            del self._running[check_id]
            # A process that ended by itself has written its result, and this changes nothing.
            self._runtime.fail(check_id, self._owner, "check_failed")
        for check_id in tuple(self._unstarted):
            self._runtime.fail(check_id, self._owner, "check_failed")
            self._unstarted.discard(check_id)
        if now - self._cleaned_at >= 60:
            self._runtime.recover(self._owner)
            self._cleaned_at = now
        free = MAX_CHECKS - len(self._running)
        if free > 0:
            claimed = self._runtime.claim(self._owner, free)
            self._unstarted.update(check.id for check in claimed)
            for check in claimed:
                self._running[check.id] = self._start(check, now)
                self._unstarted.discard(check.id)

    def _start(self, check: RadioCheck, now: float) -> _Running:
        process = multiprocessing.get_context("spawn").Process(
            target=_child,
            args=(
                self._config,
                self._database.engine.url,
                self._database.current_schema(),
                check,
                self._owner,
            ),
            daemon=True,
            name="bunny-ui-radio-check",
        )
        process.start()
        return _Running(process, now + CHECK_PERIOD.total_seconds() + STOP_SECONDS)

    def close(self) -> None:
        for running in self._running.values():
            running.process.terminate()
        deadline = time.monotonic() + STOP_SECONDS
        for running in self._running.values():
            running.process.join(max(0.0, deadline - time.monotonic()))
        remaining = [
            running.process for running in self._running.values() if running.process.is_alive()
        ]
        for process in remaining:
            process.kill()
        deadline = time.monotonic() + 3.0
        for process in remaining:
            process.join(max(0.0, deadline - time.monotonic()))
        self._running.clear()
