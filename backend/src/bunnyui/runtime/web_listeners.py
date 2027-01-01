"""The sockets on which the app answers browsers.

The TCP port is the address of the installation. The publisher passes on the page under its
name on the tailnet through a private Unix socket, so that the app can tell the two apart.
"""

import json
import socket
import sys
from contextlib import suppress
from pathlib import Path

from bunnyui.runtime.config import Config

BACKLOG = 2048


def web_path(web_dir: Path) -> Path:
    """Where the publisher passes on the browsers that opened the name on the tailnet."""
    return web_dir / "web.sock"


def listen(config: Config) -> list[socket.socket]:
    """Open the port, and the private socket if this installation has one."""
    family = socket.AF_INET6 if ":" in config.listen_host else socket.AF_INET
    # An IPv6 address accepts IPv6 alone, as it does when Uvicorn opens the port itself.
    port = socket.create_server(
        (config.listen_host, config.listen_port), family=family, backlog=BACKLOG
    )
    private = _private(web_path(config.web_dir)) if config.web_dir is not None else None
    return [port] if private is None else [port, private]


def _private(path: Path) -> socket.socket | None:
    """Open the private socket. The local address must work without it, so this never raises."""
    opened = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        path.unlink(missing_ok=True)
        opened.bind(str(path))
        # Nobody can connect before the server listens, and that is after this line.
        path.chmod(0o600)
        return opened
    except OSError as error:
        opened.close()
        with suppress(OSError):
            path.unlink(missing_ok=True)
        event = {"event": "web_socket_failed", "error": type(error).__name__}
        print(json.dumps(event), file=sys.stderr)
        return None
