"""The web name in the database, over the HTTP API, and in the hands of the keeper."""

import asyncio
import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.publications import PublicationError
from bunnyui.domain.web_name import SIGN_IN_PERIOD, WebNameError, WebNameReport
from bunnyui.runtime.publication_keeper import Keeper, follow
from bunnyui.runtime.qr_code import draw_qr_code
from bunnyui.runtime.web_name_keeper import WebNameKeeper
from bunnyui.services.web_name import WebNameService
from bunnyui.storage.accounts import Account
from bunnyui.storage.analysis_names import read_names
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.migrations import migrate
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.web_name import PostgresWebNameRepository
from bunnyui.storage.web_name_tables import WebNameStatusRow
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from backend.tests.api.owner import OwnerApi, owner_client
from backend.tests.commands.test_command_repository import Bench, bench
from backend.tests.data.test_migrations import empty_schema, schema_tables
from backend.tests.evidence.support import downgrade
from backend.tests.publications.conftest import Names, names
from backend.tests.sql_workspace.test_limits import recorded_statements

__all__ = ["bench", "names"]
pytestmark = pytest.mark.integration
ACTOR = "session:fictional-owner"
LINK = "https://login.tailscale.com/a/fictional1"
FULL = "bunnyui.fictional.ts.net"
WAITING = WebNameReport("waiting_for_approval", sign_in_url=LINK)


@pytest.fixture
def repository(bench: Bench) -> PostgresWebNameRepository:
    return PostgresWebNameRepository(bench.database, bench.clock)


def save(
    repository: PostgresWebNameRepository,
    revision: int = 0,
    label: str = "bunnyui",
    sign_in: bool = True,
) -> None:
    repository.save(revision, label, sign_in, ACTOR, uuid4().hex)


def audited(bench: Bench) -> list[tuple[str, str]]:
    with bench.database.session() as session:
        rows = session.scalars(select(AuditRow).order_by(AuditRow.id))
        return [(row.action, row.result) for row in rows if row.action.startswith("web_name")]


def test_a_name_from_its_first_press_to_its_end(
    bench: Bench, repository: PostgresWebNameRepository
) -> None:
    assert repository.web_name() is None
    for _ in range(2):
        # The second one is the same request again.
        repository.save(0, "bunnyui", True, ACTOR, "one-key")
    stored = repository.wanted()
    assert stored is not None and (stored.revision, stored.label) == (1, "bunnyui")
    assert stored.press(bench.epoch, bench.clock.now) == 1
    with pytest.raises(WebNameError, match="revision_conflict"):
        save(repository, 0)

    save(repository, 1, "ridge", sign_in=False)
    stored = repository.wanted()
    assert stored is not None and (stored.revision, stored.label) == (2, "ridge")
    assert stored.press(bench.epoch, bench.clock.now) == 1

    expires = bench.clock.now + timedelta(days=180)
    ready = WebNameReport("ready", None, FULL, None, expires, None, "owner@example.com")
    repository.report(1, WAITING, bench.clock.now)
    assert repository.web_name() == stored
    repository.report(2, WAITING, bench.clock.now)
    repository.report(2, ready, bench.clock.now)
    stored = repository.web_name()
    assert stored is not None
    assert (stored.report, stored.observed_at) == (ready, bench.clock.now)

    # A change forgets what was true before it, such as a link.
    repository.report(2, WAITING, bench.clock.now)
    repository.remove(2, ACTOR, "another-key")
    stored = repository.web_name()
    assert stored is not None and stored.report == WebNameReport("connecting")
    for change in (lambda: save(repository, 3), lambda: repository.remove(3, ACTOR, "key")):
        with pytest.raises(WebNameError, match="web_name_removing"):
            change()
    repository.finish(2, bench.epoch)
    repository.finish(3, str(uuid4()))
    assert repository.web_name() is not None
    repository.finish(3, bench.epoch)
    assert repository.web_name() is None
    assert audited(bench) == [
        ("web_name.save", "sign_in"),
        ("web_name.save", "renamed"),
        ("web_name.remove", "removing"),
        ("web_name.finish", "removed"),
    ]


def test_the_page_and_a_radio_never_share_a_name(
    names: Names, repository: PostgresWebNameRepository
) -> None:
    names.add(names.node(), "ridge")
    assert repository.label_used("ridge") and not repository.label_used("bunnyui")
    with pytest.raises(WebNameError, match="web_name_used"):
        save(repository, 0, "ridge")
    save(repository)
    with pytest.raises(PublicationError, match="publication_label_used"):
        names.add(names.node("Another endpoint", port=4404), "bunnyui")


def test_a_replay_has_no_name(bench: Bench, repository: PostgresWebNameRepository) -> None:
    save(repository)
    with bench.database.session() as session:
        session.get_one(RuntimeState, 1).fixture_mode = True
    assert repository.wanted() is None
    with pytest.raises(WebNameError, match="fixture_source_active"):
        save(repository, 1)


def test_a_private_name_never_leaves_for_a_model(
    bench: Bench, repository: PostgresWebNameRepository
) -> None:
    def known() -> set[str]:
        with (
            recorded_statements(bench.database.engine) as queries,
            bench.database.session() as session,
        ):
            found = {item.name for item in read_names(session)}
        assert len([query for query in queries if "FROM web_name" in query]) == 1
        return found

    save(repository)
    repository.report(
        1, replace(WAITING, full_name=FULL, account="owner@example.com"), bench.clock.now
    )
    # The usual label is the name of this program, and hides nothing.
    found = known()
    assert found >= {FULL, "owner@example.com"} and "bunnyui" not in found
    save(repository, 1, "smith-house")
    with bench.database.session() as session:
        session.delete(session.get_one(WebNameStatusRow, 1))
    assert "smith-house" in known()


def test_the_migration_adds_its_tables_and_goes_back(bench: Bench) -> None:
    with empty_schema(bench.database) as (candidate, schema):
        migrate(candidate, "20270101_35")
        earlier = schema_tables(candidate, schema)
        migrate(candidate)
        assert schema_tables(candidate, schema) - earlier == {"web_name", "web_name_status"}
        with pytest.raises(IntegrityError), candidate.session() as session:
            session.execute(text("INSERT INTO web_name (id, revision, label) VALUES (2, 1, 'a')"))
        downgrade(candidate, "20270101_35")
        assert schema_tables(candidate, schema) == earlier


def test_the_worker_reads_no_link(bench: Bench) -> None:
    with bench.database.session() as session:
        for table in "web_name", "web_name_status":
            for operation in "SELECT", "INSERT", "UPDATE", "DELETE":
                assert not session.scalar(
                    text("SELECT has_table_privilege(:account, :table, :operation)"),
                    {"account": Account.WORKER.value, "table": table, "operation": operation},
                )


# Over HTTP


@pytest.fixture
def api(bench: Bench, repository: PostgresWebNameRepository) -> Iterator[OwnerApi]:
    service = WebNameService(repository, draw_qr_code, available=True, clock=bench.clock)
    with owner_client(bench.database, web_name_service=service) as client:
        yield OwnerApi(client)


def test_the_page_gets_the_link_and_a_program_does_not(
    bench: Bench, api: OwnerApi, repository: PostgresWebNameRepository
) -> None:
    first = api.call("GET", "/web-name")
    assert first.status_code == 200 and first.headers["cache-control"] == "no-store"
    assert (first.json()["step"], first.json()["label"]) == ("new", "bunnyui")
    pressed = {"revision": 0, "label": "bunnyui", "sign_in": True}
    saved = api.call("PUT", "/web-name", pressed)
    assert saved.status_code == 200 and saved.json()["step"] == "wait"
    repository.report(1, WAITING, bench.clock.now)
    link = api.call("GET", "/web-name")
    assert link.json()["link"]["url"] == LINK
    assert link.headers["cache-control"] == "no-store"

    program = api.credential("admin")
    for method, path, value in (
        ("GET", "/web-name", None),
        ("GET", "/web-name/qr", None),
        ("PUT", "/web-name", pressed),
        ("DELETE", "/web-name?revision=1", None),
    ):
        refused = api.call(method, path, value, program)
        assert (refused.status_code, refused.json()["code"]) == (403, "browser_session_required")
        assert LINK not in refused.text

    assert api.call("GET", "/web-name/qr").json()["code"] == "web_name_not_ready"
    repository.report(1, WebNameReport("ready", None, FULL), bench.clock.now)
    code = api.call("GET", "/web-name/qr")
    assert code.status_code == 200 and code.headers["content-type"] == "image/svg+xml"
    assert code.headers["cache-control"] == "no-store"
    assert api.call("GET", "/web-name").json()["address"] == f"https://{FULL}"
    assert api.call("PUT", "/web-name", pressed).json()["code"] == "revision_conflict"
    left = api.call("DELETE", "/web-name?revision=1").json()
    assert (left["step"], left["address"]) == ("leave", None)


# The keeper


class Publisher:
    """It follows the plan, and says what a test wants it to say."""

    def __init__(self) -> None:
        self.plans: list[dict[str, Any]] = []
        self.report: dict[str, Any] = {"state": "sign_in"}

    async def run(self, path: Path) -> None:
        reader, writer = await asyncio.open_unix_connection(str(path))

        async def read() -> None:
            while line := await reader.readline():
                self.plans.append(json.loads(line)["plan"])

        reading = asyncio.create_task(read())
        try:
            while not reading.done():
                message: dict[str, Any] = {"names": []}
                if self.plans and (web := self.plans[-1].get("web")):
                    message["web"] = {"revision": web["revision"], **self.report}
                writer.write(json.dumps(message).encode() + b"\n")
                await asyncio.sleep(0.02)
        finally:
            reading.cancel()
            writer.close()


async def eventually(met: Any) -> None:
    async with asyncio.timeout(20):
        while not await asyncio.to_thread(met):
            await asyncio.sleep(0.02)


def test_the_keeper_passes_on_a_press_and_stores_what_the_publisher_says(
    names: Names, repository: PostgresWebNameRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bunnyui.runtime.publication_keeper.PLAN_SECONDS", 0.05)
    clock = names.bench.clock

    def said() -> WebNameReport | None:
        stored = repository.web_name()
        return stored.report if stored is not None else None

    async def scenario(path: Path, publisher: Publisher) -> None:
        await eventually(lambda: bool(publisher.plans))
        assert "web" not in publisher.plans[-1]
        await asyncio.to_thread(save, repository)
        await eventually(lambda: said() == WebNameReport("sign_in"))
        assert publisher.plans[-1]["web"] == {
            "revision": 1,
            "label": "bunnyui",
            "state": "open",
            "sign_in": 1,
        }
        publisher.report = {"state": "waiting_for_approval", "sign_in_url": LINK}
        await eventually(lambda: said() == WAITING)
        # Another page than the one of Tailscale never gets into the database.
        publisher.report = {"state": "waiting_for_approval", "sign_in_url": "https://evil.example/"}
        await eventually(lambda: said() == WebNameReport("waiting_for_approval"))
        clock.now += SIGN_IN_PERIOD
        await eventually(lambda: publisher.plans[-1]["web"]["sign_in"] == 0)

        await asyncio.to_thread(repository.remove, 1, ACTOR, uuid4().hex)
        publisher.report = {"state": "off", "removed": True}
        await eventually(lambda: repository.web_name() is None)
        await eventually(lambda: "web" not in publisher.plans[-1])

    async def run() -> None:
        stop = Event()
        with TemporaryDirectory(prefix="bunny-") as directory:
            path = Path(directory) / "control.sock"
            keeper = Keeper(
                names.repository,
                lambda _access: "",
                clock=clock,
                web=WebNameKeeper(repository, clock),
            )
            server = await asyncio.start_unix_server(keeper.serve, str(path))
            following = asyncio.create_task(follow(keeper, stop, path))
            publisher = Publisher()
            serving = asyncio.create_task(publisher.run(path))
            try:
                await scenario(path, publisher)
                # Without the publisher, the page must not show an old link.
                await asyncio.to_thread(save, repository)
                serving.cancel()
                await eventually(lambda: said() == WebNameReport("unavailable", "publisher_absent"))
            finally:
                stop.set()
                serving.cancel()
                await following
                keeper.close()
                server.close()

    asyncio.run(run())
