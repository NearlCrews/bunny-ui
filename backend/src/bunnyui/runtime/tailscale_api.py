"""The four calls to the Tailscale API that BunnyUI makes, and no others.

The stored token could do far more. Everything it can reach is therefore written out here:
read the token's own expiry date, create a one-time key, read a device, and delete a device.
Verified against the API on December 25, 2026: https://tailscale.com/api
"""

import json
import re
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.client import HTTPException
from typing import Any, cast

from bunnyui.domain.publications import JOIN_KEY_SECONDS, TAG
from bunnyui.runtime.outbound_http import json_object, open_once

API = "https://api.tailscale.com/api/v2"
TIMEOUT_SECONDS = 15.0
MAX_ANSWER = 256 * 1024
_ID = re.compile(r"[A-Za-z0-9]{1,64}")
# The API takes letters, digits, hyphens, and spaces, up to 50 characters.
_DESCRIPTION = "BunnyUI name "


class TailscaleError(Exception):
    """A call failed. The code is stable, and never contains the token or an answer."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Device:
    id: str
    label: str
    tags: tuple[str, ...]


@dataclass(frozen=True)
class Answer:
    status: int
    body: dict[str, Any] = field(repr=False)


type Send = Callable[[str, str, str, dict[str, Any] | None], Answer]


def send(token: str, method: str, path: str, body: dict[str, Any] | None) -> Answer:
    request = urllib.request.Request(
        API + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"User-Agent": "bunny-ui", "Content-Type": "application/json"},
    )
    # An unredirected header also stays out of a proxy's or another host's request.
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        answer = open_once(request, TIMEOUT_SECONDS, MAX_ANSWER)
    except OSError, HTTPException, ValueError:
        raise TailscaleError("unreachable") from None
    return Answer(answer.status, json_object(answer.body))


class TailscaleApi:
    def __init__(self, token: str, send: Send = send) -> None:
        self._token, self._send = token, send

    def __repr__(self) -> str:
        return "TailscaleApi()"

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Answer:
        answer = self._send(self._token, method, path, body)
        if answer.status == 401:
            raise TailscaleError("refused")
        if answer.status == 429 or answer.status >= 500:
            raise TailscaleError("unreachable")
        return answer

    def expiry(self) -> datetime | None:
        """Return when the token itself expires. Its public ID is a part of its text."""
        public_id = "".join(self._token.split("-")[2:3])
        answer = self._call("GET", f"/tailnet/-/keys/{_checked(public_id)}")
        if answer.status != 200 or answer.body.get("invalid") is True:
            raise TailscaleError("refused")
        try:
            return datetime.fromisoformat(str(answer.body["expires"])).astimezone(UTC)
        except KeyError, ValueError:
            return None

    def create_join_key(self, label: str) -> str:
        """Create a key for one device, five minutes, and BunnyUI's own tag."""
        device = {"reusable": False, "ephemeral": False, "preauthorized": True, "tags": [TAG]}
        answer = self._call(
            "POST",
            "/tailnet/-/keys",
            {
                "keyType": "auth",
                "description": (_DESCRIPTION + label)[:50],
                "expirySeconds": JOIN_KEY_SECONDS,
                "capabilities": {"devices": {"create": device}},
            },
        )
        if answer.status == 400 and TAG in str(answer.body.get("message", "")):
            raise TailscaleError("tag_refused")
        key = answer.body.get("key")
        if answer.status != 200 or not isinstance(key, str) or not key.startswith("tskey-auth-"):
            raise TailscaleError("refused")
        return key

    def device(self, device_id: str) -> Device | None:
        answer = self._call("GET", f"/device/{_checked(device_id)}")
        if answer.status == 404:
            return None
        if answer.status != 200:
            raise TailscaleError("refused")
        tags = answer.body.get("tags")
        return Device(
            str(answer.body.get("nodeId", "")),
            str(answer.body.get("name", "")).split(".", 1)[0],
            tuple(map(str, cast(list[object], tags))) if isinstance(tags, list) else (),
        )

    def delete_device(self, device_id: str) -> None:
        """Delete a device that BunnyUI added. Any other one stays, whatever the caller says."""
        device = self.device(device_id)
        if device is None:
            return
        if device.id != device_id or device.tags != (TAG,):
            raise TailscaleError("not_our_device")
        if self._call("DELETE", f"/device/{_checked(device_id)}").status not in {200, 404}:
            raise TailscaleError("refused")


def _checked(value: str) -> str:
    if _ID.fullmatch(value) is None:
        raise TailscaleError("invalid_id")
    return value
