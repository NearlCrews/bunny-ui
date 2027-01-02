"""Stand-ins and data that the tests of updates share."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from bunnyui.api import updates as updates_api
from bunnyui.api.context import Context
from bunnyui.api.errors import install_handlers
from bunnyui.api.middleware import RequestBoundary
from bunnyui.domain.auth import Principal
from bunnyui.domain.release_notes import read_notes
from bunnyui.domain.updates import (
    Release,
    UpdateCheckError,
    UpdateError,
    UpdateProblem,
    UpdateRun,
    UpdateSettings,
    release,
)
from bunnyui.services.auth import AuthService
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.services.updates import UpdateService
from fastapi import FastAPI
from fastapi.testclient import TestClient

# The public releases of January 1, 2027, with their notes as GitHub returned them.
PUBLISHED = json.loads((Path(__file__).parent / "releases.json").read_text())


NOW = datetime(2027, 1, 10, 12, tzinfo=UTC)
ORIGIN = "https://bunny.invalid"
INSTALLED = "0.1.7"


def principal(*permissions: str) -> Principal:
    return Principal("one", "session", "owner", frozenset(permissions))


ADMIN = principal("admin")


def listed(*versions: str) -> tuple[Release, ...]:
    return tuple(release(version, NOW, read_notes("- Fictional")) for version in versions)


class Source:
    def __init__(self, found: tuple[Release, ...]) -> None:
        self.found, self.error, self.asked = found, cast(UpdateProblem | None, None), 0

    def releases(self) -> tuple[Release, ...]:
        self.asked += 1
        if self.error is not None:
            raise UpdateCheckError(self.error)
        return self.found


class Repository:
    def __init__(self) -> None:
        self.stored = UpdateSettings()
        self.started: list[str] = []

    def settings(self) -> UpdateSettings:
        return self.stored

    def save(
        self,
        revision: int,
        check_enabled: bool,
        skipped_version: str | None,
        actor: str,
        request_key: str,
    ) -> None:
        assert revision == self.stored.revision
        self.stored = UpdateSettings(revision + 1, check_enabled, skipped_version)

    def record_start(self, version: str, actor: str, request_key: str) -> bool:
        self.started.append(version)
        return True


def service(
    source: Source | None, clock: Callable[[], datetime] = lambda: NOW, **options: Any
) -> UpdateService:
    return UpdateService(Repository(), source, clock=clock, installed=INSTALLED, **options)


class FakeUpdater:
    def __init__(self) -> None:
        self.last: UpdateRun | None = None
        self.refusal: str | None = None
        self.starts = 0

    def run(self) -> UpdateRun | None:
        return self.last

    def start(self) -> None:
        if self.refusal is not None:
            raise UpdateError(self.refusal, 409)
        self.starts += 1
        self.last = UpdateRun("running", NOW, None, None, False)


def client(caller: Principal, target: UpdateService | None) -> TestClient:
    class Access:
        def authenticate(self, _bearer: str | None, _cookie: str | None) -> Principal:
            return caller

    context = Context(
        cast(AuthService, Access()),
        cast(ObservationService, None),
        PluginLoader({}),
        lambda: True,
        updates=target,
    )
    app = FastAPI()
    app.add_middleware(RequestBoundary, origin=ORIGIN)
    install_handlers(app)
    app.include_router(updates_api.router(context))
    return TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)
