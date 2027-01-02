"""One radio that apps reach through the name of the web page."""

import asyncio
from collections.abc import Iterator
from uuid import uuid4

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.domain.publications import Publication, PublicationError, publication_state
from bunnyui.domain.virtual_nodes import VirtualNode
from bunnyui.domain.web_name import Step, WebNameReport, describe
from bunnyui.ports.publications import PortReport, TailnetReport
from bunnyui.services.publications import PublicationService
from bunnyui.storage.web_name import PostgresWebNameRepository

from backend.tests.api.owner import OwnerApi, owner_client
from backend.tests.commands.test_command_repository import bench
from backend.tests.publications.conftest import Names, names
from backend.tests.publications.test_publisher import SECONDS, Programs, World, play, programs
from backend.tests.virtual_node.test_session_service import free_port

from .test_web_publisher import page

__all__ = ["bench", "names", "programs"]
pytestmark = pytest.mark.integration
ACTOR = "session:fictional-owner"
OWNER, OTHER = "owner@example.com", "other@example.com"
FULL = "bunnyui.fictional.ts.net"


@pytest.fixture
def web(names: Names) -> PostgresWebNameRepository:
    repository = PostgresWebNameRepository(names.bench.database, names.bench.clock)
    repository.save(0, "bunnyui", True, ACTOR, uuid4().hex)
    approve(names, repository, 1, OWNER)
    return repository


def approve(
    names: Names, web: PostgresWebNameRepository, revision: int, account: str | None
) -> None:
    report = WebNameReport("ready", full_name=FULL, account=account)
    web.report(revision, report, names.bench.clock.now)


def use(names: Names, node: VirtualNode, account: str = OWNER) -> Publication:
    return names.repository.create(node.id, None, None, ACTOR, uuid4().hex, account)


def test_one_radio_uses_the_name_for_the_account_that_was_confirmed(
    names: Names, web: PostgresWebNameRepository
) -> None:
    node = names.node()
    with pytest.raises(PublicationError, match="web_name_changed"):
        use(names, node, OTHER)
    item = use(names, node)
    assert (item.label, item.web_account, item.binding_changed) == ("bunnyui", OWNER, False)
    assert [name.id for name in names.nodes.plan().names] == [item.id]
    with pytest.raises(PublicationError, match="publication_label_used"):
        use(names, names.node("Another endpoint", port=4404))
    # It follows the name, and no key can ever make a device for it.
    web.save(1, "ridge", False, ACTOR, uuid4().hex)
    renamed = names.repository.publication(item.id)
    assert (renamed.label, renamed.revision) == ("ridge", 2)
    with pytest.raises(PublicationError, match="revision_conflict"):
        names.repository.record_key(item.id, 2)


def test_without_an_approved_account_nothing_uses_the_name(
    names: Names, web: PostgresWebNameRepository
) -> None:
    approve(names, web, 1, None)
    with pytest.raises(PublicationError, match="web_name_changed"):
        use(names, names.node())


def test_another_account_needs_a_review(names: Names, web: PostgresWebNameRepository) -> None:
    item = use(names, names.node())
    # A sign-in that is going on says nothing yet.
    approve(names, web, 1, None)
    assert not names.repository.publication(item.id).binding_changed
    approve(names, web, 1, OTHER)
    changed = names.repository.publication(item.id)
    assert (changed.binding_changed, changed.web_account) == (True, OTHER)
    assert names.nodes.plan().names == ()
    with pytest.raises(PublicationError, match="binding_review_required"):
        names.save(changed)
    accepted = names.save(changed, accept=True)
    assert (accepted.binding_changed, accepted.web_account) == (False, OTHER)
    # The first account is now the other one.
    approve(names, web, 1, OWNER)
    assert names.repository.publication(item.id).binding_changed


def test_the_port_goes_with_the_name(names: Names, web: PostgresWebNameRepository) -> None:
    item = use(names, names.node())
    web.remove(1, ACTOR, uuid4().hex)
    gone = names.repository.publication(item.id)
    assert gone.retiring_since is not None and gone.revision == 2
    with pytest.raises(PublicationError, match="web_name_changed"):
        use(names, names.node("Another endpoint", port=4404))


@pytest.fixture
def api(names: Names, web: PostgresWebNameRepository) -> Iterator[OwnerApi]:
    service = PublicationService(
        names.repository, names.sealer, names.fingerprinter, names.bench.clock
    )
    with owner_client(names.bench.database, publication_service=service) as client:
        yield OwnerApi(client)


def test_a_request_has_a_label_or_an_account(names: Names, api: OwnerApi) -> None:
    node = {"virtual_node_id": names.node().id}
    for extra in {}, {"label": "ridge", "web_account": OWNER}:
        refused = api.call("POST", "/publications", node | extra)
        assert refused.json()["code"] == "invalid_publication_label"
    made = api.call("POST", "/publications", node | {"web_account": OWNER})
    assert made.status_code == 201 and made.json()["web_account"] == OWNER


def test_a_phone_reaches_the_radio_and_no_token_touches_the_device(
    names: Names, programs: Programs
) -> None:
    async def scenario(w: World) -> None:
        repository = PostgresWebNameRepository(names.bench.database)

        async def ready() -> WebNameReport:
            approved = set[str]()
            async with asyncio.timeout(SECONDS):
                while True:
                    stored = await asyncio.to_thread(repository.web_name)
                    shown = describe(stored, utc_now(), None)
                    link = shown.link.url if shown.link is not None else None
                    # The page shows the link for a moment longer, and it works only once.
                    if shown.step is Step.APPROVE and link is not None and link not in approved:
                        approved.add(link)
                        await w.tailnet.do("approve", link=link)
                    if shown.step is Step.READY:
                        assert stored is not None and stored.report is not None
                        return stored.report
                    await asyncio.sleep(0.05)

        async with page(w):
            await asyncio.to_thread(repository.save, 0, "bunnyui", True, ACTOR, uuid4().hex)
            account = (await ready()).account
            assert account is not None
            node = names.node(port=free_port())
            item = await asyncio.to_thread(use, names, node, account)
            found = await w.becomes(item, "published")
            assert (found.status.full_name, found.device_id) == (FULL, None)
            await w.radio()
            phone, address = await w.tailnet.phone("bunnyui")
            async with phone:
                await phone.handshake()
                sessions = w.server.statuses()[node.id].sessions
                assert {session.address for session in sessions} == {address}
            names.retire(await asyncio.to_thread(w.found, item))
            await w.gone(item)
            assert (await ready()).full_name == FULL

            again = await asyncio.to_thread(use, names, node, account)
            await w.becomes(again, "published")
            await asyncio.to_thread(repository.remove, 1, ACTOR, uuid4().hex)
            await w.gone(again)
            async with asyncio.timeout(SECONDS):
                while await asyncio.to_thread(repository.web_name) is not None:
                    await asyncio.sleep(0.05)
        # A token is stored all the time, and was never used for this name.
        assert await w.tailnet.made("DELETE") == [] and await w.tailnet.made("POST") == []

    play(names, programs, scenario)


def test_a_number_behind_the_name_does_no_harm(
    names: Names, web: PostgresWebNameRepository
) -> None:
    item, now = use(names, names.node()), names.bench.clock.now
    report = TailnetReport("connected", None, "bunnyui-1.fictional.ts.net", True)
    names.repository.report_tailnet({item.id: report}, now)
    names.repository.report_ports({item.id: PortReport(True)}, now)
    assert publication_state(names.repository.publication(item.id), now) == "published"
