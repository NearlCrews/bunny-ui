"""Saved names, their limits, and what each process may record about them."""

from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from bunnyui.domain.pages import selection_fingerprint
from bunnyui.domain.publications import (
    MAX_PUBLICATIONS,
    Binding,
    Publication,
    PublicationError,
    PublicationStatus,
    access_key,
    publication_label,
    publication_state,
)
from bunnyui.domain.virtual_nodes import VirtualNodeError
from bunnyui.ports.publications import PortReport, TailnetReport
from bunnyui.storage.accounts import Account
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.migrations import migrate
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.source_tables import RequestRow, SourceConfigurationRow
from process_accounts import Accounts
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import ProgrammingError

from backend.tests.commands.test_command_repository import (
    OTHER_SOURCE,
    RADIO_NODE,
    SOURCE,
    START,
)
from backend.tests.evidence.support import downgrade
from backend.tests.sql_workspace.test_limits import recorded_statements

from .conftest import ACTOR, Names
from .support import TOKEN

FULL = "ht-fictional.fictional-tailnet.ts.net"
CONNECTED = TailnetReport("connected", None, FULL, True)


@pytest.mark.parametrize("label", ["HT-Ridge ", "a", "9lives", "x" * 40])
def test_a_label_is_one_dns_label(label: str) -> None:
    assert publication_label(label) == label.strip().lower()


@pytest.mark.parametrize("label", ["", "-a", "a-", "a.b", "a_b", "ä", "x" * 41, "a b"])
def test_any_other_label_is_refused(label: str) -> None:
    with pytest.raises(PublicationError, match="invalid_publication_label"):
        publication_label(label)


@pytest.mark.parametrize(
    "value", ["", "tskey-auth-kOne-secret", "tskey-client-kOne-secret", TOKEN + " x", "x" * 300]
)
def test_only_an_access_token_can_be_stored(value: str) -> None:
    assert access_key(f" {TOKEN}\n") == TOKEN
    with pytest.raises(PublicationError, match="invalid_access_key") as caught:
        access_key(value)
    assert "secret" not in str(caught.value)


def test_the_state_claims_no_more_than_its_weakest_fact() -> None:
    status = PublicationStatus("connected", None, FULL, True, 0, START)
    item = Publication("id", 1, "node", "ht-fictional", True, Binding(SOURCE, RADIO_NODE))
    good = replace(item, status=status)
    for changed, state in (
        (item, "starting"),
        (good, "published"),
        (replace(good, wanted=False), "off"),
        (replace(good, binding_changed=True), "binding_changed"),
        (replace(good, retiring_since=START), "retiring"),
        (replace(good, status=replace(status, port_open=False)), "port_closed"),
        (replace(good, status=replace(status, full_name=None)), "port_closed"),
        (replace(good, status=replace(status, full_name="ht-fictional-1.x")), "name_conflict"),
        (replace(good, status=replace(status, tailnet="removed")), "removed"),
    ):
        assert publication_state(changed, START) == state
    assert publication_state(good, START + timedelta(seconds=31)) == "unknown"


@pytest.mark.integration
def test_an_exact_retry_creates_one_name(names: Names) -> None:
    node, key = names.node(), uuid4().hex
    first = names.repository.create(node.id, "ht-one", None, ACTOR, key)
    assert names.repository.create(node.id, "ht-one", None, ACTOR, key) == first
    # Replay the three-element request saved by 0.1.6.
    with names.bench.database.session() as session:
        row = session.get(RequestRow, "publication.create:" + selection_fingerprint([ACTOR, key]))
        assert row is not None
        row.fingerprint = selection_fingerprint([node.id, "ht-one", None])
    assert names.repository.create(node.id, "ht-one", None, ACTOR, key) == first
    with names.bench.database.session() as session:
        created = select(AuditRow.target_id).where(AuditRow.action == "publication.create")
        assert session.scalars(created).all() == [first.id]
    assert names.repository.publications() == (first,)
    assert first.binding == Binding(SOURCE, RADIO_NODE) and first.device_id is None


@pytest.mark.integration
def test_ordinary_names_skip_the_web_account(names: Names, app_engine: Engine) -> None:
    item = names.add(names.node())
    with recorded_statements(app_engine) as queries:
        assert names.repository.publications() == (item,)
        assert len(queries) == 2  # The publication and its present binding.
        names.save(item)
    assert not any("web_name_status" in query for query in queries)


@pytest.mark.integration
def test_a_virtual_node_has_one_name_or_a_name_and_its_replacement(names: Names) -> None:
    one, two = names.node(), names.node("Second", port=4404)
    first = names.add(one, "ht-one")
    for node, label, older, code in (
        (two, "ht-one", None, "publication_label_used"),
        (one, "ht-new", None, "virtual_node_already_published"),
        (two, "ht-new", first, "publication_not_found"),
        (replace(one, id="unknown"), "ht-new", None, "virtual_node_not_found"),
    ):
        with pytest.raises(PublicationError, match=code):
            names.add(node, label, older)
    second = names.add(one, "ht-two", first)
    assert second.replaces_id == first.id
    with pytest.raises(PublicationError, match="name_change_in_progress"):
        names.add(one, "ht-three", second)


@pytest.mark.integration
def test_the_number_of_names_is_limited(names: Names) -> None:
    nodes = [names.node(f"Node {number}", port=5000 + number) for number in range(8)]
    pairs = [
        (first := names.add(node, node.id), names.add(node, f"n-{node.id}", first))
        for node in nodes
    ]
    assert 2 * len(pairs) == MAX_PUBLICATIONS
    node, (first, newer) = nodes[0], pairs[0]
    # A name that is leaving still counts, because its device still exists.
    names.retire(first, accept=True)
    with pytest.raises(PublicationError, match="publication_limit"):
        names.add(node, "ht-last", newer)


@pytest.mark.integration
def test_an_old_name_leaves_only_when_the_new_one_was_used_or_a_person_accepts(
    names: Names,
) -> None:
    first = names.add(names.node(), "ht-one")
    second = names.add(names.nodes.nodes()[0], "ht-two", first)
    with pytest.raises(PublicationError, match="replacement_unproven"):
        names.retire(first)
    names.repository.report_ports(
        {second.id: PortReport(True, 1, names.bench.clock.now)}, names.bench.clock.now
    )
    names.retire(first)
    old = names.repository.publication(first.id)
    assert old.retiring_since == names.bench.clock.now and old.revision == 2
    for change in (names.save, names.retire):
        with pytest.raises(PublicationError, match="publication_retiring"):
            change(old)
    epoch = names.repository.plan().epoch
    assert not names.repository.finish(first.id, "deleted", "epoch-of-another-database", None)
    # A device that joined in the meantime must be deleted first.
    assert not names.repository.finish(first.id, "deleted", epoch, "nOTHERCNTRL")
    assert names.repository.finish(first.id, "deleted", epoch, None)
    assert not names.repository.finish(first.id, "deleted", epoch, None)
    # The new name no longer mentions the old one, and the old label is free again.
    assert names.repository.publication(second.id).replaces_id is None
    names.add(names.nodes.nodes()[0], "ht-one", second)


@pytest.mark.integration
@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_two_people_cannot_delete_both_names(names: Names, order: tuple[int, int]) -> None:
    old = names.add(names.node(), "ht-one")
    pair = old, names.add(names.nodes.nodes()[0], "ht-two", old)
    leaves, stays = (pair[index] for index in order)
    names.retire(leaves, accept=True)
    with pytest.raises(PublicationError, match="other_name_retiring"):
        names.retire(stays, accept=True)
    assert names.repository.finish(leaves.id, "never_joined", names.repository.plan().epoch, None)
    # The name that is left can be deleted on its own.
    names.retire(stays)


@pytest.mark.integration
def test_the_new_name_can_leave_instead(names: Names) -> None:
    first = names.add(names.node(), "ht-one")
    second = names.add(names.nodes.nodes()[0], "ht-two", first)
    names.retire(second)
    assert names.repository.finish(second.id, "never_joined", names.repository.plan().epoch, None)
    assert [item.label for item in names.repository.publications()] == ["ht-one"]


@pytest.mark.integration
def test_another_radio_behind_a_name_needs_a_review(names: Names) -> None:
    node = names.node()
    item = names.add(node)
    names.nodes.save(node.id, 1, replace(node.settings, source_id=OTHER_SOURCE), ACTOR, uuid4().hex)
    changed = names.repository.publication(item.id)
    assert changed.binding_changed and changed.binding.source_id == SOURCE
    # Until then, no app reaches the other radio through this name.
    assert names.nodes.plan().names == ()
    with pytest.raises(PublicationError, match="binding_review_required"):
        names.save(changed)
    assert not names.save(changed, wanted=False).wanted
    accepted = names.save(names.repository.publication(item.id), accept=True)
    assert accepted.binding.source_id == OTHER_SOURCE and not accepted.binding_changed
    assert [name.id for name in names.nodes.plan().names] == [item.id]


@pytest.mark.integration
def test_a_radio_that_was_replaced_is_another_radio(names: Names) -> None:
    item = names.add(names.node())
    with names.bench.database.session() as session:
        row = session.get(SourceConfigurationRow, SOURCE)
        assert row is not None
        row.settings = {**row.settings, "expected_node_id": "!0badcafe"}
    assert names.repository.publication(item.id).binding_changed


@pytest.mark.integration
def test_a_named_virtual_node_cannot_be_deleted(names: Names) -> None:
    node = names.node(enabled=False)
    item = names.add(node)
    with pytest.raises(VirtualNodeError, match="virtual_node_published"):
        names.nodes.delete(node.id, 1, ACTOR, uuid4().hex)
    names.retire(item)
    names.repository.finish(item.id, "never_joined", names.repository.plan().epoch, None)
    names.nodes.delete(node.id, 1, ACTOR, uuid4().hex)


@pytest.mark.integration
def test_both_reports_decide_whether_the_port_is_open(names: Names) -> None:
    node, now = names.node(), START
    item = names.add(node)
    assert names.repository.publication(item.id).status == PublicationStatus()
    names.repository.report_tailnet({item.id: CONNECTED, "unknown": CONNECTED}, now)
    status = names.repository.publication(item.id).status
    assert (status.tailnet, status.full_name, status.port_open) == ("connected", FULL, False)
    names.repository.report_ports({item.id: PortReport(True, 2)}, now - timedelta(seconds=20))
    status = names.repository.publication(item.id).status
    assert status.port_open and status.sessions == 2
    # The older of the two reports says how old the whole statement is.
    assert status.observed_at == now - timedelta(seconds=20)
    names.nodes.save(node.id, 1, replace(node.settings, enabled=False), ACTOR, uuid4().hex)
    status = names.repository.publication(item.id).status
    assert (status.port_open, status.sessions, status.observed_at) == (False, 0, now)


@pytest.mark.integration
def test_a_service_crash_clears_ports_but_preserves_tailnet_and_last_use(names: Names) -> None:
    item = names.add(names.node())
    names.repository.report_tailnet({item.id: CONNECTED}, START)
    names.repository.report_ports({item.id: PortReport(True, 2, START)}, START)
    names.repository.report_ports({}, START + timedelta(seconds=1))
    shown = names.repository.publication(item.id)
    assert shown.status.tailnet == "connected" and shown.last_app_at == START
    assert not shown.status.port_open and shown.status.sessions == 0


@pytest.mark.integration
def test_the_latest_use_never_moves_back(names: Names) -> None:
    item = names.add(names.node())
    for moment in (START, START - timedelta(minutes=5)):
        names.repository.report_ports({item.id: PortReport(True, 1, moment)}, START)
    assert names.repository.publication(item.id).last_app_at == START


@pytest.mark.integration
def test_a_replaced_key_keeps_its_own_state(names: Names) -> None:
    names.store_key()
    names.store_key()
    names.repository.report_access_key(1, "refused", None, START)
    assert names.repository.access_key().state == "unchecked"
    names.repository.report_access_key(2, "valid", START, START)
    stored = names.repository.access_key()
    assert (stored.stored, stored.state, stored.expires_at) == (True, "valid", START)
    names.repository.store_access_key(None, "deleted", 2, ACTOR, uuid4().hex)
    deleted = names.repository.access_key()
    assert (deleted.stored, deleted.revision, deleted.state) == (False, 3, "missing")
    assert names.repository.sealed_access_key().secret is None
    with pytest.raises(PublicationError, match="revision_conflict"):
        names.repository.store_access_key(None, "deleted", 2, ACTOR, uuid4().hex)


@pytest.mark.integration
def test_only_the_connectors_can_read_the_sealed_key(
    names: Names, process_accounts: Accounts
) -> None:
    names.store_key()
    statement = text("SELECT secret_ciphertext FROM tailscale_access")
    owner = names.bench.database.engine
    with process_accounts.database(owner, Account.CONNECTORS).session() as session:
        sealed = bytes(session.scalars(statement).one())
    assert TOKEN.encode() not in sealed
    for account in (Account.APP, Account.WORKER):
        with (
            pytest.raises(ProgrammingError, match="permission denied"),
            process_accounts.database(owner, account).session() as session,
        ):
            session.execute(statement)


@pytest.mark.integration
def test_a_device_is_remembered_with_its_revision(names: Names) -> None:
    item = names.add(names.node())
    # No key was made, so this device is not ours and must never be deleted.
    names.repository.record_device(item.id, "nOTHERCNTRL", 1)
    assert names.repository.publication(item.id).device_id is None
    with pytest.raises(PublicationError, match="revision_conflict"):
        names.repository.record_key(item.id, 2)
    names.repository.record_key(item.id, 1)
    assert names.repository.plan().keyed == {item.id}
    for revision in (1, 1, 2):
        names.repository.record_device(item.id, "nOURSCNTRL", revision)
    assert names.repository.publication(item.id).device_id == "nOURSCNTRL"
    assert names.repository.plan().connected == {item.id: 2}
    # One key is one device.
    names.repository.record_device(item.id, "nOTHERCNTRL", 3)
    names.repository.record_device("unknown", "nOURSCNTRL", 1)
    assert names.repository.publication(item.id).device_id == "nOURSCNTRL"
    assert names.repository.plan().keyed == frozenset()
    with names.bench.database.session() as session:
        rows = session.scalars(select(AuditRow).order_by(AuditRow.id)).all()
        assert [row.result for row in rows if row.action == "publication.device"] == ["added"]
        # An audit record is no place for the name of a private network.
        assert not [row for row in rows if "ht-fictional" in f"{row.target_id} {row.result}"]


@pytest.mark.integration
def test_the_fixture_publishes_nothing(names: Names) -> None:
    names.add(names.node())
    other = names.node("Second", port=4404)
    with names.bench.database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.fixture_mode = True
    assert names.repository.plan().publications == ()
    with pytest.raises(PublicationError, match="fixture_source_active"):
        names.add(other, "ht-two")


@pytest.mark.integration
def test_a_downgrade_does_not_forget_devices_that_stay_in_tailscale(names: Names) -> None:
    item = names.add(names.node())
    with pytest.raises(RuntimeError, match="published names prevent this downgrade"):
        downgrade(names.bench.database, "20261225_18")
    names.retire(item)
    names.repository.finish(item.id, "never_joined", names.repository.plan().epoch, None)
    downgrade(names.bench.database, "20261225_18")
    migrate(names.bench.database)
