"""Exercise the private operation family through authenticated HTTP and real queue transactions."""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.auth import AuthError
from bunnyui.domain.command_pacing import RADIO_INTERVAL
from bunnyui.domain.command_routing import CommandRadio, CommandRequest, CommandTarget, Operation
from bunnyui.domain.observations import Protocol, utc_now
from bunnyui.domain.owner_management import OwnerProfile, OwnerQualification, TestedRadios
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import SourceHealth, mesh_node_id
from bunnyui.services.commands import CommandService
from bunnyui.services.owner_management import OwnerService
from bunnyui.storage.auth_tables import CredentialRow
from bunnyui.storage.command_routes import PostgresCommandRoutes
from bunnyui.storage.command_tables import CommandRow, OwnerEnrollmentRow
from bunnyui.storage.command_transactions import lock_radio
from bunnyui.storage.commands import PostgresCommandRepository
from bunnyui.storage.database import Database
from bunnyui.storage.ingestion import ensure_meshtastic_node
from bunnyui.storage.migrations import migrate
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.owner_management import PostgresOwnerManagement
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.source_tables import SourceConfigurationRow, SourceHealthRow
from sqlalchemy import select

from backend.tests.direct.fake_gateway import LOCAL, PEER
from backend.tests.direct.test_runtime import SOURCE, project, seed
from backend.tests.evidence.support import downgrade
from backend.tests.history_api.support import ORIGIN, Harness, open_harness

# A tested combination names no source, network, radio, or port. The fixture radio qualifies
# through these four facts alone, as any other owner's radio would.
FIXTURE = OwnerQualification("tcp", 17, "2.8.9.fixture", 0)
QUALIFIED: TestedRadios = {"name": {FIXTURE: None}}


@dataclass
class OwnerHarness:
    api: Harness
    store: PostgresOwnerManagement
    profile: OwnerProfile
    target: str
    base: str
    epoch: str
    generation: int

    def set_enrollment(
        self,
        enabled: bool,
        revision: str | None = None,
        *,
        key: str | None = None,
        auth: dict[str, str] | None = None,
    ) -> Any:
        path = self.base + "/enrollment"
        return self.api.client.put(
            "/api/v1" + path,
            headers={"Origin": ORIGIN, "Idempotency-Key": key or str(uuid4()), **(auth or {})},
            json={"enabled": enabled, "revision": revision or self.api.read(path)["revision"]},
        )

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


def report(runtime: SourceRuntimeRepository, current: RuntimeSource, profile: OwnerProfile) -> None:
    """Say that this connection reached the radio that the profile names."""
    assert runtime.health(
        current,
        SourceHealth(
            state="connected",
            radio_node_id=profile.native_id,
            radio_verified_at=utc_now(),
            radio_firmware=profile.firmware,
            radio_board=profile.board,
            radio_role=profile.role,
        ),
    )


@contextmanager
def open_owner(database: Database, tested: TestedRadios = QUALIFIED) -> Generator[OwnerHarness]:
    port = 45123
    runtime = seed(database, port)
    with database.session() as session:
        session.get_one(RuntimeState, 1).transmissions_paused = False
    current = runtime.start_generation(SOURCE, 2)
    native = f"!{LOCAL:08x}"
    profile = OwnerProfile(
        SOURCE,
        current.settings.network_id,
        native,
        "tcp",
        "127.0.0.1",
        port,
        17,
        "2.8.9.fixture",
        0,
    )
    report(runtime, current, profile)
    project(database)
    target = mesh_node_id(current.settings.network_id, LOCAL)
    store = PostgresOwnerManagement(database, tested)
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


@pytest.fixture
def candidate(database: Database) -> Iterator[OwnerHarness]:
    with open_owner(database) as harness:
        yield harness


@pytest.fixture
def owner(candidate: OwnerHarness) -> OwnerHarness:
    reply = candidate.set_enrollment(True)
    assert reply.status_code == 200 and reply.json()["enrolled"], reply.text
    return candidate


def test_qualification_cannot_enroll_and_enrollment_cannot_qualify(candidate: OwnerHarness) -> None:
    h = candidate
    path = h.base + "/enrollment"
    assert h.api.get(path, h.api.credential("observe:read")).status_code == 403
    initial = h.api.read(path)
    assert initial["qualified"] and not initial["enrolled"] and initial["reason"] is None
    assert h.api.read(h.base)["reason"] == "owner_enrollment_required"
    assert (
        h.post(h.base + "/reads", {"source_id": SOURCE}).json()["code"]
        == "owner_enrollment_required"
    )
    for scope in ["admin", "radio:command"]:
        assert h.set_enrollment(True, auth=h.api.credential(scope)).status_code == 403
    assert h.store.claim(h.profile, h.generation, h.epoch) is None
    key = str(uuid4())
    granted = h.set_enrollment(True, initial["revision"], key=key).json()
    assert granted["enrolled"] and granted["revision"] != initial["revision"]
    assert PostgresOwnerManagement(h.api.database, QUALIFIED).enrollment(h.target).enrolled
    assert (
        h.set_enrollment(False, initial["revision"]).json()["code"] == "owner_enrollment_conflict"
    )
    # A stored grant cannot stand in for a tested combination.
    empty = PostgresOwnerManagement(h.api.database, {}).enrollment(h.target)
    assert empty.enrolled and not empty.qualified and empty.reason == "owner_profile_unqualified"
    cleared = h.set_enrollment(False, granted["revision"]).json()
    assert not cleared["enrolled"] and cleared["revision"] != initial["revision"]
    assert h.set_enrollment(True, initial["revision"], key=key).json() == cleared
    assert h.set_enrollment(True, initial["revision"]).json()["code"] == "owner_enrollment_conflict"


@pytest.mark.parametrize("stage", ["queued", "reading", "writing"])
def test_revoke_and_reenroll_stop_an_edit_and_invalidate_its_read(
    owner: OwnerHarness, stage: str
) -> None:
    h = owner
    args = (h.profile, h.generation, h.epoch)
    source = {"source_id": SOURCE}
    read = h.post(h.base + "/reads", source).json()["id"]
    assert (first := h.store.claim(*args))
    h.store.finish(read, *args, "verified", None, "Grove", "first-read")
    edit = {**source, "long_name": "Grove Base", "revision": "first-read"}
    id = h.post(h.base + "/changes", edit).json()["id"]
    if stage != "queued":
        assert h.store.claim(*args)
    if stage == "writing":
        assert h.store.advance(id, *args, "writing")
    assert h.set_enrollment(False).status_code == 200
    assert h.set_enrollment(True).status_code == 200
    receipt = h.api.read("/management/operations/" + id)
    assert receipt["code"] == "owner_enrollment_revoked"
    assert receipt["state"] == ("unknown" if stage == "writing" else "rejected")
    assert h.store.claim(*args) is None
    assert not h.store.advance(id, *args, "writing")
    assert h.api.read(h.base)["snapshot"] is None
    assert h.post(h.base + "/changes", edit).json()["code"] == "owner_read_required"
    h.post(h.base + "/reads", source)
    assert (fresh := h.store.claim(*args))
    assert fresh.enrollment_revision != first.enrollment_revision


@pytest.mark.parametrize(
    ("field", "replacement", "reason"),
    [
        ("radio_node_id", f"!{PEER:08x}", "owner_connection_unavailable"),
        ("radio_firmware", "2.8.9.different", "owner_profile_unqualified"),
        ("radio_board", 18, "owner_profile_unqualified"),
        ("radio_role", 2, "owner_profile_unqualified"),
        ("radio_role", None, "owner_profile_unqualified"),
    ],
)
def test_substitution_stops_claim_or_write_and_offline_revocation_works(
    owner: OwnerHarness, field: str, replacement: object, reason: str
) -> None:
    h = owner
    args = (h.profile, h.generation, h.epoch)
    source = {"source_id": SOURCE}
    read = h.post(h.base + "/reads", source).json()["id"]
    assert h.store.claim(*args)
    h.store.finish(read, *args, "verified", None, "Grove", "first-read")
    id = h.post(
        h.base + "/changes", {**source, "revision": "first-read", "long_name": "Grove Base"}
    ).json()["id"]
    assert h.store.claim(*args)
    previous = h.api.read(h.base + "/enrollment")
    with h.api.database.session() as session:
        health = session.get_one(SourceHealthRow, SOURCE)
        health.payload = {**health.payload, field: replacement}
    assert not h.store.advance(id, *args, "writing")
    view = h.api.read(h.base + "/enrollment")
    assert view["enrolled"] and not view["qualified"] and view["reason"] == reason
    assert view["source_id"] == SOURCE
    receipt = h.api.read("/management/operations/" + id)
    assert receipt["state"] == "rejected" and receipt["code"] == reason
    assert not h.set_enrollment(False, previous["revision"]).json()["enrolled"]
    assert h.set_enrollment(True).json()["code"] == reason


def test_a_queued_request_waits_while_the_radio_reports_its_state(owner: OwnerHarness) -> None:
    h = owner
    args = (h.profile, h.generation, h.epoch)

    def probe(active: bool) -> None:
        with h.api.database.session() as session:
            health = session.get_one(SourceHealthRow, SOURCE)
            health.payload = {**health.payload, "probe_active": active}

    id = h.post(h.base + "/reads", {"source_id": SOURCE}).json()["id"]
    probe(True)
    assert h.store.claim(*args) is None
    assert h.api.read("/management/operations/" + id)["state"] == "queued"
    assert h.api.read(h.base + "/enrollment")["reason"] == "owner_connection_busy"
    probe(False)
    assert (job := h.store.claim(*args)) and job.id == id


def test_a_request_without_permission_learns_nothing_about_the_connection(
    candidate: OwnerHarness,
) -> None:
    h = candidate
    # The permission can end after the API checked it, and nobody allowed this connection yet.
    for source in (SOURCE, "another-source"):
        with pytest.raises(AuthError, match="permission_denied"):
            h.store.submit("former-owner", str(uuid4()), h.target, source, "read", None, None)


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
    with h.api.database.session() as session:
        session.get_one(RuntimeState, 1).transmissions_paused = True
    paused = h.api.read(h.base)
    assert not paused["available"] and paused["snapshot"]["revision"] == "revision-one"
    with h.api.database.session() as session:
        session.get_one(RuntimeState, 1).transmissions_paused = False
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


def test_a_change_waits_for_the_last_transmission_and_delays_the_next(owner: OwnerHarness) -> None:
    h = owner
    args = (h.profile, h.generation, h.epoch)

    def sent(at: datetime | None) -> None:
        with h.api.database.session() as session:
            lock_radio(session, h.profile.native_id).last_send_at = at

    def last() -> datetime | None:
        with h.api.database.session() as session:
            return lock_radio(session, h.profile.native_id).last_send_at

    before = utc_now()
    sent(before)
    # Reading the connected radio uses no airtime.
    id = h.post(h.base + "/reads", {"source_id": SOURCE}).json()["id"]
    assert h.store.claim(*args) and h.store.advance(id, *args, "reading") and last() == before
    h.store.finish(id, *args, "verified", None, "Brook", "first")
    edit = {"source_id": SOURCE, "long_name": "Brook Two", "revision": "first"}
    id = h.post(h.base + "/changes", edit).json()["id"]
    assert h.store.claim(*args) is None
    sent(before - RADIO_INTERVAL)
    assert h.store.claim(*args) and h.store.advance(id, *args, "reading")
    assert last() == before - RADIO_INTERVAL
    assert h.store.advance(id, *args, "writing")
    after = last()
    assert after is not None and after > before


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
    with pytest.raises(RuntimeError, match="retains owner enrollment records"):
        downgrade(h.api.database, "20261230_30")
    assert h.api.read(h.base + "/enrollment")["enrolled"]
    # Independently exercise the older boundary for a retained pre-enrollment receipt.
    with h.api.database.session() as session:
        session.delete(session.get_one(OwnerEnrollmentRow, (h.target, "name")))
    with pytest.raises(RuntimeError, match="retains radio management operations"):
        downgrade(h.api.database, "20261230_29")
    assert h.api.database.schema_ready()
    assert h.api.read("/management/operations/" + job["id"]) == job


def test_downgrade_returns_names_to_the_earlier_format(owner: OwnerHarness) -> None:
    h = owner
    job = h.post(h.base + "/reads", {"source_id": SOURCE}).json()
    claimed = h.store.claim(h.profile, h.generation, h.epoch)
    assert claimed is not None
    revision = "a" * 64
    h.store.finish(
        claimed.id, h.profile, h.generation, h.epoch, "verified", None, "Meadow", revision
    )
    before = h.api.read("/management/operations/" + job["id"])
    downgrade(h.api.database, "20261230_31")
    with h.api.database.engine.connect() as connection:
        request, evidence = connection.execute(
            select(CommandRow.request, CommandRow.evidence).where(CommandRow.id == job["id"])
        ).one()
    assert request["long_name"] is None and "value" not in request
    assert (evidence[0]["long_name"], evidence[0]["rename_blocked_reason"]) == ("Meadow", None)
    assert evidence[0]["revision"] == revision and "read_at" in evidence[0]
    assert "value" not in evidence[0]
    migrate(h.api.database)
    assert h.api.read("/management/operations/" + job["id"]) == before


def test_upgrade_closes_legacy_jobs_and_preserves_uncertainty(candidate: OwnerHarness) -> None:
    h = candidate
    db = h.api.database
    downgrade(db, "20261230_30")
    now = utc_now()
    with db.session() as session:
        epoch = session.scalar(select(RuntimeState.epoch).where(RuntimeState.id == 1))
        assert epoch is not None
        for id, stage, install in [
            ("waiting", "owner_queued", epoch),
            ("sent", "owner_writing", epoch),
            ("restored", "owner_queued", uuid4()),
        ]:
            session.add(
                CommandRow(
                    id=id,
                    epoch=install,
                    request_key=id,
                    fingerprint="fictional",
                    actor_id="fixture",
                    source_id=SOURCE,
                    network_id=h.profile.network_id,
                    physical_id=h.profile.native_id,
                    target_id=h.target,
                    operation="owner_rename",
                    state=stage,
                    changed_at=now,
                    request={
                        "created_at": now.isoformat(),
                        "expires_at": (now + timedelta(seconds=60)).isoformat(),
                    },
                    evidence=[],
                    outcome_seen=True,
                )
            )
    migrate(db)
    assert not h.store.enrollment(h.target).enrolled
    assert h.store.claim(h.profile, h.generation, h.epoch) is None
    for id, status, code in [
        ("waiting", "rejected", "owner_enrollment_required"),
        ("sent", "unknown", "owner_enrollment_required"),
        ("restored", "unknown", "installation_restored"),
    ]:
        receipt = h.store.receipt("fixture", id)
        assert (receipt.state, receipt.code) == (status, code)
