"""An owned stand-in for the few parts of the Tailscale API that BunnyUI uses."""

from datetime import UTC, datetime
from threading import Event
from typing import Any
from uuid import uuid4

from bunnyui.domain.publications import TAG
from bunnyui.runtime.tailscale_api import Answer, TailscaleApi, TailscaleError

TOKEN = "tskey-api-kFICTIONAL1CNTRL-notARealSecretValue"
JOIN_KEY = "tskey-auth-kFICTIONAL2CNTRL-notARealSecretValue"
EXPIRES = datetime(2027, 3, 25, 14, 38, 36, tzinfo=UTC)


class FakeTailnet:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.bodies: list[dict[str, Any]] = []
        self.devices: dict[str, dict[str, Any]] = {}
        self.expires: datetime = EXPIRES
        # A test clears this to hold back an answer.
        self.answers = Event()
        self.answers.set()
        self.refuses_token = self.refuses_tag = self.unreachable = False

    def add(self, device_id: str, label: str, *tags: str) -> None:
        self.devices[device_id] = {
            "nodeId": device_id,
            "name": f"{label}.fictional-tailnet.ts.net",
            "tags": list(tags or (TAG,)),
        }

    def api(self, token: str) -> TailscaleApi:
        return TailscaleApi(token, self.send)

    def made(self, method: str) -> list[str]:
        return [path for used, path in self.calls if used == method]

    def send(self, token: str, method: str, path: str, body: dict[str, Any] | None) -> Answer:
        self.calls.append((method, path))
        self.answers.wait(20)
        if self.unreachable:
            raise TailscaleError("unreachable")
        if token != TOKEN or self.refuses_token:
            return Answer(401, {"message": "API token invalid"})
        if method == "POST" and path == "/tailnet/-/keys":
            assert body is not None
            self.bodies.append(body)
            if self.refuses_tag:
                message = f"requested tags [{TAG}] are invalid or not permitted"
                return Answer(400, {"message": message})
            return Answer(200, {"id": uuid4().hex, "key": JOIN_KEY})
        if path == "/tailnet/-/keys/kFICTIONAL1CNTRL":
            return Answer(200, {"expires": self.expires.isoformat().replace("+00:00", "Z")})
        device_id = path.removeprefix("/device/")
        if device_id not in self.devices:
            return Answer(404, {"message": "no such device"})
        if method == "DELETE":
            del self.devices[device_id]
            return Answer(200, {})
        return Answer(200, self.devices[device_id])
