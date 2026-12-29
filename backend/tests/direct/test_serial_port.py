"""Serial setup against owned pseudo terminals, never real hardware."""

import asyncio
import fcntl
import os
import pty
import select
import termios
import tty
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple
from unittest.mock import patch

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui_meshtastic_direct.serial_port import open_serial_port
from bunnyui_meshtastic_direct.transport import RadioTransportError, open_link

FLOW_CONTROL = termios.IXON | termios.IXOFF | termios.IXANY
UNWANTED_CONTROL = termios.HUPCL | termios.CRTSCTS | termios.CSTOPB


class Terminal(NamedTuple):
    master: int
    slave: int
    endpoint: str


@pytest.fixture
def terminal() -> Iterator[Terminal]:
    master, slave = pty.openpty()
    try:
        yield Terminal(master, slave, os.ttyname(slave))
    finally:
        os.close(master)
        os.close(slave)


def open_descriptors(path: str) -> int:
    target = os.stat(path)
    count = 0
    for name in os.listdir("/proc/self/fd"):
        try:
            count += os.path.samestat(os.fstat(int(name)), target)
        except OSError:
            continue  # The descriptor used to list the directory is already gone.
    return count


def forbidden(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("Serial setup must not touch modem lines, send breaks, or flush")


@pytest.mark.parametrize(
    "baudrate,speed",
    [
        (9600, termios.B9600),
        (38400, termios.B38400),
        (57600, termios.B57600),
        (115200, termios.B115200),
    ],
)
def test_open_sets_raw_mode_and_keeps_queued_input(
    terminal: Terminal, baudrate: int, speed: int
) -> None:
    before = termios.tcgetattr(terminal.slave)
    before[tty.IFLAG] |= FLOW_CONTROL | termios.ICRNL
    before[tty.OFLAG] |= termios.OPOST
    before[tty.CFLAG] |= UNWANTED_CONTROL
    before[tty.CFLAG] &= ~termios.CLOCAL
    before[tty.LFLAG] |= termios.ICANON | termios.ECHO | termios.ISIG
    before[tty.ISPEED] = before[tty.OSPEED] = termios.B19200
    termios.tcsetattr(terminal.slave, termios.TCSANOW, before)
    # Prove the terminal really holds the modes that the open must clear.
    dirty = termios.tcgetattr(terminal.slave)
    assert dirty[tty.IFLAG] & FLOW_CONTROL == FLOW_CONTROL
    assert dirty[tty.CFLAG] & UNWANTED_CONTROL == UNWANTED_CONTROL

    os.write(terminal.master, b"queued\n")
    assert select.select([terminal.slave], [], [], 1)[0]

    with (
        patch("fcntl.ioctl", forbidden),
        patch("termios.tcflush", forbidden),
        patch("termios.tcsendbreak", forbidden),
        patch("tty.setraw", forbidden),
    ):
        port = open_serial_port(terminal.endpoint, baudrate)
        try:
            fd = port.fileno()
            assert not os.get_blocking(fd)
            assert not os.get_inheritable(fd)
            mode = termios.tcgetattr(fd)
            assert os.read(fd, 64) == b"queued\n"
        finally:
            port.close()

    assert not mode[tty.IFLAG] & (FLOW_CONTROL | termios.ICRNL | termios.INLCR | termios.ISTRIP)
    assert not mode[tty.OFLAG] & termios.OPOST
    assert not mode[tty.LFLAG] & (termios.ICANON | termios.ECHO | termios.ISIG | termios.IEXTEN)
    assert not mode[tty.CFLAG] & (UNWANTED_CONTROL | termios.PARENB)
    assert mode[tty.CFLAG] & termios.CSIZE == termios.CS8
    assert mode[tty.CFLAG] & termios.CLOCAL and mode[tty.CFLAG] & termios.CREAD
    assert mode[tty.ISPEED] == mode[tty.OSPEED] == speed
    # Closing must not restore hangup-on-close first.
    assert not termios.tcgetattr(terminal.slave)[tty.CFLAG] & termios.HUPCL


def test_exclusive_lock_refuses_a_second_open_until_close(terminal: Terminal) -> None:
    first = open_serial_port(terminal.endpoint, 115200)
    try:
        held = open_descriptors(terminal.endpoint)
        with pytest.raises(BlockingIOError):
            open_serial_port(terminal.endpoint, 9600)
        assert open_descriptors(terminal.endpoint) == held
        # The refused open must leave the owner's settings alone.
        assert termios.tcgetattr(first.fileno())[tty.OSPEED] == termios.B115200
    finally:
        first.close()
    open_serial_port(terminal.endpoint, 9600).close()


def test_open_link_uses_configured_baud_and_exclusive_port(terminal: Terminal) -> None:
    async def scenario() -> None:
        settings = DirectSettings(
            "Fictional PTY",
            "fictional",
            "serial",
            terminal.endpoint,
            "!00000001",
            baudrate=57600,
        )
        async with open_link(settings):
            assert termios.tcgetattr(terminal.slave)[tty.OSPEED] == termios.B57600
            with pytest.raises(RadioTransportError, match=r"^connect_failed$"):
                async with open_link(settings):
                    raise AssertionError("A locked port must not yield a link")
        async with open_link(settings):
            pass

    asyncio.run(scenario())


def test_failed_configuration_closes_descriptor_and_releases_lock(terminal: Terminal) -> None:
    before = open_descriptors(terminal.endpoint)
    with (
        patch("termios.tcsetattr", side_effect=termios.error("fictional failure")),
        pytest.raises(termios.error),
    ):
        open_serial_port(terminal.endpoint, 115200)
    assert open_descriptors(terminal.endpoint) == before
    open_serial_port(terminal.endpoint, 115200).close()


def test_non_terminal_is_refused_and_released(tmp_path: Path) -> None:
    path = tmp_path / "not-a-terminal"
    path.touch()
    with pytest.raises(termios.error):
        open_serial_port(str(path), 115200)
    assert open_descriptors(str(path)) == 0
    with path.open() as file:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_unsupported_baud_is_refused_before_open(terminal: Terminal) -> None:
    with patch("os.open", forbidden), pytest.raises(ValueError):
        open_serial_port(terminal.endpoint, 12345)


def test_repeated_close_does_not_close_a_reused_descriptor(terminal: Terminal) -> None:
    port = open_serial_port(terminal.endpoint, 115200)
    number = port.fileno()
    port.close()
    with open(os.devnull, "rb") as null:
        if null.fileno() != number:
            os.dup2(null.fileno(), number)
        try:
            port.close()
            os.fstat(number)
            with pytest.raises(ValueError):
                port.fileno()
        finally:
            if null.fileno() != number:
                os.close(number)
