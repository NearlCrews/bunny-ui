"""Who may see, change, and enable an endpoint through the HTTP API."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.virtual_nodes import (
    ADMINISTRATION_PERIOD,
    ClientSession,
    RefusedRequest,
    VirtualNodeStatus,
)
from bunnyui.services.virtual_nodes import VirtualNodeService
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.virtual_nodes import PostgresVirtualNodeRepository
from sqlalchemy import select

from backend.tests.api.owner import OwnerApi, owner_client
from backend.tests.commands.test_command_repository import (
    BROKER,
    SOURCE,
    TARGET_NODE,
    Bench,
    bench,
)

__all__ = ["bench"]
PHONE = "192.0.2.7"
EVERY = ("observe:read", "admin", "radio:command", "messages:read", "messages:send")


@dataclass
class Api(OwnerApi):
    bench: Bench
    nodes: PostgresVirtualNodeRepository

    def call(
        self,
        method: str,
        path: str = "",
        value: Any = None,
        headers: dict[str, str] | None = None,
        *,
        key: str | None = None,
    ) -> Any:
        return super().call(method, f"/virtual-nodes{path}", value, headers, key=key)

    def credential(self, *scopes: str) -> dict[str, str]:
        return OwnerApi(self.client).credential(*scopes)

    def create(self, **changes: Any) -> dict[str, Any]:
        response = self.call("POST", value=draft(**changes))
        assert response.status_code == 201, response.text
        return response.json()


def draft(**changes: Any) -> dict[str, Any]:
    value = {"name": "Fictional endpoint", "source_id": SOURCE, **changes}
    # A save names this setting. A new endpoint may leave it out.
    return {"can_send": True, **value} if "revision" in changes else value


@pytest.fixture
def api(bench: Bench) -> Iterator[Api]:
    nodes = PostgresVirtualNodeRepository(bench.database, bench.clock)
    service = VirtualNodeService(nodes, bench.clock)
    with owner_client(bench.database, virtual_node_service=service) as client:
        yield Api(client, bench, nodes)


def test_the_owner_can_create_enable_and_delete(api: Api) -> None:
    created = api.create()
    path = f"/{created['id']}"
    assert (created["settings"]["enabled"], created["settings"]["lan"]) == (False, False)
    # A client of an earlier release does not name this setting, and its apps keep sending.
    assert created["settings"]["can_send"] is True
    assert created["status"]["state"] == "off"
    enabled = api.call("PUT", path, draft(enabled=True, revision=created["revision"])).json()
    assert enabled["settings"]["enabled"] and enabled["status"]["state"] == "starting"
    assert [item["id"] for item in api.call("GET").json()] == [created["id"]]
    refused = api.call("DELETE", f"{path}?revision={enabled['revision']}")
    assert (refused.status_code, refused.json()["code"]) == (409, "virtual_node_enabled")
    off = api.call("PUT", path, draft(revision=enabled["revision"])).json()
    assert api.call("DELETE", f"{path}?revision={off['revision']}").status_code == 204
    assert api.call("GET").json() == []


def test_a_new_endpoint_never_allows_administration(api: Api) -> None:
    for extra in ({"administration_until": "2030-01-01T00:00:00Z"}, {"allowed": True}):
        assert api.call("POST", value=draft(enabled=True, **extra)).status_code == 422
    assert api.create(enabled=True)["administration_until"] is None


def test_a_save_without_the_sending_choice_is_refused(api: Api) -> None:
    created = api.create(can_send=False)
    path = f"/{created['id']}"
    value = draft(name="Another name", revision=created["revision"])
    assert api.call("PUT", path, value | {"can_send": False}).status_code == 200
    del value["can_send"]
    assert api.call("PUT", path, value | {"revision": 2}).status_code == 422
    assert api.call("GET").json()[0]["settings"]["can_send"] is False


def test_administration_is_allowed_and_ended(api: Api) -> None:
    created = api.create(enabled=True)
    path = f"/{created['id']}/administration"
    allowed = api.call("PUT", path, {"allowed": True, "revision": created["revision"]})
    assert allowed.status_code == 200 and allowed.json()["administration_until"] is not None
    ended = api.call("PUT", path, {"allowed": False, "revision": allowed.json()["revision"]})
    assert ended.json()["administration_until"] is None


def test_an_expired_permission_is_no_longer_shown(api: Api) -> None:
    created = api.create(enabled=True)
    change = {"allowed": True, "revision": created["revision"]}
    api.call("PUT", f"/{created['id']}/administration", change)
    assert api.call("GET").json()[0]["administration_until"] is not None
    api.bench.clock.now += ADMINISTRATION_PERIOD
    assert api.call("GET").json()[0]["administration_until"] is None


def test_every_change_leaves_an_audit_record(api: Api) -> None:
    created = api.create()
    path = f"/{created['id']}"
    enabled = api.call("PUT", path, draft(enabled=True, revision=created["revision"])).json()
    revision = enabled["revision"]
    for allowed in (True, False):
        change = {"allowed": allowed, "revision": revision}
        revision = api.call("PUT", f"{path}/administration", change).json()["revision"]
    off = api.call("PUT", path, draft(revision=revision)).json()
    assert api.call("DELETE", f"{path}?revision={off['revision']}").status_code == 204
    with api.bench.database.session() as session:
        rows = session.scalars(
            select(AuditRow).where(AuditRow.target_id == created["id"]).order_by(AuditRow.id)
        ).all()
        assert [(row.action, row.result) for row in rows] == [
            ("virtual_node.create", "disabled"),
            ("virtual_node.save", "enabled"),
            ("virtual_node.administration", "allowed"),
            ("virtual_node.administration", "stopped"),
            ("virtual_node.save", "disabled"),
            ("virtual_node.delete", "deleted"),
        ]
        assert len({row.actor_id for row in rows}) == 1 and rows[0].actor_id


@pytest.mark.parametrize(
    ("missing", "enabled", "status"),
    [
        ("admin", False, 403),
        ("radio:command", False, 403),
        ("messages:read", True, 403),
        ("messages:send", True, 403),
        ("messages:read", False, 201),
        ("messages:send", False, 201),
        (None, True, 201),
    ],
)
def test_enabling_needs_every_permission_that_its_apps_have(
    api: Api, missing: str | None, enabled: bool, status: int
) -> None:
    headers = api.credential(*(scope for scope in EVERY if scope != missing))
    response = api.call("POST", value=draft(enabled=enabled), headers=headers)
    assert response.status_code == status, response.text


def test_every_change_needs_command_permission(api: Api) -> None:
    created = api.create()
    path, revision = f"/{created['id']}", created["revision"]
    for headers in (api.credential("observe:read", "admin"), api.credential("observe:read")):
        for method, target, value in (
            ("PUT", path, draft(revision=revision)),
            ("DELETE", f"{path}?revision={revision}", None),
            ("PUT", f"{path}/administration", {"allowed": True, "revision": revision}),
        ):
            assert api.call(method, target, value, headers).status_code == 403, target
    assert api.nodes.node(created["id"]).revision == revision


def test_only_an_administrator_sees_the_addresses_of_apps_and_ports(api: Api) -> None:
    created = api.create(enabled=True)
    now = api.bench.clock.now
    status = VirtualNodeStatus(
        state="listening",
        addresses=("127.0.0.1:4403",),
        radio_ready=True,
        sessions=(ClientSession("one", PHONE, now, ready=True),),
        refusals=(RefusedRequest("reboot_seconds", 2, now),),
        observed_at=now,
    )
    api.nodes.report({created["id"]: status}, now)
    owner = api.call("GET").json()[0]["status"]
    assert owner["sessions"][0]["address"] == PHONE
    assert owner["addresses"] == ["127.0.0.1:4403"]
    assert owner["refusals"][0]["count"] == 2
    response = api.call("GET", headers=api.credential("observe:read"))
    assert response.status_code == 200 and PHONE not in response.text
    seen = response.json()[0]["status"]
    assert seen["sessions"][0]["address"] is None and seen["addresses"] == []
    assert api.call("GET", headers=api.credential("messages:read")).status_code == 403


@pytest.mark.parametrize(
    ("changes", "status", "code"),
    [
        ({"port": 80}, 422, "invalid_request"),
        ({"name": "   "}, 422, "invalid_virtual_node_name"),
        ({"source_id": BROKER}, 409, "virtual_node_needs_direct_radio"),
        ({"source_id": "missing"}, 404, "source_not_found"),
        ({"unknown": True}, 422, "invalid_request"),
    ],
)
def test_a_refused_draft_says_why(
    api: Api, changes: dict[str, Any], status: int, code: str
) -> None:
    response = api.call("POST", value=draft(**changes))
    assert (response.status_code, response.json()["code"]) == (status, code)


def test_a_used_port_an_old_revision_and_a_missing_endpoint_are_refused(api: Api) -> None:
    created = api.create(target_node_id=TARGET_NODE)
    path = f"/{created['id']}"
    assert api.call("POST", value=draft()).json()["code"] == "virtual_node_port_used"
    old = api.call("PUT", path, draft(revision=created["revision"] + 1))
    assert (old.status_code, old.json()["code"]) == (409, "revision_conflict")
    missing = api.call("PUT", "/missing", draft(revision=1))
    assert (missing.status_code, missing.json()["code"]) == (404, "virtual_node_not_found")


def test_a_change_from_another_site_is_refused(api: Api) -> None:
    response = api.client.post(
        "/api/v1/virtual-nodes",
        headers={"Origin": "https://attacker.invalid", "Idempotency-Key": str(uuid4())},
        json=draft(enabled=True),
    )
    assert response.status_code == 403 and api.nodes.nodes() == ()
