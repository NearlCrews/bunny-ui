"""Opaque keyset cursors for bounded descending timestamp and identity lists."""

import base64
import binascii
import json
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from bunnyui.domain.auth import AuthError


def encode(timestamp: datetime, id: str) -> str:
    body = json.dumps([timestamp.isoformat(), id], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(body).decode().rstrip("=")


def decode(value: str | None) -> tuple[datetime, str] | None:
    if value is None:
        return None
    try:
        if not value or len(value) > 256:
            raise ValueError
        data = json.loads(
            base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        )
        if not isinstance(data, list) or len(cast(list[object], data)) != 2:
            raise ValueError
        timestamp, id = cast(list[object], data)
        if not isinstance(timestamp, str) or not isinstance(id, str) or str(UUID(id)) != id:
            raise ValueError
        parsed = datetime.fromisoformat(timestamp)
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(UTC), id
    except (ValueError, TypeError, OverflowError, binascii.Error) as exc:
        raise AuthError("invalid_cursor", 422) from exc
