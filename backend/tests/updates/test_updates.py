"""What an administrator sees about updates, and when BunnyUI asks."""

import json
import tomllib
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from typing import Any, cast
from uuid import uuid4

import pytest
from bunnyui.api import updates as updates_api
from bunnyui.api.context import Context
from bunnyui.api.errors import DETAILS, install_handlers
from bunnyui.api.middleware import RequestBoundary
from bunnyui.domain.auth import Principal
from bunnyui.domain.release_notes import read_notes
from bunnyui.domain.updates import (
    Release,
    ReleaseList,
    UpdateCheckError,
    UpdateError,
    UpdateProblem,
    UpdateSettings,
    UpdateState,
    is_newer,
    release,
)
from bunnyui.domain.version import VERSION
from bunnyui.services.auth import AuthService
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.services.updates import CHECK_EVERY, LIMITED_WAIT, RETRY_AFTER, UpdateService
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[3]
NOW = datetime(2027, 1, 10, 12, tzinfo=UTC)
ORIGIN = "https://bunny.invalid"
INSTALLED = "0.1.7"


def principal(*permissions: str) -> Principal:
    return Principal("one", "session", "owner", frozenset(permissions))


ADMIN = principal("admin")


def listed(*versions: str, complete: bool = True) -> ReleaseList:
    return ReleaseList(
        tuple(release(version, NOW, read_notes("- Fictional")) for version in versions), complete
    )


class Source:
    def __init__(self, found: ReleaseList) -> None:
        self.found, self.error, self.asked = found, cast(UpdateProblem | None, None), 0

    def releases(self) -> ReleaseList:
        self.asked += 1
        if self.error is not None:
            raise UpdateCheckError(self.error)
        return self.found


class Repository:
    def __init__(self) -> None:
        self.stored = UpdateSettings()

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


def service(
    source: Source | None, clock: Callable[[], datetime] = lambda: NOW, **options: Any
) -> UpdateService:
    return UpdateService(Repository(), source, clock=clock, installed=INSTALLED, **options)


def versions(state: UpdateState) -> list[str]:
    return [found.version for found in state.releases]


def test_every_place_names_the_same_version() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    web = json.loads((ROOT / "package.json").read_text())
    contract = json.loads((ROOT / "contracts/foundation-openapi.json").read_text())
    assert project["project"]["version"] == VERSION
    assert web["version"] == VERSION
    assert contract["info"]["version"] == VERSION


def test_versions_are_compared_as_numbers() -> None:
    assert (
        is_newer("0.1.10", "0.1.9") and is_newer("0.2.0", "0.1.99") and is_newer("1.0.0", "0.9.9")
    )
    assert not is_newer("0.1.7", "0.1.7") and not is_newer("0.1.6", "0.1.7")
    assert not is_newer("0.1.8-rc1", "0.1.7") and not is_newer("", "0.1.7")


def test_all_newer_releases_and_nothing_else() -> None:
    state = service(
        Source(listed("0.1.10", "0.1.9", "0.1.8", "0.1.7", "0.1.6")),
        local_build=False,
        command="cd /fictional && ./deploy/compose.sh update",
    ).state(ADMIN)
    assert versions(state) == ["0.1.10", "0.1.9", "0.1.8"]
    assert state.supported and state.notice and not state.more_releases and not state.local_build
    assert state.installed == INSTALLED
    assert state.checked_at == NOW
    assert state.command == "cd /fictional && ./deploy/compose.sh update"


def test_an_installation_ahead_of_the_releases_gets_no_notice() -> None:
    state = service(Source(listed("0.1.7", "0.1.6"))).state(ADMIN)
    assert state.releases == () and not state.notice and state.checked_at == NOW


def test_notes_that_are_missing_are_named() -> None:
    assert service(Source(listed("0.1.9", "0.1.8", complete=False))).state(ADMIN).more_releases
    for found in (listed("0.1.8", "0.1.7", complete=False), listed("0.1.7", complete=False)):
        assert not service(Source(found)).state(ADMIN).more_releases


def test_it_asks_again_only_after_a_time() -> None:
    now = NOW
    source = Source(listed("0.1.8"))
    target = service(source, lambda: now)
    target.state(ADMIN)
    now += CHECK_EVERY - timedelta(seconds=1)
    target.state(ADMIN)
    assert source.asked == 1
    now += timedelta(seconds=1)
    assert target.state(ADMIN).checked_at == now and source.asked == 2
    # Someone corrected the clock of the computer.
    now = NOW - timedelta(days=1)
    target.state(ADMIN)
    assert source.asked == 3


@pytest.mark.parametrize(
    ("problem", "wait"),
    [
        (UpdateProblem.UNREACHABLE, RETRY_AFTER),
        (UpdateProblem.INVALID, RETRY_AFTER),
        (UpdateProblem.LIMITED, LIMITED_WAIT),
    ],
)
def test_trouble_keeps_what_was_known(problem: UpdateProblem, wait: timedelta) -> None:
    now = NOW
    source = Source(listed("0.1.8"))
    target = service(source, lambda: now)
    target.state(ADMIN)
    source.error = problem
    now += CHECK_EVERY
    state = target.state(ADMIN)
    assert versions(state) == ["0.1.8"] and state.notice
    assert state.problem is problem and state.checked_at == NOW
    now += wait - timedelta(seconds=1)
    target.state(ADMIN)
    assert source.asked == 2
    source.error = None
    now += timedelta(seconds=1)
    assert target.state(ADMIN).problem is None


def test_a_release_that_was_called_back_is_not_offered_anymore() -> None:
    now = NOW
    source = Source(listed("0.1.8", "0.1.7"))
    target = service(source, lambda: now)
    assert target.state(ADMIN).notice
    source.found = listed("0.1.7")
    now += CHECK_EVERY
    state = target.state(ADMIN)
    assert not state.notice and state.releases == ()


def test_a_skip_ends_with_the_next_release() -> None:
    now = NOW
    source = Source(listed("0.1.8"))
    target = service(source, lambda: now)
    state = target.save(ADMIN, 0, True, "0.1.8", "one")
    assert not state.notice and versions(state) == ["0.1.8"] and state.skipped_version == "0.1.8"
    source.found = listed("0.1.9", "0.1.8")
    now += CHECK_EVERY
    assert target.state(ADMIN).notice
    target.save(ADMIN, 1, True, "0.1.9", "two")
    assert target.save(ADMIN, 2, True, None, "three").notice


def test_nothing_is_asked_while_the_check_is_off() -> None:
    source = Source(listed("0.1.8"))
    target = service(source)
    state = target.save(ADMIN, 0, False, None, "one")
    assert source.asked == 0
    assert state.supported and not state.check_enabled and not state.notice
    assert state.releases == () and state.checked_at is None
    assert target.save(ADMIN, 1, True, None, "two").notice and source.asked == 1


def test_the_replay_asks_nobody_and_has_nothing_to_update() -> None:
    target = service(None)
    state = target.state(ADMIN)
    assert not state.supported and not state.notice and not state.check_enabled
    with pytest.raises(UpdateError, match="updates_unavailable"):
        target.save(ADMIN, 0, True, None, "one")


def test_two_callers_make_one_request() -> None:
    entered, answer = Event(), Event()

    class Slow(Source):
        def releases(self) -> ReleaseList:
            found = super().releases()
            entered.set()
            assert answer.wait(5)
            return found

    source = Slow(listed("0.1.8"))
    target = service(source)
    states: list[UpdateState] = []
    threads = [Thread(target=lambda: states.append(target.state(ADMIN))) for _ in range(4)]
    for thread in threads:
        thread.start()
    assert entered.wait(5)
    answer.set()
    for thread in threads:
        thread.join(5)
    assert source.asked == 1
    assert len(states) == 4 and all(state.notice for state in states)


@pytest.mark.parametrize("version", ["latest", "0.1", "0.1.8-rc1", "v0.1.8", "0.1.8 "])
def test_a_skip_names_a_version(version: str) -> None:
    with pytest.raises(UpdateError, match="invalid_version"):
        service(Source(listed())).save(ADMIN, 0, True, version, "one")
    assert "invalid_version" in DETAILS and "updates_unavailable" in DETAILS


# The routes


def client(caller: Principal, target: UpdateService | None) -> TestClient:
    class Access:
        def authenticate(self, _bearer: str | None, _cookie: str | None) -> Principal:
            return caller

    context = Context(
        cast(AuthService, Access()),
        cast(ObservationService, None),
        PluginLoader({}),
        ORIGIN,
        lambda: True,
        True,
        updates=target,
    )
    app = FastAPI()
    app.add_middleware(RequestBoundary, origin=ORIGIN)
    install_handlers(app)
    app.include_router(updates_api.router(context))
    return TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)


def save(web: TestClient, origin: str = ORIGIN, **changes: Any) -> Any:
    return web.put(
        "/api/v1/updates/settings",
        json={"revision": 0, "check_enabled": True, "skipped_version": "0.1.8", **changes},
        headers={"Origin": origin, "Idempotency-Key": str(uuid4())},
    )


def test_the_routes_return_plain_data() -> None:
    found = replace(
        listed("0.1.8").releases[0], notes=read_notes("<b>x</b> [y](https://example.org)")
    )
    web = client(ADMIN, service(Source(ReleaseList((found,)))))
    answer = web.get("/api/v1/updates")
    assert answer.status_code == 200
    (shown,) = answer.json()["releases"]
    assert shown["notes"]["blocks"][0]["spans"] == [
        {"text": "<b>x</b> ", "strong": False, "code": False, "href": None},
        {"text": "y", "strong": False, "code": False, "href": "https://example.org"},
    ]
    assert answer.json()["notice"] is True
    saved = save(web)
    assert saved.status_code == 200
    assert (saved.json()["revision"], saved.json()["notice"]) == (1, False)


def test_only_an_administrator_of_this_origin_sees_or_changes_it() -> None:
    source = Source(listed("0.1.8"))
    others = principal("observe:read", "analysis:use", "history:sql")
    web = client(others, service(source))
    for answer in (web.get("/api/v1/updates"), save(web)):
        assert answer.status_code == 403 and answer.json()["code"] == "permission_denied"
    with pytest.raises(Exception, match="permission_denied"):
        service(source).state(others)
    assert save(client(ADMIN, service(source)), origin="https://other.invalid").status_code == 403
    assert source.asked == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"revision": -1},
        {"check_enabled": "yes"},
        {"skipped_version": "latest"},
        {"skipped_version": "0.1.8" * 10},
        {"other": 1},
    ],
)
def test_a_change_of_another_form_is_refused(changes: dict[str, Any]) -> None:
    assert save(client(ADMIN, service(Source(listed()))), **changes).status_code == 422


def test_a_program_without_updates_says_so() -> None:
    answer = client(ADMIN, None).get("/api/v1/updates")
    assert (answer.status_code, answer.json()["code"]) == (503, "updates_unavailable")


def test_the_address_of_a_release_is_made_here() -> None:
    found: Release = release("0.1.8", NOW, read_notes(""))
    assert found.url == "https://github.com/NearlCrews/bunny-ui/releases/tag/v0.1.8"
