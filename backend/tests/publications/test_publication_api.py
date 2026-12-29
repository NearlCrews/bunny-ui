"""Who may see and change names and the stored key through the HTTP API."""

import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.ports.publications import PortReport, TailnetReport
from bunnyui.services.publications import PublicationService
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.models import Base
from sqlalchemy import select, text

from backend.tests.api.owner import OwnerApi, owner_client

from .conftest import Names
from .support import TOKEN

pytestmark = pytest.mark.integration
FULL = "ht-fictional.fictional-tailnet.ts.net"
KEY_PATH = "/integrations/tailscale"
EVERY = ("observe:read", "admin", "radio:command", "messages:read", "messages:send")
CONNECTED = TailnetReport("connected", None, FULL, True)
SECRET = TOKEN.rsplit("-", 1)[1]


@dataclass
class Api(OwnerApi):
    names: Names

    def create(self, label: str = "ht-fictional", **changes: Any) -> Any:
        node = changes.pop("node", None) or self.names.node()
        return self.call(
            "POST", "/publications", {"virtual_node_id": node.id, "label": label, **changes}
        )


@pytest.fixture
def api(names: Names) -> Iterator[Api]:
    service = PublicationService(
        names.repository, names.sealer, names.fingerprinter, names.bench.clock
    )
    with owner_client(names.bench.database, publication_service=service) as client:
        yield Api(client, names)


def code(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


def test_a_name_from_its_first_step_to_its_last(api: Api) -> None:
    created = api.create("HT-Fictional")
    assert created.status_code == 201, created.text
    item = created.json()
    assert (item["label"], item["state"], item["wanted"]) == ("ht-fictional", "starting", True)
    now, path = api.names.bench.clock.now, f"/publications/{item['id']}"
    api.names.repository.report_tailnet(
        {item["id"]: TailnetReport("connected", None, FULL, True)}, now
    )
    api.names.repository.report_ports({item["id"]: PortReport(True, 1, now)}, now)
    (shown,) = api.call("GET", "/publications").json()
    assert (shown["state"], shown["status"]["full_name"]) == ("published", FULL)
    assert shown["last_app_at"] is not None
    off = api.call("PUT", path, {"revision": 1, "wanted": False}).json()
    assert (off["state"], off["status"]["port_open"]) == ("off", False)
    assert code(api.call("PUT", path, {"revision": 1, "wanted": True})) == (
        409,
        "revision_conflict",
    )
    assert api.call("DELETE", f"{path}?revision=2").status_code == 204
    assert api.call("GET", "/publications").json()[0]["state"] == "retiring"


def test_a_change_of_name_needs_proof_or_a_clear_decision(api: Api) -> None:
    node = api.names.node()
    first = api.create("ht-one", node=node).json()
    assert code(api.create("ht-two", node=node)) == (409, "virtual_node_already_published")
    assert api.create("ht-two", node=node, replaces_id=first["id"]).status_code == 201
    path = f"/publications/{first['id']}?revision=1"
    assert code(api.call("DELETE", path)) == (409, "replacement_unproven")
    assert api.call("DELETE", path + "&accept_unproven=true").status_code == 204


def test_an_old_report_is_not_shown_as_the_present(api: Api) -> None:
    item = api.create().json()
    now = api.names.bench.clock.now
    api.names.repository.report_tailnet(
        {item["id"]: TailnetReport("connected", None, FULL, True)}, now
    )
    api.names.repository.report_ports({item["id"]: PortReport(True, 3)}, now)
    api.names.bench.clock.advance(31)
    (shown,) = api.call("GET", "/publications").json()
    assert (shown["state"], shown["status"]["port_open"], shown["status"]["sessions"]) == (
        "unknown",
        False,
        0,
    )


def test_a_reader_sees_the_state_and_no_private_name(api: Api) -> None:
    item = api.create().json()
    now = api.names.bench.clock.now
    api.names.join(api.names.repository.publication(item["id"]), "nOURSCNTRL")
    api.names.repository.report_tailnet(
        {item["id"]: TailnetReport("connected", None, FULL, True)}, now
    )
    response = api.call("GET", "/publications", headers=api.credential("observe:read"))
    (shown,) = response.json()
    assert shown["state"] == "port_closed" and shown["virtual_node_id"]
    assert not [word for word in ("ht-fictional", "ts.net", "nOURS") if word in response.text]


@pytest.mark.parametrize("missing", ["admin", "radio:command", "messages:read", "messages:send"])
def test_publishing_needs_every_permission_that_an_app_receives(api: Api, missing: str) -> None:
    item, node = api.create().json(), api.names.node("Second", port=4404)
    headers = api.credential(*(scope for scope in EVERY if scope != missing))
    path = f"/publications/{item['id']}"
    create = {"virtual_node_id": node.id, "label": "ht-two"}
    for response in (
        api.call("POST", "/publications", create, headers),
        api.call("PUT", path, {"revision": 1, "wanted": True}, headers),
    ):
        assert response.status_code == 403, response.text
    # Turning a name off gives nobody anything, so it needs less.
    off = api.call("PUT", path, {"revision": 1, "wanted": False}, headers)
    assert off.status_code == (403 if missing in {"admin", "radio:command"} else 200)


def test_only_an_administrator_manages_the_stored_key(api: Api) -> None:
    headers = api.credential("observe:read", "radio:command", "messages:read", "messages:send")
    for method, path, value in (
        ("GET", KEY_PATH, None),
        ("PUT", KEY_PATH, {"revision": 0, "key": TOKEN}),
        ("DELETE", KEY_PATH + "?revision=0", None),
    ):
        assert api.call(method, path, value, headers).status_code == 403


def test_the_stored_key_never_returns(api: Api, caplog: pytest.LogCaptureFixture) -> None:
    empty = api.call("GET", KEY_PATH).json()
    assert (empty["stored"], empty["state"], empty["revision"]) == (False, "missing", 0)
    retry = str(uuid4())
    body, seen = {"revision": 0, "key": f" {TOKEN}\n"}, list[str]()
    first = api.call("PUT", KEY_PATH, body, key=retry)
    assert first.status_code == 200 and first.json()["state"] == "unchecked"
    # The same request again stores nothing new, and another key under it is refused.
    assert api.call("PUT", KEY_PATH, body, key=retry).json() == first.json()
    changed = {"revision": 0, "key": TOKEN + "x"}
    seen.append(api.call("PUT", KEY_PATH, changed, key=retry).text)
    for value in ("tskey-auth-kOne-" + SECRET, SECRET, "", TOKEN * 9):
        refused = api.call("PUT", KEY_PATH, {"revision": 1, "key": value})
        assert refused.status_code == 422
        seen.append(refused.text)
    seen += [first.text, api.call("GET", KEY_PATH).text, caplog.text]
    with api.names.bench.database.session() as session:
        for table in Base.metadata.sorted_tables:
            seen += [str(row) for row in session.execute(text(f"SELECT * FROM {table.name}"))]
    assert SECRET not in "".join(seen)
    deleted = api.call("DELETE", KEY_PATH + "?revision=1").json()
    assert (deleted["stored"], deleted["revision"]) == (False, 2)


def test_every_change_leaves_a_record_without_the_name(api: Api) -> None:
    item = api.create().json()
    path = f"/publications/{item['id']}"
    api.call("PUT", path, {"revision": 1, "wanted": False})
    api.call("DELETE", path + "?revision=2")
    api.call("PUT", KEY_PATH, {"revision": 0, "key": TOKEN})
    api.call("DELETE", KEY_PATH + "?revision=1")
    with api.names.bench.database.session() as session:
        rows = session.scalars(select(AuditRow).order_by(AuditRow.id)).all()
        found = [
            (row.action, row.result)
            for row in rows
            if row.action.startswith(("publication.", "tailscale_key."))
        ]
        assert found == [
            ("publication.create", "created"),
            ("publication.save", "off"),
            ("publication.retire", "retiring"),
            ("tailscale_key.save", "stored"),
            ("tailscale_key.save", "deleted"),
        ]
        assert "ht-fictional" not in json.dumps([[row.target_id, row.result] for row in rows])


def test_invalid_values_have_their_own_codes(api: Api) -> None:
    node = api.names.node()
    assert code(api.create("not_a_label", node=node)) == (422, "invalid_publication_label")
    assert code(api.create("ht-one", node=node, replaces_id="unknown")) == (
        409,
        "publication_not_found",
    )
    assert code(api.call("PUT", "/publications/unknown", {"revision": 1, "wanted": True})) == (
        404,
        "publication_not_found",
    )
    assert api.create("ht-one", node=node, extra=1).status_code == 422


def test_without_key_storage_a_key_is_refused_and_not_kept(names: Names) -> None:
    service = PublicationService(names.repository)
    with owner_client(names.bench.database, publication_service=service) as client:
        response = OwnerApi(client).call("PUT", KEY_PATH, {"revision": 0, "key": TOKEN})
    assert code(response) == (503, "secret_storage_unavailable")
