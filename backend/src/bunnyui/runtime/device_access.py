"""Decide which serial ports of the host this deployment may open, and where they are."""

import os
import stat
from pathlib import Path

from bunnyui.domain.sources import SourceError
from bunnyui.runtime.config import Config

BY_ID = "/dev/serial/by-id/"
# The numbers that Linux gives to USB serial ports: ttyACM and ttyUSB.
USB_SERIAL_MAJORS = frozenset({166, 188})


def usb_port(path: Path) -> int | None:
    """Return the device number of a USB serial port, without opening it."""
    try:
        info = path.stat()
    except OSError, ValueError:
        return None
    if not stat.S_ISCHR(info.st_mode) or os.major(info.st_rdev) not in USB_SERIAL_MAJORS:
        return None
    return info.st_rdev


def found_port(device_root: Path, endpoint: str) -> Path | None:
    """Return where this process sees a port that the finder can name, or None."""
    name = endpoint.removeprefix(BY_ID)
    if name == endpoint or "/" in name or name in {"", ".", ".."}:
        return None
    return device_root / "serial" / "by-id" / name


def serial_path(config: Config, endpoint: str) -> str:
    """Return the path to open for a saved address, or refuse it."""
    if endpoint in config.serial_devices:
        return endpoint
    path = found_port(config.device_root, endpoint) if config.device_root is not None else None
    if path is None:
        raise SourceError("serial_device_not_mapped")
    if not path.exists():
        raise SourceError("serial_device_unavailable")
    if usb_port(path) is None:
        raise SourceError("serial_device_not_mapped")
    return str(path)


def port_number(config: Config, endpoint: str) -> int | None:
    """Name the device behind an address, because two addresses can lead to one port."""
    try:
        return os.stat(serial_path(config, endpoint)).st_rdev
    except SourceError, OSError:
        return None
