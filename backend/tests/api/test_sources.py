"""Owned source configuration, secret boundaries, and projector-visible changes."""

import ast
import base64
import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import timedelta
from pathlib import Path
from threading import Event
from typing import Any
from uuid import UUID, uuid4

import pytest
from bunnyui.api.app import create_app
from bunnyui.api.errors import DETAILS
from bunnyui.domain.auth import AuthError, digest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.observations import utc_now
from bunnyui.domain.pages import PageRequest
from bunnyui.domain.secrets import SealedSecret, SecretBinding
from bunnyui.domain.sources import SourceError, SourceHealth, SourceMutation
from bunnyui.security.passwords import Argon2Passwords
from bunnyui.security.secret_fingerprints import HmacSecretFingerprinter
from bunnyui.security.secrets import (
    HpkeSecretOpener,
    HpkeSecretSealer,
    MappingPrivateKeys,
    generate_key_pair,
)
from bunnyui.services.auth import AuthService
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.services.sources import SourceService
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.database import Database
from bunnyui.storage.models import CommittedWork, NodeProjection, RuntimeState
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.source_tables import (
    ChannelRow,
    RequestRow,
    SourceCheckRow,
    SourceConfigurationRow,
    SourceCoverageRow,
    SourceHealthRow,
)
from bunnyui.storage.sources import PostgresSourceRepository, queue_work
from bunnyui.storage.virtual_node_tables import VirtualNodeRow
from bunnyui.storage.workspace_pages import PostgresWorkspacePageRepository
from fastapi.testclient import TestClient
from sqlalchemy import delete as sql_delete
from sqlalchemy import event, func, select, update
from sqlalchemy.engine import Engine

pytestmark = pytest.mark.integration
ORIGIN = "https://mqtt-fixture.invalid"
SENTINEL = "fictional-private-broker-password"
APPLICATION = Path(__file__).resolve().parents[2] / "src/bunnyui"


@dataclass
class SourcesHarness:
    client: TestClient
    database: Database
    opener: HpkeSecretOpener

    def request(
        self, method: str, path: str, body: object = None, *, key: str | None = None
    ) -> Any:
        response = self.client.request(
            method,
            "/api/v1" + path,
            json=body,
            headers={
                "Origin": ORIGIN,
                "Idempotency-Key": key or str(uuid4()),
            },
        )
        assert response.status_code < 300, response.text
        return response.json()

    def rejected(self, method: str, path: str, body: object, *, key: str) -> tuple[int, str]:
        response = self.client.request(
            method,
            "/api/v1" + path,
            json=body,
            headers={"Origin": ORIGIN, "Idempotency-Key": key},
        )
        return response.status_code, response.json()["code"]

    def token(self, *scopes: str) -> str:
        body = {"name": "Fictional " + ", ".join(scopes), "scopes": list(scopes)}
        return self.request("POST", "/auth/credentials", body)["token"]

    def write_as(
        self, token: str, method: str, path: str, body: object, *, key: str | None = None
    ) -> tuple[int, Any]:
        response = self.client.request(
            method,
            "/api/v1" + path,
            json=body,
            headers={"Authorization": f"Bearer {token}", "Idempotency-Key": key or str(uuid4())},
        )
        return response.status_code, response.json()

    def project(self) -> None:
        with Projector(self.database) as projector:
            while projector.run_once():
                pass

    def age_requests(self, hours: int) -> None:
        with self.database.session() as session:
            session.execute(
                update(RequestRow).values(created_at=utc_now() - timedelta(hours=hours))
            )

    def broker_password(self, source_id: str) -> str:
        with self.database.session() as session:
            row = session.get(SourceConfigurationRow, source_id)
            assert row is not None and row.secret_key_id and row.secret_ciphertext
            clear = self.opener.open(
                SealedSecret(row.secret_key_id, row.secret_ciphertext),
                SecretBinding("mqtt_credentials", "source", source_id),
            )
        return json.loads(clear)["password"]

    def enrolled_node(self) -> str:
        mutation, _ = self.source()
        enrollment = self.request(
            "POST", f"/mqtt/sources/{mutation['id']}/nodes", {"native_id": "!11223344"}
        )
        self.project()
        return enrollment["node_id"]

    def position(self) -> Any:
        return self.request("GET", "/workspace")["nodes"][0]["position"]

    def source(self, **changes: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        network = self.request("POST", "/networks", {"name": "Fictional mesh"})
        body = {
            "name": "Fictional subscription",
            "network_id": network["id"],
            "hostname": "broker.invalid",
            "topics": ["fictional/2/e/+/+"],
            "credentials": {"username": "fictional-subscriber", "password": SENTINEL},
            **changes,
        }
        return self.request("POST", "/mqtt/sources", body), body


@pytest.fixture
def sources(database: Database) -> Iterator[SourcesHarness]:
    public, private = generate_key_pair()
    service = SourceService(
        PostgresSourceRepository(database),
        HpkeSecretSealer("fixture-v1", public),
        HmacSecretFingerprinter(bytes(range(32))),
    )
    auth = AuthService(PostgresAuthRepository(database), Argon2Passwords(), digest("fixture-setup"))
    app = create_app(
        auth,
        ObservationService(PostgresObservationRepository(database)),
        PluginLoader({}),
        public_origin=ORIGIN,
        ready=database.schema_ready,
        source_service=service,
    )
    with TestClient(app, base_url=ORIGIN) as client:
        claimed = client.post(
            "/api/v1/setup",
            headers={"Origin": ORIGIN},
            json={
                "setup_token": "fixture-setup",
                "username": "owner",
                "password": "fictional-owner-password",
            },
        )
        assert claimed.status_code == 200
        yield SourcesHarness(
            client, database, HpkeSecretOpener(MappingPrivateKeys({"fixture-v1": private}))
        )


@pytest.mark.parametrize(
    "controls",
    [
        {"mqtt_command_radio": True},
        {"mqtt_proxy_enabled": True, "mqtt_proxy_broker": "broker.invalid:8883"},
        {
            "mqtt_command_radio": True,
            "mqtt_proxy_enabled": True,
            "mqtt_proxy_broker": "broker.invalid:8883",
        },
    ],
)
def test_radio_mqtt_controls_need_admin_and_radio_permissions(
    sources: SourcesHarness, controls: dict[str, Any]
) -> None:
    network = sources.request("POST", "/networks", {"name": "Fictional command network"})
    body = {
        "name": "Fictional command radio",
        "network_id": network["id"],
        "transport": "tcp",
        "endpoint": "radio.invalid",
        "expected_node_id": "!12345678",
        **controls,
    }
    credentials = {
        role: sources.request("POST", "/auth/credentials", {"name": role, "scopes": scopes})
        for role, scopes in {
            "admin-only": ["admin"],
            "radio-only": ["radio:command"],
            "both": ["admin", "radio:command"],
        }.items()
    }

    def write(role: str, method: str, path: str, data: dict[str, Any]):
        return sources.client.request(
            method,
            "/api/v1" + path,
            json=data,
            headers={
                "Authorization": "Bearer " + credentials[role]["token"],
                "Idempotency-Key": str(uuid4()),
            },
        )

    for role in ("admin-only", "radio-only"):
        denied = write(role, "POST", "/direct/sources", body)
        assert denied.status_code == 403 and denied.json()["code"] == "permission_denied"
    accepted = write("both", "POST", "/direct/sources", body)
    assert accepted.status_code == 202
    saved = accepted.json()
    path = "/direct/sources/" + saved["id"]
    for changes in (
        {"name": "Renamed source"},
        {"mqtt_command_radio": False, "mqtt_proxy_enabled": False},
    ):
        denied = write("admin-only", "PUT", path, {**body, **changes, "revision": 1})
        assert denied.status_code == 403
    inventory = sources.request("GET", "/direct/sources")
    assert inventory[0]["revision"] == 1
    assert all(inventory[0]["settings"][name] == value for name, value in controls.items())
    accepted = write(
        "both",
        "PUT",
        path,
        {**body, "revision": 1, "mqtt_command_radio": False, "mqtt_proxy_enabled": False},
    )
    assert accepted.status_code == 202
    metadata_only = write(
        "admin-only",
        "PUT",
        path,
        {
            **body,
            "revision": 2,
            "mqtt_command_radio": False,
            "mqtt_proxy_enabled": False,
            "name": "Observation source",
        },
    )
    assert metadata_only.status_code == 202


@pytest.mark.parametrize(
    "controls",
    [
        {"mqtt_command_radio": True},
        {"mqtt_proxy_enabled": True, "mqtt_proxy_broker": "broker.invalid:8883"},
    ],
)
def test_control_enabled_during_an_unprivileged_edit_is_not_disabled(
    sources: SourcesHarness,
    controls: dict[str, Any],
    app_engine: Engine,
) -> None:
    network = sources.request("POST", "/networks", {"name": "Fictional race network"})
    body = {
        "name": "Fictional race radio",
        "network_id": network["id"],
        "transport": "tcp",
        "endpoint": "radio.invalid",
        "expected_node_id": "!12345678",
    }
    path = "/direct/sources/" + sources.request("POST", "/direct/sources", body)["id"]
    admin, both = sources.token("admin"), sources.token("admin", "radio:command")
    entered, committed = Event(), Event()

    def pause_before_lock(*values: Any) -> None:
        # Hold only the first save, after its retry lookup and before it can lock the source.
        if "pg_advisory_xact_lock(478033288745)" in values[2] and not entered.is_set():
            entered.set()
            assert committed.wait(timeout=8)

    event.listen(app_engine, "before_cursor_execute", pause_before_lock)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            # This edit names the revision that the privileged save is about to commit.
            edit = pool.submit(
                sources.write_as, admin, "PUT", path, {**body, "name": "Raced", "revision": 2}
            )
            try:
                assert entered.wait(timeout=8)
                enabled = sources.write_as(both, "PUT", path, {**body, **controls, "revision": 1})
            finally:
                committed.set()
            status, problem = edit.result(timeout=20)
    finally:
        event.remove(app_engine, "before_cursor_execute", pause_before_lock)
    assert enabled[0] == 202 and enabled[1]["revision"] == 2
    assert status == 403 and problem["code"] == "permission_denied"
    (saved,) = sources.request("GET", "/direct/sources")
    assert (saved["revision"], saved["settings"]["name"]) == (2, body["name"])
    assert all(saved["settings"][name] == value for name, value in controls.items())


def test_exact_retry_survives_a_later_privileged_enable(sources: SourcesHarness) -> None:
    network = sources.request("POST", "/networks", {"name": "Fictional retry network"})
    body = {
        "name": "Fictional retry radio",
        "network_id": network["id"],
        "transport": "tcp",
        "endpoint": "radio.invalid",
        "expected_node_id": "!12345678",
    }
    path = "/direct/sources/" + sources.request("POST", "/direct/sources", body)["id"]
    admin, both = sources.token("admin"), sources.token("admin", "radio:command")
    renamed, request_key = {**body, "name": "Renamed radio", "revision": 1}, str(uuid4())
    first = sources.write_as(admin, "PUT", path, renamed, key=request_key)
    assert first[0] == 202 and first[1]["revision"] == 2
    enabled = {**renamed, "mqtt_command_radio": True, "revision": 2}
    assert sources.write_as(both, "PUT", path, enabled)[0] == 202

    assert sources.write_as(admin, "PUT", path, renamed, key=request_key) == first
    # Only the exact retry is recovered. Every new edit is checked against the saved controls.
    for revision in (1, 3):
        status, problem = sources.write_as(admin, "PUT", path, {**renamed, "revision": revision})
        assert status == 403 and problem["code"] == "permission_denied"
    (saved,) = sources.request("GET", "/direct/sources")
    assert saved["revision"] == 3 and saved["settings"]["mqtt_command_radio"] is True


def test_service_callers_need_explicit_authority_for_command_controls(
    sources: SourcesHarness,
) -> None:
    network = sources.request("POST", "/networks", {"name": "Fictional service network"})
    service = SourceService(PostgresSourceRepository(sources.database), None)
    plain = DirectSettings(
        "Fictional service radio", network["id"], "tcp", "radio.invalid", "!12345678"
    )
    enabled = replace(plain, mqtt_command_radio=True)

    def refuse(
        settings: DirectSettings, id: str | None = None, revision: int | None = None
    ) -> None:
        with pytest.raises(AuthError) as raised:
            service.save_direct_source(settings, "fixture", str(uuid4()), id, revision)
        assert (raised.value.code, raised.value.status) == ("permission_denied", 403)

    refuse(enabled)
    assert service.direct_sources() == ()
    saved = service.save_direct_source(
        enabled, "fixture", str(uuid4()), allow_command_controls=True
    )
    # Disabling a saved control needs the same authority as enabling it.
    refuse(plain, saved.id, saved.revision)
    (source,) = service.direct_sources()
    assert source.revision == 1 and source.settings.mqtt_command_radio
    with sources.database.session() as session:
        audited = select(func.count()).select_from(AuditRow)
        assert session.scalar(audited.where(AuditRow.action == "direct.source.save")) == 1
    disabled = service.save_direct_source(
        plain, "fixture", str(uuid4()), saved.id, saved.revision, allow_command_controls=True
    )
    # Without a saved or submitted control, ordinary edits need no command authority.
    renamed = replace(plain, name="Renamed service radio")
    edited = service.save_direct_source(
        renamed, "fixture", str(uuid4()), saved.id, disabled.revision
    )
    assert edited.revision == 3


def test_write_only_secrets_cas_and_endpoint_reentry(sources: SourcesHarness) -> None:
    mutation, body = sources.source()
    source_id = mutation["id"]
    before = sources.request("GET", "/snapshot")
    assert before["sources"] == [] and before["fixture"] is False
    inventory = sources.request("GET", "/mqtt/sources")
    assert inventory[0]["credentials_set"] is True
    assert inventory[0]["settings"]["enabled"] is False
    assert SENTINEL not in json.dumps(inventory)
    with sources.database.session() as session:
        row = session.get(SourceConfigurationRow, source_id)
        assert row is not None and row.secret_key_id and row.secret_ciphertext
        clear = sources.opener.open(
            SealedSecret(row.secret_key_id, row.secret_ciphertext),
            SecretBinding("mqtt_credentials", "source", source_id),
        )
        assert json.loads(clear)["password"] == SENTINEL
        for model in (RequestRow, CommittedWork, AuditRow):
            rows = session.scalars(select(model)).all()
            assert SENTINEL not in str([row.__dict__ for row in rows])
        assert SENTINEL not in json.dumps(row.settings)
    sources.project()
    after = sources.request("GET", "/snapshot")
    assert after["sources"][0]["state"] == "disabled" and after["cursor"] != before["cursor"]
    update = {**body, "credentials": None, "revision": 1, "name": "Renamed source"}
    key = str(uuid4())
    first = sources.request("PUT", f"/mqtt/sources/{source_id}", update, key=key)
    assert sources.request("PUT", f"/mqtt/sources/{source_id}", update, key=key) == first
    stale = sources.client.put(
        f"/api/v1/mqtt/sources/{source_id}",
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json=update,
    )
    assert stale.status_code == 409 and stale.json()["code"] == "revision_conflict"
    redirect = {**update, "revision": 2, "hostname": "other-broker.invalid"}
    denied = sources.client.put(
        f"/api/v1/mqtt/sources/{source_id}",
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json=redirect,
    )
    assert denied.status_code == 409 and denied.json()["code"] == "secret_reentry_required"


def test_a_deleted_source_leaves_every_list_and_keeps_its_history(
    sources: SourcesHarness,
) -> None:
    mutation, _ = sources.source()
    source_id = mutation["id"]
    sources.request("POST", f"/mqtt/sources/{source_id}/nodes", {"native_id": "!12345678"})
    sources.request("POST", f"/mqtt/sources/{source_id}/checks")
    sources.project()
    (listed,) = sources.request("GET", "/snapshot")["sources"]
    path = f"/sources/{source_id}"

    def refused(query: str) -> tuple[int, str]:
        response = sources.client.delete(
            f"/api/v1{query}", headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())}
        )
        return response.status_code, response.json()["code"]

    assert refused(f"{path}?revision=2") == (409, "revision_conflict")
    assert refused("/sources/missing?revision=1") == (404, "source_not_found")
    key = str(uuid4())
    first = sources.request("DELETE", f"{path}?revision=1", key=key)
    # The answer can get lost, so the same request finds the same result.
    assert sources.request("DELETE", f"{path}?revision=1", key=key) == first
    assert refused(f"{path}?revision=1") == (404, "source_not_found")
    assert sources.request("GET", "/mqtt/sources") == []
    sources.project()

    snapshot = sources.request("GET", "/snapshot")
    assert snapshot["sources"] == [] and snapshot["bounds"]["total_sources"] == 0
    catalog = PostgresWorkspacePageRepository(sources.database).sources(PageRequest())
    assert catalog.items == ()
    workspace = sources.request("GET", "/workspace")
    assert workspace["options"]["sources"] == []
    # What it recorded still says where it came from.
    (kept,) = workspace["sources"]
    assert (kept["id"], kept["name"], kept["state"]) == (source_id, listed["name"], "deleted")
    assert [node["source_id"] for node in snapshot["nodes"]] == [source_id]
    with sources.database.session() as session:
        for model in (SourceConfigurationRow, SourceCheckRow, SourceHealthRow):
            assert session.scalar(select(func.count()).select_from(model)) == 0
        audited = select(func.count()).select_from(AuditRow)
        assert session.scalar(audited.where(AuditRow.action == "source.delete")) == 1


def test_a_radio_that_sends_or_serves_an_app_is_not_deleted_by_accident(
    sources: SourcesHarness,
) -> None:
    network = sources.request("POST", "/networks", {"name": "Fictional home"})
    service = SourceService(PostgresSourceRepository(sources.database), None)
    radio = DirectSettings(
        "Fictional radio", network["id"], "tcp", "radio.invalid", "!12345678", enabled=True
    )
    commanding = service.save_direct_source(
        replace(radio, mqtt_command_radio=True),
        "fixture",
        str(uuid4()),
        allow_command_controls=True,
    )
    with pytest.raises(AuthError) as denied:
        service.delete_source(commanding.id, commanding.revision, "fixture", str(uuid4()))
    assert (denied.value.code, denied.value.status) == ("permission_denied", 403)
    now = utc_now()
    with sources.database.session() as session:
        session.add(
            VirtualNodeRow(
                id=str(uuid4()),
                name="Fictional phone app",
                source_id=commanding.id,
                port=4403,
                enabled=False,
                lan=False,
                tailnet=False,
                max_sessions=1,
                can_send=False,
                revision=1,
                created_at=now,
                updated_at=now,
            )
        )

    def delete(key: str) -> SourceMutation:
        return service.delete_source(
            commanding.id, commanding.revision, "fixture", key, allow_command_controls=True
        )

    with pytest.raises(SourceError) as used:
        delete(str(uuid4()))
    assert (used.value.code, used.value.status) == ("source_has_phone_app", 409)
    with sources.database.session() as session:
        session.execute(sql_delete(VirtualNodeRow))
    # A running connection can be deleted. Its supervisor no longer finds it.
    runtime = SourceRuntimeRepository(sources.database)
    running = runtime.start_generation(commanding.id, commanding.revision)
    delete(str(uuid4()))
    assert runtime.inventory() == ()
    assert not runtime.health(running, SourceHealth(state="connected"))
    # The same radio can come back, as a new connection.
    again = service.save_direct_source(radio, "fixture", str(uuid4()))
    assert again.id != commanding.id and again.revision == 1


def test_channel_keys_are_sealed_and_revision_changes_fence_sources(
    sources: SourcesHarness,
) -> None:
    mutation, body = sources.source()
    key = base64.b64encode(bytes(range(16))).decode()
    path = f"/networks/{body['network_id']}/channels"
    first = sources.request("PUT", path, {"name": "Fictional", "key": key})
    assert "key" not in first and first["key_set"] is True
    assert sources.request("GET", "/mqtt/sources")[0]["revision"] == 2
    with sources.database.session() as session:
        row = session.get(ChannelRow, first["id"])
        assert row is not None
        assert sources.opener.open(
            SealedSecret(row.secret_key_id, row.secret_ciphertext),
            SecretBinding("channel_key", "channel", row.id),
        ) == bytes(range(16))
    stale = sources.client.put(
        "/api/v1" + path,
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json={"name": "Fictional", "key": key},
    )
    assert stale.status_code == 409
    sources.request("PUT", path, {"name": "Fictional", "key": key, "revision": 1})
    assert sources.request("GET", "/mqtt/sources")[0]["id"] == mutation["id"]
    assert sources.request("GET", "/mqtt/sources")[0]["revision"] == 3


def test_enrollment_and_position_override_are_projector_owned(sources: SourcesHarness) -> None:
    mutation, _ = sources.source()
    enrollment = sources.request(
        "POST", f"/mqtt/sources/{mutation['id']}/nodes", {"native_id": "!11223344"}
    )
    assert sources.request("GET", "/snapshot")["nodes"] == []
    sources.project()
    node = sources.request("GET", "/workspace")["nodes"][0]
    assert node["id"] == enrollment["node_id"] and node["watched"] is True
    assert node["position"] is None and node["last_heard"] is None
    data = sources.request("GET", f"/nodes/{node['id']}/data")
    assert data["native_id"] == "!11223344" and data["identity_state"] == "unverified"
    sources.request(
        "PUT", f"/nodes/{node['id']}/position-override", {"longitude": -80, "latitude": 40}
    )
    assert sources.request("GET", "/workspace")["nodes"][0]["position"] is None
    sources.project()
    assert (
        sources.request("GET", "/workspace")["nodes"][0]["position"]["origin"]
        == "operator_override"
    )
    sources.request("DELETE", f"/nodes/{node['id']}/position-override")
    sources.project()
    assert sources.request("GET", "/workspace")["nodes"][0]["position"] is None


def test_saved_revision_checks_expire_and_do_not_bypass_pending_limit(
    sources: SourcesHarness,
) -> None:
    mutation, body = sources.source()
    path = f"/mqtt/sources/{mutation['id']}/checks"
    check = sources.request("POST", path)
    with sources.database.session() as session:
        row = session.get(SourceCheckRow, check["id"])
        assert row is not None
        row.claimed_by = "fictional-worker"
    denied = sources.client.post(
        "/api/v1" + path, headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())}
    )
    assert denied.status_code == 409 and denied.json()["code"] == "source_check_pending"
    sources.request(
        "PUT", f"/mqtt/sources/{mutation['id']}", {**body, "credentials": None, "revision": 1}
    )
    with sources.database.session() as session:
        queue_work(
            session,
            "mqtt.source.check.finished",
            {"check_id": check["id"], "revision": 1, "state": "succeeded", "code": None},
            "fictional-check-result",
        )
    sources.project()
    assert sources.request("GET", f"/mqtt/checks/{check['id']}")["state"] == "superseded"
    latest = sources.request("POST", path)
    with sources.database.session() as session:
        row = session.get(SourceCheckRow, latest["id"])
        assert row is not None
        row.expires_at = utc_now() - timedelta(seconds=1)
    sources.project()
    assert sources.request("GET", f"/mqtt/checks/{latest['id']}")["state"] == "expired"


def test_health_fences_stale_generation_and_exposes_missing_coverage(
    sources: SourcesHarness,
) -> None:
    mutation, _ = sources.source(enabled=True)
    sources.project()
    now = utc_now()
    with sources.database.session() as session:
        row = session.get(SourceConfigurationRow, mutation["id"])
        assert row is not None
        row.generation = 2
        for generation, at in (
            (1, now),
            (2, now + timedelta(seconds=1)),
            (2, now + timedelta(seconds=120)),
        ):
            queue_work(
                session,
                "mqtt.source.health",
                {
                    "source_id": row.id,
                    "generation": generation,
                    "revision": row.revision,
                    "occurred_at": at.isoformat(),
                    "health": asdict(SourceHealth(state="subscribed", received=generation)),
                },
                str(uuid4()),
            )
    sources.project()
    result = sources.request("GET", "/mqtt/sources")[0]
    assert result["health"]["received"] == 2
    with sources.database.session() as session:
        coverage = session.scalars(
            select(SourceCoverageRow).where(SourceCoverageRow.state == "unknown")
        ).all()
        assert [row.until - row.since for row in coverage] == [timedelta(seconds=119)]


@pytest.mark.parametrize("native", ["!00000000", "!ffffffff", "11223344", "!notanode"])
def test_native_ids_and_secret_errors_are_safe(sources: SourcesHarness, native: str) -> None:
    mutation, _ = sources.source()
    response = sources.client.post(
        f"/api/v1/mqtt/sources/{mutation['id']}/nodes",
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json={"native_id": native, "password": SENTINEL},
    )
    assert response.status_code == 422
    assert SENTINEL not in response.text


def test_fixture_mode_prevents_live_source_mixing(sources: SourcesHarness) -> None:
    with sources.database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.fixture_mode = True
    mutation, body = sources.source()
    response = sources.client.put(
        f"/api/v1/mqtt/sources/{mutation['id']}",
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json={**body, "revision": 1, "enabled": True},
    )
    assert response.status_code == 409 and response.json()["code"] == "fixture_source_active"
    with sources.database.session() as session:
        assert session.scalar(select(NodeProjection)) is None


def test_durable_loss_keeps_original_interval_count_and_recovers_connected_coverage(
    sources: SourcesHarness,
) -> None:
    mutation, _ = sources.source(enabled=True)
    sources.project()
    now = utc_now()
    since, until = now - timedelta(seconds=30), now - timedelta(seconds=20)
    gap_id = str(uuid4())
    with sources.database.session() as session:
        source = session.get(SourceConfigurationRow, mutation["id"])
        state = session.get(RuntimeState, 1)
        assert source is not None and state is not None
        source.generation = 1
        queue_work(
            session,
            "mqtt.source.gap",
            {
                "gap_id": gap_id,
                "source_id": source.id,
                "restore_epoch": str(state.epoch),
                "since": since.isoformat(),
                "until": until.isoformat(),
                "count": 7,
                "reason": "spool_expired",
            },
            "fixture-original-gap",
        )
        queue_work(
            session,
            "mqtt.source.health",
            {
                "source_id": source.id,
                "generation": 1,
                "revision": source.revision,
                "occurred_at": now.isoformat(),
                "health": asdict(SourceHealth(state="subscribed", dropped=3)),
            },
            "fixture-recovered-health",
        )
    sources.project()
    result = sources.request("GET", "/mqtt/sources")[0]
    assert result["health"]["state"] == "subscribed"
    assert result["health"]["dropped"] == 3
    assert result["health"]["recorded_loss"] == 7
    with sources.database.session() as session:
        gap = session.get(SourceCoverageRow, gap_id)
        assert gap is not None and gap.since == since and gap.until == until
        assert gap.dropped_count == 7 and gap.state == "gap"
        newest = session.scalar(
            select(SourceCoverageRow)
            .where(
                SourceCoverageRow.source_id == mutation["id"],
                SourceCoverageRow.kind == "timeline",
            )
            .order_by(
                SourceCoverageRow.until.desc(),
                SourceCoverageRow.since.desc(),
                SourceCoverageRow.id.desc(),
            )
        )
        assert newest is not None and newest.state == "connected"


def test_write_only_secret_retries_reject_changed_values_and_accept_exact_retries(
    sources: SourcesHarness,
) -> None:
    mutation, body = sources.source()
    source_id = mutation["id"]
    path = f"/mqtt/sources/{source_id}"
    request_key = str(uuid4())
    replacement = {
        **body,
        "revision": mutation["revision"],
        "credentials": {"username": "fixture-user", "password": "fixture-first-password"},
    }
    first = sources.request("PUT", path, replacement, key=request_key)
    changed = {
        **replacement,
        "credentials": {"username": "fixture-user", "password": "fixture-second-password"},
    }
    assert sources.request("PUT", path, replacement, key=request_key) == first
    conflict = sources.client.put(
        "/api/v1" + path, json=changed, headers={"Origin": ORIGIN, "Idempotency-Key": request_key}
    )
    assert conflict.status_code == 409 and conflict.json()["code"] == "idempotency_conflict"

    def opened() -> dict[str, str]:
        with sources.database.session() as session:
            row = session.get(SourceConfigurationRow, source_id)
            assert row is not None and row.secret_key_id and row.secret_ciphertext
            return json.loads(
                sources.opener.open(
                    SealedSecret(row.secret_key_id, row.secret_ciphertext),
                    SecretBinding("mqtt_credentials", "source", source_id),
                )
            )

    assert opened()["password"] == "fixture-first-password"
    sources.request("PUT", path, {**changed, "revision": first["revision"]})
    assert opened()["password"] == "fixture-second-password"
    channel_path = f"/networks/{body['network_id']}/channels"
    channel_request = str(uuid4())
    first_key = base64.b64encode(b"a" * 16).decode()
    second_key = base64.b64encode(b"b" * 16).decode()
    channel = sources.request(
        "PUT", channel_path, {"name": "Synthetic", "key": first_key}, key=channel_request
    )
    assert (
        sources.request(
            "PUT", channel_path, {"name": "Synthetic", "key": first_key}, key=channel_request
        )
        == channel
    )
    conflict = sources.client.put(
        "/api/v1" + channel_path,
        json={"name": "Synthetic", "key": second_key},
        headers={"Origin": ORIGIN, "Idempotency-Key": channel_request},
    )
    assert conflict.status_code == 409 and conflict.json()["code"] == "idempotency_conflict"
    with sources.database.session() as session:
        row = session.get(ChannelRow, channel["id"])
        assert row is not None
        opened_key = sources.opener.open(
            SealedSecret(row.secret_key_id, row.secret_ciphertext),
            SecretBinding("channel_key", "channel", row.id),
        )
        assert opened_key == b"a" * 16


@pytest.mark.parametrize(
    ("transport", "endpoint"),
    [("tcp", "gateway.invalid"), ("serial", "/dev/fixture-radio"), ("ble", "02:00:00:00:00:01")],
)
def test_direct_source_configuration_is_disabled_and_uses_shared_fences(
    sources: SourcesHarness,
    transport: str,
    endpoint: str,
) -> None:
    network = sources.request("POST", "/networks", {"name": "Direct fixture"})
    body = {
        "name": "Direct radio",
        "network_id": network["id"],
        "transport": transport,
        "endpoint": endpoint,
        "expected_node_id": "!AABBCCDD",
    }
    request_key = str(uuid4())
    saved = sources.request("POST", "/direct/sources", body, key=request_key)
    assert sources.request("POST", "/direct/sources", body, key=request_key) == saved
    inventory = sources.request("GET", "/direct/sources")
    assert len(inventory) == 1 and inventory[0]["settings"]["enabled"] is False
    assert inventory[0]["settings"]["expected_node_id"] == "!aabbccdd"
    assert sources.request("GET", "/mqtt/sources") == []
    sources.project()
    projected = sources.request("GET", "/snapshot")["sources"][0]
    assert (projected["state"], projected["network_id"]) == ("disabled", network["id"])
    with sources.database.session() as session:
        row = session.get(SourceConfigurationRow, saved["id"])
        assert row is not None and row.kind == "direct"
        assert row.secret_ciphertext is None and row.generation == 0
    changed = sources.client.post(
        "/api/v1/direct/sources",
        headers={"Origin": ORIGIN, "Idempotency-Key": request_key},
        json={**body, "name": "Different"},
    )
    assert changed.status_code == 409 and changed.json()["code"] == "idempotency_conflict"
    checked = sources.client.post(
        f"/api/v1/mqtt/sources/{saved['id']}/checks",
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
    )
    assert checked.status_code == 404
    updated = sources.request(
        "PUT", f"/direct/sources/{saved['id']}", {**body, "revision": 1, "enabled": True}
    )
    assert updated["revision"] == 2
    from bunnyui.storage.source_runtime import SourceRuntimeRepository

    runtime = SourceRuntimeRepository(sources.database)
    launched = runtime.start_generation(saved["id"], 2)
    assert launched.generation == 1 and launched.settings.enabled


def test_direct_paths_cannot_activate_the_same_expected_radio_twice(
    sources: SourcesHarness,
) -> None:
    network = sources.request("POST", "/networks", {"name": "One physical owner"})
    body = {
        "name": "Gateway path",
        "network_id": network["id"],
        "transport": "tcp",
        "endpoint": "gateway.invalid",
        "expected_node_id": "!aabbccdd",
        "enabled": True,
    }
    first = sources.request("POST", "/direct/sources", body)
    second_body = {**body, "transport": "ble", "endpoint": "02:00:00:00:00:01", "enabled": False}
    second = sources.request("POST", "/direct/sources", second_body)
    conflict = sources.client.put(
        f"/api/v1/direct/sources/{second['id']}",
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json={**second_body, "enabled": True, "revision": 1},
    )
    assert conflict.status_code == 409 and conflict.json()["code"] == "radio_ownership_conflict"
    assert "already uses this radio" in conflict.json()["detail"]
    sources.request(
        "PUT", f"/direct/sources/{first['id']}", {**body, "enabled": False, "revision": 1}
    )
    assert (
        sources.request(
            "PUT",
            f"/direct/sources/{second['id']}",
            {**second_body, "enabled": True, "revision": 1},
        )["revision"]
        == 2
    )


def test_enabled_bluetooth_sources_cannot_share_an_address_with_different_node_ids(
    sources: SourcesHarness,
) -> None:
    network = sources.request("POST", "/networks", {"name": "First mesh"})
    other_network = sources.request("POST", "/networks", {"name": "Second mesh"})
    body = {
        "name": "Correct radio",
        "network_id": network["id"],
        "transport": "ble",
        "endpoint": "aa:bb:cc:dd:ee:01",
        "expected_node_id": "!11111111",
        "enabled": True,
    }
    first = sources.request("POST", "/direct/sources", body)
    duplicate = {
        **body,
        "name": "Mistyped identity",
        "network_id": other_network["id"],
        "endpoint": "AA:BB:CC:DD:EE:01",
        "expected_node_id": "!22222222",
    }
    refused = (409, "radio_ownership_conflict")
    enable_key = str(uuid4())
    assert sources.rejected("POST", "/direct/sources", duplicate, key=str(uuid4())) == refused

    # A disabled duplicate can be stored, but not enabled while the owner is enabled.
    second = sources.request("POST", "/direct/sources", {**duplicate, "enabled": False})
    path, enable = f"/direct/sources/{second['id']}", {**duplicate, "revision": 1}
    assert sources.rejected("PUT", path, enable, key=enable_key) == refused
    inventory = {item["id"]: item for item in sources.request("GET", "/direct/sources")}
    assert len(inventory) == 2 and inventory[second["id"]]["revision"] == 1

    # The owner can still be edited, and another address is independent.
    renamed = sources.request(
        "PUT", f"/direct/sources/{first['id']}", {**body, "name": "Renamed", "revision": 1}
    )
    assert renamed["revision"] == 2
    sources.request(
        "POST",
        "/direct/sources",
        {**duplicate, "endpoint": "AA:BB:CC:DD:EE:02", "expected_node_id": "!33333333"},
    )

    # A refusal is not remembered, so the same request succeeds after a handover.
    sources.request(
        "PUT", f"/direct/sources/{first['id']}", {**body, "enabled": False, "revision": 2}
    )
    enabled = sources.request("PUT", path, enable, key=enable_key)
    assert enabled["revision"] == 2
    assert sources.request("PUT", path, enable, key=enable_key) == enabled


def test_enabled_serial_sources_cannot_share_a_path_with_different_node_ids(
    sources: SourcesHarness,
) -> None:
    network = sources.request("POST", "/networks", {"name": "Serial mesh"})
    body = {
        "name": "Correct radio",
        "network_id": network["id"],
        "transport": "serial",
        "endpoint": "/dev/fixture-radio",
        "expected_node_id": "!11111111",
        "enabled": True,
    }
    first = sources.request("POST", "/direct/sources", body)
    duplicate = {**body, "name": "Mistyped identity", "expected_node_id": "!22222222"}
    refused = (409, "radio_ownership_conflict")
    assert sources.rejected("POST", "/direct/sources", duplicate, key=str(uuid4())) == refused

    # A disabled duplicate can be stored, but not enabled while the owner is enabled.
    second = sources.request("POST", "/direct/sources", {**duplicate, "enabled": False})
    path, enable = f"/direct/sources/{second['id']}", {**duplicate, "revision": 1}
    assert sources.rejected("PUT", path, enable, key=str(uuid4())) == refused

    # Device paths are case-sensitive, so a path that differs only in case is distinct.
    for distinct in (
        {"endpoint": "/dev/fixture-other", "expected_node_id": "!33333333"},
        {"endpoint": "/dev/FIXTURE-radio", "expected_node_id": "!44444444"},
    ):
        sources.request("POST", "/direct/sources", {**body, **distinct})

    sources.request(
        "PUT", f"/direct/sources/{first['id']}", {**body, "enabled": False, "revision": 1}
    )
    assert sources.request("PUT", path, enable)["revision"] == 2


def test_enabled_tcp_sources_can_share_a_host_with_different_radios(
    sources: SourcesHarness,
) -> None:
    network = sources.request("POST", "/networks", {"name": "Gateway mesh"})
    body = {
        "name": "Gateway radio",
        "network_id": network["id"],
        "transport": "tcp",
        "endpoint": "gateway.invalid",
        "enabled": True,
    }
    for radio in (
        {"port": 4403, "expected_node_id": "!11111111"},
        {"port": 4404, "expected_node_id": "!22222222"},
    ):
        sources.request("POST", "/direct/sources", {**body, **radio})
    inventory = sources.request("GET", "/direct/sources")
    assert [item["settings"]["enabled"] for item in inventory] == [True, True]


def test_invalid_save_targets_are_reported_before_a_radio_ownership_conflict(
    sources: SourcesHarness,
) -> None:
    mqtt, mqtt_body = sources.source()
    body = {
        "name": "Current owner",
        "network_id": mqtt_body["network_id"],
        "transport": "serial",
        "endpoint": "/dev/fixture-radio",
        "expected_node_id": "!11111111",
        "enabled": True,
    }
    sources.request("POST", "/direct/sources", body)
    spare_body = {**body, "name": "Disabled spare", "enabled": False}
    spare = sources.request("POST", "/direct/sources", spare_body)
    sources.request("PUT", f"/direct/sources/{spare['id']}", {**spare_body, "revision": 1})

    # Each body is valid and collides with the enabled owner's radio.
    for target, revision, expected in (
        (mqtt["id"], 1, (404, "source_not_found")),
        ("source-missing", 1, (404, "source_not_found")),
        (spare["id"], 1, (409, "revision_conflict")),
        (spare["id"], 2, (409, "radio_ownership_conflict")),
    ):
        refused = sources.rejected(
            "PUT", f"/direct/sources/{target}", {**body, "revision": revision}, key=str(uuid4())
        )
        assert refused == expected
    inventory = {item["id"]: item for item in sources.request("GET", "/direct/sources")}
    assert len(inventory) == 2 and inventory[spare["id"]]["revision"] == 2


def test_source_kinds_cannot_be_rebound_through_the_other_api(sources: SourcesHarness) -> None:
    mqtt, mqtt_body = sources.source()
    direct_body = {
        "name": "Not MQTT",
        "network_id": mqtt_body["network_id"],
        "transport": "tcp",
        "endpoint": "gateway.invalid",
        "expected_node_id": "!aabbccdd",
        "revision": 1,
    }
    response = sources.client.put(
        f"/api/v1/direct/sources/{mqtt['id']}",
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json=direct_body,
    )
    assert response.status_code == 404
    direct_body.pop("revision")
    direct = sources.request("POST", "/direct/sources", direct_body)
    response = sources.client.put(
        f"/api/v1/mqtt/sources/{direct['id']}",
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json={**mqtt_body, "revision": 1},
    )
    assert response.status_code == 404
    response = sources.client.post(
        f"/api/v1/mqtt/sources/{direct['id']}/nodes",
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json={"native_id": "!11223344"},
    )
    assert response.status_code == 404
    assert response.json()["code"] == "source_not_found"
    assert response.json()["detail"] == "This connection does not exist."
    with sources.database.session() as session:
        assert (
            session.scalar(select(CommittedWork).where(CommittedWork.kind == "mqtt.node.enroll"))
            is None
        )
    sources.project()
    assert sources.request("GET", "/snapshot")["nodes"] == []


def test_direct_source_validates_endpoint_identity_and_fixture_activation(
    sources: SourcesHarness,
) -> None:
    network = sources.request("POST", "/networks", {"name": "Fixture policies"})
    body = {
        "name": "Direct",
        "network_id": network["id"],
        "transport": "serial",
        "endpoint": "/dev/../../etc/passwd",
        "expected_node_id": "!aabbccdd",
    }
    invalid = sources.client.post(
        "/api/v1/direct/sources",
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json=body,
    )
    assert invalid.status_code == 422
    with sources.database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.fixture_mode = True
    enabled = sources.client.post(
        "/api/v1/direct/sources",
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json={**body, "endpoint": "/dev/fixture-radio", "enabled": True},
    )
    assert enabled.status_code == 409 and enabled.json()["code"] == "fixture_source_active"


def test_expired_override_key_queues_new_work_and_marks_replays(sources: SourcesHarness) -> None:
    path = f"/nodes/{sources.enrolled_node()}/position-override"
    key, place = str(uuid4()), {"longitude": -80, "latitude": 40}
    first = sources.request("PUT", path, place, key=key)
    assert first["duplicate"] is False
    sources.project()
    sources.request("DELETE", path)
    sources.project()
    sources.age_requests(23)
    assert sources.request("PUT", path, place, key=key) == {**first, "duplicate": True}
    sources.project()
    assert sources.position() is None
    sources.age_requests(25)
    renewed = sources.request("PUT", path, place, key=key)
    assert renewed["work_id"] != first["work_id"] and renewed["duplicate"] is False
    assert sources.request("PUT", path, place, key=key) == {**renewed, "duplicate": True}
    sources.project()
    assert sources.position()["origin"] == "operator_override"
    with sources.database.session() as session:
        original = session.get(CommittedWork, UUID(first["work_id"]))
        assert original is not None and original.processed_at is not None
        assert original.idempotency_key == f"expired:{original.id}"
        assert original.payload["longitude"] == -80


def test_expired_key_with_pending_work_still_deduplicates(sources: SourcesHarness) -> None:
    path = f"/nodes/{sources.enrolled_node()}/position-override"
    key, place = str(uuid4()), {"longitude": -80, "latitude": 40}
    first = sources.request("PUT", path, place, key=key)
    sources.age_requests(25)
    assert sources.request("PUT", path, place, key=key) == {**first, "duplicate": True}
    moved = {"longitude": -81, "latitude": 41}
    assert sources.rejected("PUT", path, moved, key=key) == (409, "idempotency_conflict")
    sources.project()
    renewed = sources.request("PUT", path, moved, key=key)
    assert renewed["work_id"] != first["work_id"] and renewed["duplicate"] is False


def test_expired_enrollment_key_watches_the_node_again(sources: SourcesHarness) -> None:
    mutation, _ = sources.source()
    path, key = f"/mqtt/sources/{mutation['id']}/nodes", str(uuid4())
    enrollment = sources.request("POST", path, {"native_id": "!11223344"}, key=key)
    sources.project()
    sources.request("PUT", f"/nodes/{enrollment['node_id']}/watched", {"watched": False})
    sources.project()
    assert sources.request("GET", "/snapshot")["nodes"][0]["watched"] is False
    sources.age_requests(25)
    assert sources.request("POST", path, {"native_id": "!11223344"}, key=key) == enrollment
    sources.project()
    assert sources.request("GET", "/snapshot")["nodes"][0]["watched"] is True


def test_expired_channel_key_releases_every_source_notice_together(
    sources: SourcesHarness,
) -> None:
    mutation, body = sources.source()
    other = sources.request("POST", "/mqtt/sources", {**body, "name": "Second subscription"})
    path, key = f"/networks/{body['network_id']}/channels", str(uuid4())
    channel = {"name": "Fictional", "key": base64.b64encode(b"a" * 16).decode()}
    first = sources.request("PUT", path, channel, key=key)
    sources.project()
    sources.age_requests(25)
    replacement = {
        **channel,
        "key": base64.b64encode(b"b" * 16).decode(),
        "revision": first["revision"],
    }
    with sources.database.session() as session:
        notices = session.scalars(
            select(CommittedWork).where(CommittedWork.idempotency_key.contains(":source:"))
        ).all()
        assert len(notices) == 2
        # One unfinished notice must keep the whole request deduplicated.
        notices[0].processed_at = None
    assert sources.rejected("PUT", path, replacement, key=key) == (409, "idempotency_conflict")
    sources.project()
    assert sources.request("PUT", path, replacement, key=key)["revision"] == 2
    with sources.database.session() as session:
        pending = session.scalars(
            select(CommittedWork).where(CommittedWork.processed_at.is_(None))
        ).all()
        assert {work.payload["source_id"] for work in pending} == {mutation["id"], other["id"]}
    assert [item["revision"] for item in sources.request("GET", "/mqtt/sources")] == [3, 3]


def test_expired_check_key_waits_for_the_check_to_finish(sources: SourcesHarness) -> None:
    mutation, _ = sources.source()
    path, key = f"/mqtt/sources/{mutation['id']}/checks", str(uuid4())
    first = sources.request("POST", path, key=key)
    sources.age_requests(25)
    assert sources.request("POST", path, key=key) == first
    with sources.database.session() as session:
        row = session.get(SourceCheckRow, first["id"])
        assert row is not None
        row.expires_at = utc_now() - timedelta(seconds=1)
    sources.project()
    renewed = sources.request("POST", path, key=key)
    assert renewed["id"] != first["id"] and renewed["state"] == "queued"


def test_expired_create_keys_make_separate_resources(sources: SourcesHarness) -> None:
    network_key, source_key, direct_key = str(uuid4()), str(uuid4()), str(uuid4())
    network = sources.request("POST", "/networks", {"name": "First mesh"}, key=network_key)
    body = {
        "name": "First subscription",
        "network_id": network["id"],
        "hostname": "broker.invalid",
        "topics": ["fictional/2/e/+/+"],
        "credentials": {"username": "fixture-user", "password": "fixture-first-password"},
    }
    direct_body = {
        "name": "First radio",
        "network_id": network["id"],
        "transport": "tcp",
        "endpoint": "gateway.invalid",
        "expected_node_id": "!aabbccdd",
    }
    first = sources.request("POST", "/mqtt/sources", body, key=source_key)
    first_direct = sources.request("POST", "/direct/sources", direct_body, key=direct_key)
    assert sources.request("POST", "/mqtt/sources", body, key=source_key) == first
    sources.project()
    sources.age_requests(25)
    second_network = sources.request("POST", "/networks", {"name": "Second mesh"}, key=network_key)
    assert second_network["id"] != network["id"]
    changed = {
        **body,
        "name": "Second subscription",
        "credentials": {"username": "fixture-user", "password": "fixture-second-password"},
    }
    second = sources.request("POST", "/mqtt/sources", changed, key=source_key)
    # A retry of the second create matches it, although each attempt proposes a new ID.
    assert sources.request("POST", "/mqtt/sources", changed, key=source_key) == second
    second_direct = sources.request(
        "POST", "/direct/sources", {**direct_body, "name": "Second radio"}, key=direct_key
    )
    mqtt = {item["id"]: item["revision"] for item in sources.request("GET", "/mqtt/sources")}
    direct = {item["id"]: item["revision"] for item in sources.request("GET", "/direct/sources")}
    assert mqtt == {first["id"]: 1, second["id"]: 1} and len(mqtt) == 2
    assert direct == {first_direct["id"]: 1, second_direct["id"]: 1} and len(direct) == 2
    assert sources.broker_password(first["id"]) == "fixture-first-password"
    assert sources.broker_password(second["id"]) == "fixture-second-password"


def test_secret_replacement_and_actor_kind_are_audited(sources: SourcesHarness) -> None:
    mutation, body = sources.source(credentials=None)
    session_id = sources.request("GET", "/auth/me")["session_id"]
    issued = sources.request(
        "POST", "/auth/credentials", {"name": "Fixture administrator", "scopes": ["admin"]}
    )
    path = f"/mqtt/sources/{mutation['id']}"
    headers = {"Authorization": f"Bearer {issued['token']}", "Idempotency-Key": str(uuid4())}
    credentials = {"username": "fictional-replacement", "password": SENTINEL}
    # An exact retry returns the first result without a second audit entry.
    for _attempt in range(2):
        replaced = sources.client.put(
            "/api/v1" + path,
            headers=headers,
            json={**body, "credentials": credentials, "revision": 1},
        )
        assert replaced.status_code == 202, replaced.text
    sources.request("PUT", path, {**body, "name": "Renamed source", "revision": 2})
    with sources.database.session() as session:
        rows = session.scalars(select(AuditRow)).all()
        entries = sorted(
            (row.actor_id, row.action) for row in rows if row.target_id == mutation["id"]
        )
        recorded = str([(row.actor_id, row.action, row.target_id, row.result) for row in rows])
    assert entries == [
        (f"credential:{issued['id']}", "source.save"),
        (f"credential:{issued['id']}", "source.secret.replace"),
        (f"session:{session_id}", "source.save"),
        (f"session:{session_id}", "source.save"),
    ]
    for private in (SENTINEL, "fictional-replacement", "mqtt_credentials", issued["token"]):
        assert private not in recorded


@pytest.mark.parametrize("layer", ["api", "domain", "services", "storage"])
def test_every_raised_code_has_its_own_problem_detail(layer: str) -> None:
    codes: dict[str, str] = {}
    for path in sorted((APPLICATION / layer).glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in {"AuthError", "SourceError"}
            ):
                location = f"{path.name}:{node.lineno}"
                code = node.args[0]
                assert isinstance(code, ast.Constant) and isinstance(code.value, str), location
                codes[code.value] = location
    assert codes
    assert {code: at for code, at in codes.items() if code not in DETAILS} == {}


def test_shared_source_details_apply_to_every_source_kind() -> None:
    for code in (
        "fixture_source_active",
        "invalid_ingress_limit",
        "invalid_revision",
        "invalid_source_name",
        "revision_conflict",
        "revision_required",
        "source_limit",
        "source_not_found",
        "source_service_unavailable",
    ):
        assert "mqtt" not in DETAILS[code].lower() and "broker" not in DETAILS[code].lower()
