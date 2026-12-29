"""Bounded loopback HTTP readiness probe for the Compose app health check."""

from __future__ import annotations

import http.client
import json
import os
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast
from urllib.parse import urlsplit

DEFAULT_TIMEOUT_SECONDS = 3.0
MAX_RESPONSE_BYTES = 4096

type ProbeOutcome = Literal[
    "ready",
    "not_ready",
    "unexpected_status",
    "invalid_response",
    "connection_refused",
    "timeout",
    "connection_failed",
]


@dataclass(frozen=True, slots=True)
class ProbeResult:
    outcome: ProbeOutcome
    status: int | None = None

    @property
    def ok(self) -> bool:
        return self.outcome == "ready"


def parse_port(raw: str | None, *, default: int = 4180) -> int:
    value = str(default) if raw is None or raw == "" else raw
    try:
        port = int(value)
    except ValueError as exc:
        raise ValueError("listen port must be an integer") from exc
    if not 1 <= port <= 65535:
        raise ValueError("listen port must be between 1 and 65535")
    return port


def loopback_target(listen_host: str | None) -> str:
    return "::1" if listen_host in {"::", "::1"} else "127.0.0.1"


def host_header(public_origin: str | None, *, listen_port: int) -> str:
    """Return the authority accepted by RequestBoundary for the app listener."""
    if not public_origin:
        return f"127.0.0.1:{listen_port}"
    parsed = urlsplit(public_origin)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("public origin must be an HTTP or HTTPS origin")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("public origin port is invalid") from exc
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("public origin port is invalid")
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    if port is None or (parsed.scheme, port) in {("https", 443), ("http", 80)}:
        return host
    return f"{host}:{port}"


def _read_bounded(
    response: http.client.HTTPResponse,
    connection: http.client.HTTPConnection,
    deadline: float,
) -> bytes | None:
    chunks = bytearray()
    while len(chunks) <= MAX_RESPONSE_BYTES:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        if connection.sock is not None:
            connection.sock.settimeout(remaining)
        chunk = response.read(MAX_RESPONSE_BYTES + 1 - len(chunks))
        if not chunk:
            break
        chunks.extend(chunk)
    if len(chunks) > MAX_RESPONSE_BYTES:
        return None
    return bytes(chunks)


def probe_readiness(
    *,
    host: str = "127.0.0.1",
    port: int = 4180,
    request_host: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> ProbeResult:
    """Probe loopback GET /readyz directly without proxies, redirects, or DB clients."""
    if not 0 < timeout <= 30:
        raise ValueError("probe timeout must be between 0 and 30 seconds")
    if host not in {"127.0.0.1", "::1"}:
        raise ValueError("health probe only connects to loopback")
    deadline = time.monotonic() + timeout
    authority = request_host or (f"[{host}]:{port}" if ":" in host else f"{host}:{port}")
    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        connection.connect()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ProbeResult("timeout")
        if connection.sock is not None:
            connection.sock.settimeout(remaining)
        connection.putrequest("GET", "/readyz", skip_host=True, skip_accept_encoding=True)
        connection.putheader("Host", authority)
        connection.putheader("Accept", "application/json")
        connection.putheader("Connection", "close")
        connection.endheaders()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ProbeResult("timeout")
        if connection.sock is not None:
            connection.sock.settimeout(remaining)
        response = connection.getresponse()
        status = response.status
        if status == 503:
            return ProbeResult("not_ready", status=status)
        if status != 200:
            return ProbeResult("unexpected_status", status=status)
        body = _read_bounded(response, connection, deadline)
        if body is None:
            return ProbeResult("invalid_response", status=status)
        try:
            payload: object = json.loads(body)
        except UnicodeDecodeError, ValueError:
            return ProbeResult("invalid_response", status=status)
        if (
            not isinstance(payload, dict)
            or cast(dict[object, object], payload).get("status") != "ready"
        ):
            return ProbeResult("invalid_response", status=status)
        return ProbeResult("ready", status=status)
    except ConnectionRefusedError:
        return ProbeResult("connection_refused")
    except TimeoutError:
        return ProbeResult("timeout")
    except OSError, http.client.HTTPException:
        return ProbeResult("connection_failed")
    finally:
        connection.close()


def main(
    environ: Mapping[str, str] | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> int:
    values = os.environ if environ is None else environ
    try:
        port = parse_port(values.get("BUNNY_UI_LISTEN_PORT"))
        target = loopback_target(values.get("BUNNY_UI_LISTEN_HOST"))
        authority = host_header(values.get("BUNNY_UI_PUBLIC_ORIGIN"), listen_port=port)
        result = probe_readiness(
            host=target,
            port=port,
            request_host=authority,
            timeout=timeout,
        )
    except ValueError:
        print(
            json.dumps({"event": "app_health_failed", "outcome": "invalid_config"}),
            file=sys.stderr,
        )
        return 1
    if result.ok:
        return 0
    print(
        json.dumps(
            {
                "event": "app_health_failed",
                "outcome": result.outcome,
                "status": result.status,
            }
        ),
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
