"""Structured server status without raw request strings or exception tracebacks."""

import json
import logging
import re

_REQUEST_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|unavailable")
_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")


def _request_failure(record: logging.LogRecord) -> dict[str, object] | None:
    """Return the correlation fields of a problem response, if all of them are well formed."""
    request_id: object = getattr(record, "request_id", None)
    status: object = getattr(record, "status", None)
    code: object = getattr(record, "code", None)
    if (
        not isinstance(request_id, str)
        or not _REQUEST_ID.fullmatch(request_id)
        or type(status) is not int
        or not 400 <= status <= 599
        or not isinstance(code, str)
        or not _CODE.fullmatch(code)
    ):
        return None
    return {"request_id": request_id, "status": status, "code": code}


class SafeServerFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # ASGI exceptions can contain request bodies, SQL values, and URLs. The
        # HTTP layer emits sanitized problem details; server logs keep only the
        # status, plus the request ID and code that a problem response carries.
        level = record.levelname.lower()
        failure = _request_failure(record)
        if failure is not None:
            return json.dumps({"event": "request_failed", "level": level, **failure})
        return json.dumps(
            {
                "event": "http_error" if record.levelno >= logging.ERROR else "http_status",
                "level": level,
            }
        )


def server_log_config() -> dict[str, object]:
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"safe": {"()": SafeServerFormatter}},
        "handlers": {
            "server": {"class": "logging.StreamHandler", "formatter": "safe"},
            "null": {"class": "logging.NullHandler"},
        },
        "loggers": {
            # The HTTP layer uses an ordinary logger and does not know this formatter.
            "bunnyui.api": {"handlers": ["server"], "level": "INFO", "propagate": False},
            "uvicorn": {"handlers": ["server"], "level": "INFO", "propagate": False},
            "uvicorn.error": {"handlers": ["server"], "level": "INFO", "propagate": False},
            "uvicorn.access": {"handlers": ["null"], "level": "CRITICAL", "propagate": False},
        },
    }
