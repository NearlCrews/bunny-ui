"""Open a Linux serial device without issuing explicit modem-line changes.

The kernel driver may still move DTR or RTS on open. Whether a board resets must
be verified per device; this module cannot guarantee it.
"""

import fcntl
import os
import termios
import tty

_SPEEDS = {
    9600: termios.B9600,
    38400: termios.B38400,
    57600: termios.B57600,
    115200: termios.B115200,
}


class SerialDescriptor:
    """Own one descriptor. Closing it also releases its exclusive lock."""

    def __init__(self, fd: int) -> None:
        self._fd: int | None = fd

    def fileno(self) -> int:
        if self._fd is None:
            raise ValueError("Serial port is closed")
        return self._fd

    def close(self) -> None:
        # Forget the number first: the kernel may reuse it as soon as it closes.
        fd, self._fd = self._fd, None
        if fd is not None:
            os.close(fd)


def open_serial_port(endpoint: str, baudrate: int) -> SerialDescriptor:
    """Lock and configure one nonblocking raw 8N1 port, keeping any queued input."""
    speed = _SPEEDS.get(baudrate)
    if speed is None:
        raise ValueError("Unsupported serial baud rate")
    fd = os.open(endpoint, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        # Lock before setup so a refused open never changes the owner's settings.
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        mode = termios.tcgetattr(fd)
        tty.cfmakeraw(mode)
        mode[tty.IFLAG] &= ~(termios.IXON | termios.IXOFF | termios.IXANY)
        mode[tty.CFLAG] |= termios.CLOCAL | termios.CREAD
        # HUPCL would drop the modem lines on close, which resets some boards.
        mode[tty.CFLAG] &= ~(termios.HUPCL | termios.CRTSCTS | termios.CSTOPB)
        mode[tty.ISPEED] = mode[tty.OSPEED] = speed
        # tty.setraw defaults to TCSAFLUSH, which would discard queued input.
        termios.tcsetattr(fd, termios.TCSANOW, mode)
    except BaseException:
        os.close(fd)
        raise
    return SerialDescriptor(fd)
