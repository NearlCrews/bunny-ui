"""Exercise the private operation family through authenticated HTTP and real queue transactions."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.command_routing import CommandRadio, CommandRequest, CommandTarget, Operation
from bunnyui.domain.observations import Protocol, utc_now
from bunnyui.domain.owner_management import OwnerProfile
from bunnyui.domain.sources import SourceHealth, mesh_node_id
from bunnyui.services.commands import CommandService
from bunnyui.services.owner_management import OwnerService
from bunnyui.storage.auth_tables import CredentialRow
from bunnyui.storage.command_routes import PostgresCommandRoutes
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.commands import PostgresCommandRepository
from bunnyui.storage.database import Database
from bunnyui.storage.ingestion import ensure_meshtastic_node
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.owner_management import PostgresOwnerManagement
from bunnyui.storage.source_tables import SourceConfigurationRow
from sqlalchemy import select

from backend.tests.direct.fake_gateway import LOCAL, PEER
from backend.tests.direct.test_runtime import SOURCE, project, seed
from backend.tests.evidence.support import downgrade
from backend.tests.history_api.support import ORIGIN, Harness, open_harness


@dataclass
class OwnerHarness:
    api: Harness
    store: PostgresOwnerManagement
    profile: OwnerProfile
    target: str
    base: str
    epoch: str
    generation: int

    def post(
        self,
        path: str,
        value: dict[str, str] | None = None,
        *,
        key: str | None = None,
        auth: dict[str, str] | None = None,
    ) -> Any:
        return self.api.client.post(
            "/api/v1" + path,
            headers={"Origin": ORIGIN, "Idempotency-Key": key or str(uuid4()), **(auth or {})},
            json=value,
        )


@pytest.fixture
def owner(database: Database) -> Iterator[OwnerHarness]:
    port = 45123
    runtime = seed(database, port)
    with database.session() as session:
        session.get_one(RuntimeState, 1).transmissions_paused = False
    current = runtime.start_generation(SOURCE, 2)
    native = f"!{LOCAL:08x}"
    profile = OwnerProfile(
        SOURCE, current.settings.network_id, native, "tcp", "127.0.0.1", port, 17, "2.8.9.fixture"
    )
    assert runtime.health(
        current,
        SourceHealth(
            state="connected",
            radio_node_id=native,
            radio_verified_at=utc_now(),
            radio_firmware=profile.firmware,
            radio_board=profile.board,
        ),
    )
    project(database)
    target = mesh_node_id(current.settings.network_id, LOCAL)
    store = PostgresOwnerManagement(database, (profile,))
    with open_harness(
        database,
        owner_management_service=OwnerService(store),
        command_service=CommandService(
            PostgresCommandRepository(database), PostgresCommandRoutes(database)
        ),
    ) as api:
        assert current.epoch
        yield OwnerHarness(
            api,
            store,
            profile,
            target,
            f"/nodes/{target}/management",
            current.epoch,
            current.generation,
        )


def test_grants_recovery_readback_and_private_command_queue(owner: OwnerHarness) -> None:
    h = owner
    observer = h.api.credential("observe:read")
    radio = h.api.credential("radio:command")
    admin = h.api.credential("admin")
    actor = h.api.credential("admin", "radio:command")
    query = {"source_id": SOURCE}
    assert h.api.get(h.base, observer).status_code == 403
    assert h.post(h.base + "/reads", query, auth=admin).status_code == 403
    assert h.post(h.base + "/reads", query, auth=radio).status_code == 403
    assert h.api.read(h.base)["available"] is True
    key = str(uuid4())
    queued = h.post(h.base + "/reads", query, key=key, auth=actor)
    assert queued.status_code == 202, queued.text
    id = queued.json()["id"]
    assert h.post(h.base + "/reads", query, key=key, auth=actor).json()["id"] == id
    assert h.api.get(h.base + "/operations/by-key/" + key, actor).json()["id"] == id
    assert h.api.get(h.base + "/operations/by-key/" + key, admin).status_code == 404
    assert h.api.read("/commands")["commands"] == []
    assert h.api.get("/commands", observer, after=id).status_code == 422
    messages = h.api.credential("messages:read", "messages:send")
    assert h.post("/commands/" + id + "/cancel", auth=messages).status_code == 403
    assert h.api.get("/commands/" + id, observer).status_code == 404
    assert h.post("/commands/" + id + "/cancel", auth=radio).status_code == 404
    assert h.api.get("/management/operations/" + id, observer).status_code == 403
    assert h.api.get("/management/operations/" + id, admin).status_code == 404
    assert h.store.claim(h.profile, h.generation + 1, h.epoch) is None
    assert not h.store.advance(id, h.profile, h.generation + 1, h.epoch, "reading")
    assert h.api.get("/management/operations/" + id, actor).json()["state"] == "queued"
    job = h.store.claim(h.profile, h.generation, h.epoch)
    assert job and job.id == id
    assert h.store.advance(id, h.profile, h.generation, h.epoch, "reading")
    h.store.finish(id, h.profile, h.generation, h.epoch, "verified", None, "Meadow", "revision-one")
    assert (
        h.api.get("/management/operations/" + id, actor).json()["snapshot"]["long_name"] == "Meadow"
    )
    edit = {**query, "long_name": "Meadow Base", "revision": "revision-one"}
    preview = h.post(h.base + "/previews", edit, auth=admin)
    assert preview.status_code == 200 and preview.json()["before"] == "Meadow"
    assert (
        h.post(h.base + "/previews", edit | {"long_name": "界" * 9}, auth=admin).status_code == 422
    )
    assert h.post(h.base + "/changes", edit | {"revision": "old"}, auth=actor).status_code == 409
    key = str(uuid4())
    queued = h.post(h.base + "/changes", edit, auth=actor, key=key)
    assert queued.status_code == 202, queued.text
    id = queued.json()["id"]
    assert (
        h.post(
            h.base + "/changes", edit | {"long_name": "Changed"}, auth=actor, key=key
        ).status_code
        == 409
    )
    assert h.store.claim(h.profile, h.generation, h.epoch)
    assert h.store.advance(id, h.profile, h.generation, h.epoch, "reading")
    assert h.store.advance(id, h.profile, h.generation, h.epoch, "writing")
    assert not h.store.advance(id, h.profile, h.generation, h.epoch, "writing")
    assert h.store.advance(id, h.profile, h.generation, h.epoch, "checking")
    h.store.finish(
        id, h.profile, h.generation, h.epoch, "verified", None, "Meadow Base", "revision-two"
    )
    receipt = h.api.get("/management/operations/" + id, actor).json()
    assert receipt["state"] == "verified" and receipt["snapshot"]["long_name"] == "Meadow Base"
    assert h.api.get(h.base, actor).json()["last_operation_id"] == id
    assert h.post(h.base + "/changes", edit, auth=actor, key=key).json() == receipt
    assert h.store.claim(h.profile, h.generation, h.epoch) is None


def test_fences_cancellation_and_ambiguous_write(owner: OwnerHarness) -> None:
    h = owner
    query = {"source_id": SOURCE}
    queued = h.post(h.base + "/reads", query).json()["id"]
    assert h.post(f"/management/operations/{queued}/cancel").json()["state"] == "canceled"
    assert h.store.claim(h.profile, h.generation, h.epoch) is None
    actor = h.api.credential("admin", "radio:command")
    queued = h.post(h.base + "/reads", query, auth=actor).json()["id"]
    with h.api.database.session() as session:
        session.scalars(select(CredentialRow)).one().revoked_at = utc_now()
    assert h.store.claim(h.profile, h.generation, h.epoch) is None
    with h.api.database.session() as session:
        assert session.get_one(CommandRow, queued).reason == "permission_denied"
    queued = h.post(h.base + "/reads", query).json()["id"]
    assert h.store.claim(h.profile, h.generation, h.epoch)
    h.store.finish(
        queued, h.profile, h.generation, h.epoch, "verified", None, "Hill", "new-revision"
    )
    id = h.post(
        h.base + "/changes", {**query, "revision": "new-revision", "long_name": "Hilltop"}
    ).json()["id"]
    assert h.store.claim(h.profile, h.generation, h.epoch)
    assert h.store.advance(id, h.profile, h.generation, h.epoch, "writing")
    with h.api.database.session() as session:
        session.get_one(RuntimeState, 1).transmissions_paused = True
    assert not h.store.advance(id, h.profile, h.generation, h.epoch, "checking")
    receipt = h.api.read("/management/operations/" + id)
    assert receipt["state"] == "unknown" and receipt["code"] == "transmissions_paused"
    assert h.api.read(h.base)["snapshot"] is None
    assert h.api.read("/fleet/" + h.target)["management"] == "observation_only"
    with h.api.database.session() as session:
        session.get_one(RuntimeState, 1).transmissions_paused = False
        session.get_one(SourceConfigurationRow, SOURCE).generation += 1
    assert h.api.read(h.base)["available"] is False
    assert h.api.read("/fleet/" + h.target)["sources"] == []


def test_unqualified_profile_timeout_and_restored_receipts(owner: OwnerHarness) -> None:
    h = owner
    empty = PostgresOwnerManagement(h.api.database)
    assert empty.management(h.target, "fixture").reason == "owner_profile_unqualified"
    id = h.post(h.base + "/reads", {"source_id": SOURCE}).json()["id"]
    assert empty.claim(h.profile, h.generation, h.epoch) is None
    with h.api.database.session() as session:
        row = session.get_one(CommandRow, id)
        row.request = {**row.request, "expires_at": (utc_now() - timedelta(seconds=1)).isoformat()}
    assert h.api.read("/management/operations/" + id)["code"] == "owner_operation_expired"
    assert h.store.claim(h.profile, h.generation, h.epoch) is None
    new = h.post(h.base + "/reads", {"source_id": SOURCE}).json()["id"]
    with h.api.database.session() as session:
        session.get_one(RuntimeState, 1).epoch = uuid4()
    assert not h.store.advance(new, h.profile, h.generation, h.epoch, "reading")
    assert h.api.read("/management/operations/" + new)["code"] == "installation_restored"


def test_normal_dispatch_and_owner_exchange_take_turns_on_one_sender(owner: OwnerHarness) -> None:
    h = owner
    normal = PostgresCommandRepository(h.api.database)
    sender = CommandRadio(
        SOURCE, h.profile.network_id, Protocol.MESHTASTIC, h.profile.native_id, h.generation, 3
    )
    with h.api.database.session() as session:
        ensure_meshtastic_node(session, h.profile.network_id, PEER, SOURCE)
    target = CommandTarget(
        h.profile.network_id, Protocol.MESHTASTIC, f"!{PEER:08x}", mqtt_only=False
    )
    now = utc_now()

    def submit() -> str:
        id = str(uuid4())
        request = CommandRequest(
            id, Operation.REQUEST_NODE_INFO, sender, target, now, now + timedelta(minutes=2)
        )
        normal.submit(request, "session:fictional", str(uuid4()), h.epoch)
        return id

    def dispatch():
        return normal.claim_next(
            sender, h.epoch, channels=frozenset({0}), mqtt_channels=frozenset()
        )

    ordinary = submit()
    assert dispatch() is not None
    id = h.post(h.base + "/reads", {"source_id": SOURCE}).json()["id"]
    assert h.store.claim(h.profile, h.generation, h.epoch) is None
    with h.api.database.session() as session:
        session.get_one(CommandRow, ordinary).state = "completed"
    assert h.store.claim(h.profile, h.generation, h.epoch)
    submit()
    assert dispatch() is None
    assert h.store.advance(id, h.profile, h.generation, h.epoch, "reading")
    h.store.finish(id, h.profile, h.generation, h.epoch, "verified", None, "Brook", "safe-revision")


def test_a_verified_owner_with_an_old_stored_id_can_only_be_read(owner: OwnerHarness) -> None:
    h = owner
    source = {"source_id": SOURCE}
    receipt = h.post(h.base + "/reads", source).json()["id"]
    assert h.store.claim(h.profile, h.generation, h.epoch)
    h.store.finish(
        receipt,
        h.profile,
        h.generation,
        h.epoch,
        "verified",
        "owner_name_read_only",
        "Juniper",
        "old-owner-revision",
    )
    result = h.api.read("/management/operations/" + receipt)
    assert (
        result["state"] == "verified"
        and result["snapshot"]["rename_blocked_reason"] == "owner_name_read_only"
    )
    summary = h.api.read(h.base)
    assert summary["available"] and summary["snapshot"] == result["snapshot"]
    proposal = source | {"long_name": "Juniper Ridge", "revision": "old-owner-revision"}
    for route in ("/previews", "/changes"):
        response = h.post(h.base + route, proposal)
        assert response.status_code == 409 and response.json()["code"] == "owner_name_read_only"
    assert h.store.claim(h.profile, h.generation, h.epoch) is None
    receipt = h.post(h.base + "/reads", source).json()["id"]
    assert h.store.claim(h.profile, h.generation, h.epoch)
    h.store.finish(
        receipt,
        h.profile,
        h.generation,
        h.epoch,
        "verified",
        None,
        "Juniper",
        "current-owner-revision",
    )
    assert h.api.read(h.base)["snapshot"]["rename_blocked_reason"] is None
    assert (
        h.post(h.base + "/previews", proposal | {"revision": "current-owner-revision"}).status_code
        == 200
    )
    # The stored ID may also change between preview and the source owner's fresh read.
    proposed = proposal | {"revision": "current-owner-revision"}
    rename = h.post(h.base + "/changes", proposed).json()["id"]
    assert h.store.claim(h.profile, h.generation, h.epoch)
    h.store.finish(
        rename,
        h.profile,
        h.generation,
        h.epoch,
        "rejected",
        "owner_name_read_only",
        "Juniper",
        "changed-in-flight",
    )
    updated = h.api.read(h.base)["snapshot"]
    assert (
        updated["revision"] == "changed-in-flight"
        and updated["rename_blocked_reason"] == "owner_name_read_only"
    )


def test_cancel_preserves_the_read_and_queued_edit_cannot_outlive_it(owner: OwnerHarness) -> None:
    h = owner
    source = {"source_id": SOURCE}
    read = h.post(h.base + "/reads", source).json()["id"]
    assert h.store.claim(h.profile, h.generation, h.epoch)
    h.store.finish(read, h.profile, h.generation, h.epoch, "verified", None, "Hill", "revision")
    read_at = utc_now() - timedelta(minutes=4, seconds=40)
    with h.api.database.session() as session:
        row = session.get_one(CommandRow, read)
        row.evidence = [row.evidence[0] | {"read_at": read_at.isoformat()}]
    edit = {**source, "long_name": "Hilltop", "revision": "revision"}
    queued = h.post(h.base + "/changes", edit).json()
    assert datetime.fromisoformat(queued["expires_at"]) == read_at + timedelta(minutes=5)
    assert h.post(f"/management/operations/{queued['id']}/cancel").json()["state"] == "canceled"
    view = h.api.read(h.base)
    assert view["snapshot"]["long_name"] == "Hill" and view["last_operation_id"] == queued["id"]
    assert h.post(h.base + "/previews", edit).status_code == 200
    restored = h.post(h.base + "/changes", edit).json()
    with h.api.database.session() as session:
        session.get_one(RuntimeState, 1).epoch = uuid4()
    receipt = h.api.read("/management/operations/" + restored["id"])
    assert receipt["state"] == "unknown" and receipt["code"] == "installation_restored"


def test_downgrade_keeps_management_receipts_out_of_the_legacy_decoder(owner: OwnerHarness) -> None:
    h = owner
    job = h.post(h.base + "/reads", {"source_id": SOURCE}).json()
    with pytest.raises(RuntimeError, match="retains radio management operations"):
        downgrade(h.api.database, "20261230_29")
    assert h.api.database.schema_ready()
    assert h.api.read("/management/operations/" + job["id"]) == job
