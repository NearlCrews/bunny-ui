"""Owned PostgreSQL identity review resists forged claims and preserves source histories."""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Event
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.identity import IdentityError
from bunnyui.domain.identity_views import IdentityKeyView
from bunnyui.domain.ingestion import NodeClaim, TelemetryValue
from bunnyui.domain.observations import NodeNotFound
from bunnyui.domain.sources import SourceError, mesh_node_id
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.database import Database
from bunnyui.storage.identities import PostgresIdentityRepository
from bunnyui.storage.identity_tables import IdentityTrustRow
from bunnyui.storage.ingestion import PostgresIngestionRepository
from bunnyui.storage.meshcore_ingestion import meshcore_node_id
from bunnyui.storage.models import NodeProjection, SourceProjection
from bunnyui.storage.source_tables import NodeIdentityRow, SourceConfigurationRow
from sqlalchemy import event, select, text

from backend.tests.meshcore import test_projection as meshcore
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, observation, seed

pytestmark = pytest.mark.integration
KEY_A, KEY_B = b"a" * 32, b"b" * 32
NETWORK = "fictional-network"
TARGET = mesh_node_id(NETWORK, 0x12345678)
GATEWAY = mesh_node_id(NETWORK, 0x87654321)


def observed(database: Database) -> PostgresIdentityRepository:
    ingress = seed(database)
    sample = replace(observation(), node_claim=NodeClaim(0x12345678, public_key=KEY_A))
    apply(database, ingress, delivery("identity-first", sample))
    return PostgresIdentityRepository(database)


def projected(database: Database, node_id: str = TARGET) -> tuple[str, set[str]]:
    with database.session() as session:
        identity = session.get(NodeIdentityRow, node_id)
        assert identity is not None
        return identity.identity_state, set(identity.notes)


def test_only_a_trusted_key_removes_the_unverified_identity_note(database: Database) -> None:
    repository = observed(database)
    state, notes = projected(database)
    assert state == "unverified" and "identity_claim_unverified" in notes
    with database.session() as session:
        identity = session.get(NodeIdentityRow, TARGET)
        assert identity is not None
        # An enrolled node carries its own form of the same note.
        identity.notes = [*identity.notes, "mqtt_identity_claim_unverified", "unrelated_note"]
    repository.pin_key(TARGET, KEY_A, 1, "owner", str(uuid4()))
    state, notes = projected(database)
    assert state == "operator_pinned" and "unrelated_note" in notes
    assert not notes & {"identity_claim_unverified", "mqtt_identity_claim_unverified"}
    forged = replace(
        observation(NOW + timedelta(seconds=1)),
        packet_id=101,
        node_claim=NodeClaim(0x12345678, public_key=KEY_B),
    )
    apply(database, PostgresIngestionRepository(database), delivery("later-forgery", forged))
    assert projected(database) == (state, notes | {"unverified_public_key_claim"})


def test_an_unverified_conflict_keeps_the_unverified_identity_note(database: Database) -> None:
    observed(database)
    other = replace(
        observation(NOW + timedelta(seconds=1)),
        packet_id=101,
        node_claim=NodeClaim(0x12345678, public_key=KEY_B),
    )
    apply(database, PostgresIngestionRepository(database), delivery("unsigned-other", other))
    state, notes = projected(database)
    assert state == "conflicted"
    assert {"identity_claim_unverified", "public_key_claim_conflict"} <= notes


def test_a_second_trusted_key_is_a_conflict_and_not_a_forged_claim(database: Database) -> None:
    ingress = seed(database)
    with database.session() as session:
        config = session.get(SourceConfigurationRow, "fictional-source")
        assert config is not None
        config.kind = "direct"
        config.settings = {**config.settings, "expected_node_id": "!12345678"}
    for index, key in enumerate((KEY_A, KEY_B)):
        sample = replace(
            observation(NOW + timedelta(seconds=index)),
            packet_id=200 + index,
            connection="serial",
            gateway_id=0x12345678,
            ingest_class="device_cache",
            notes=("direct_radio_handshake",),
            node_claim=NodeClaim(0x12345678, public_key=key),
        )
        apply(database, ingress, delivery(f"handshake-{index}", sample))
    view = PostgresIdentityRepository(database).key(TARGET)
    # The first trusted key stays selected, and its trust is not lowered.
    assert view.conflict and view.trust == "direct_handshake" and not view.unverified_claim
    state, notes = projected(database)
    assert state == "conflicted" and "public_key_claim_conflict" in notes
    assert "unverified_public_key_claim" not in notes


def test_pin_is_revisioned_retryable_and_audited_without_changing_observations(
    database: Database,
) -> None:
    repository = observed(database)
    before = repository.key(TARGET)
    assert before.revision == 1 and not before.conflict
    request = str(uuid4())
    pinned = repository.pin_key(TARGET, KEY_A, before.revision, "owner", request)
    assert pinned.trust == "operator_pinned" and pinned.revision == 2
    assert repository.pin_key(TARGET, KEY_A, before.revision, "owner", request) == pinned
    with pytest.raises(SourceError, match="idempotency_conflict"):
        repository.pin_key(TARGET, KEY_B, before.revision, "owner", request)
    with pytest.raises(SourceError, match="revision_conflict"):
        repository.pin_key(TARGET, KEY_B, before.revision, "owner", str(uuid4()))
    with database.session() as session:
        actions = list(
            session.scalars(select(AuditRow).where(AuditRow.action == "identity.key.pin"))
        )
        assert len(actions) == 1 and actions[0].target_id == TARGET
        node = session.get(NodeProjection, TARGET)
        assert node is not None and not node.watched


def test_unsigned_forgery_cannot_freeze_pinned_identity_and_repeats_are_bounded(
    database: Database,
) -> None:
    repository = observed(database)
    pinned = repository.pin_key(TARGET, KEY_A, 1, "owner", str(uuid4()))
    for index in range(5):
        sample = replace(
            observation(NOW + timedelta(seconds=index + 1)),
            packet_id=100 + index,
            node_claim=NodeClaim(0x12345678, public_key=KEY_B),
        )
        apply(database, PostgresIngestionRepository(database), delivery(f"forgery-{index}", sample))
    result = repository.key(TARGET)
    assert result.public_key == pinned.public_key and result.trust == "operator_pinned"
    assert result.unverified_claim and not result.conflict
    assert result.revision == pinned.revision + 2
    assert len(repository.history(TARGET, None, 100).entries) <= 5
    with database.session() as session:
        identity = session.get(NodeIdentityRow, TARGET)
        assert identity is not None and identity.identity_state == "operator_pinned"
        assert "unverified_public_key_claim" in identity.notes


def test_unverified_conflict_requires_explicit_resolution_and_retains_key_history(
    database: Database,
) -> None:
    repository = observed(database)
    sample = replace(
        observation(NOW + timedelta(seconds=1)),
        packet_id=101,
        node_claim=NodeClaim(0x12345678, public_key=KEY_B),
    )
    apply(database, PostgresIngestionRepository(database), delivery("unverified-mismatch", sample))
    conflict = repository.key(TARGET)
    assert conflict.conflict and conflict.conflicting_key
    pinned = repository.pin_key(TARGET, KEY_B, conflict.revision, "owner", str(uuid4()))
    assert not pinned.conflict and pinned.public_key == conflict.conflicting_key
    history = repository.history(TARGET, None, 1)
    assert len(history.entries) == 1 and history.next_after is not None
    continued = repository.history(TARGET, history.next_after, 100)
    assert len(continued.entries) == 2
    assert len({row.public_key for row in (*history.entries, *continued.entries)}) == 2


@pytest.mark.parametrize("connection", ["serial", "bluetooth", "tcp"])
def test_verified_local_handshake_establishes_trust_but_remote_claim_does_not(
    database: Database,
    connection: str,
) -> None:
    ingress = seed(database)
    with database.session() as session:
        config = session.get(SourceConfigurationRow, "fictional-source")
        assert config is not None
        config.kind = "direct"
        config.settings = {**config.settings, "expected_node_id": "!12345678"}
    sample = replace(
        observation(),
        connection=connection,
        gateway_id=0x12345678,
        ingest_class="device_cache",
        notes=("direct_radio_handshake",),
        node_claim=NodeClaim(0x12345678, public_key=KEY_A),
    )
    apply(database, ingress, delivery("handshake", sample))
    repository = PostgresIdentityRepository(database)
    assert repository.key(TARGET).trust == "direct_handshake"
    state, notes = projected(database)
    assert state == "direct_handshake" and "identity_claim_unverified" not in notes
    forged = replace(
        sample,
        received_at=NOW + timedelta(seconds=1),
        packet_id=102,
        ingest_class="live",
        node_claim=NodeClaim(0x12345678, public_key=KEY_B),
    )
    apply(database, ingress, delivery("remote-forgery", forged))
    assert not repository.key(TARGET).conflict
    assert repository.key(TARGET).unverified_claim
    assert projected(database) == (state, notes | {"unverified_public_key_claim"})


def test_mqtt_handshake_note_does_not_assert_local_trust(database: Database) -> None:
    ingress = seed(database)
    sample = replace(
        observation(),
        connection="serial",
        gateway_id=0x12345678,
        ingest_class="device_cache",
        notes=("direct_radio_handshake",),
        node_claim=NodeClaim(0x12345678, public_key=KEY_A),
    )
    apply(database, ingress, delivery("forged-handshake", sample))
    assert PostgresIdentityRepository(database).key(TARGET).trust == "unverified_claim"


def test_linking_is_reversible_and_does_not_move_node_identity_or_watch_state(
    database: Database,
) -> None:
    repository = observed(database)
    with database.session() as session:
        before = [
            (node.id, node.watched, node.network_id)
            for node in session.scalars(select(NodeProjection).order_by(NodeProjection.id))
        ]
    request = str(uuid4())
    group = repository.link((TARGET, GATEWAY), "owner", request)
    assert group.active and set(group.members) == {TARGET, GATEWAY}
    assert repository.link((GATEWAY, TARGET), "owner", request) == group
    assert repository.links(TARGET, None, 10).groups == (group,)
    assert repository.links(TARGET, None, 10, True).groups == (group,)
    assert repository.links(TARGET, None, 10, False).groups == ()
    with pytest.raises(SourceError, match="identity_already_linked"):
        repository.link((TARGET, GATEWAY), "owner", str(uuid4()))
    remove_request = str(uuid4())
    removed = repository.unlink(group.id, group.revision, "owner", remove_request)
    assert not removed.active and removed.revision == 2
    assert repository.links(TARGET, None, 10, True).groups == ()
    assert repository.links(TARGET, None, 10, False).groups == (removed,)
    assert repository.unlink(group.id, group.revision, "owner", remove_request) == removed
    replacement = repository.link((TARGET, GATEWAY), "owner", str(uuid4()))
    assert replacement.id != group.id
    with database.session() as session:
        after = [
            (node.id, node.watched, node.network_id)
            for node in session.scalars(select(NodeProjection).order_by(NodeProjection.id))
        ]
    assert after == before


def test_cross_network_link_is_rejected_without_partial_group(database: Database) -> None:
    repository = observed(database)
    with database.session() as session:
        node = session.get(NodeProjection, GATEWAY)
        assert node is not None
        node.network_id = "other-network"
    with pytest.raises(IdentityError, match="link_network_mismatch"):
        repository.link((TARGET, GATEWAY), "owner", str(uuid4()))
    assert repository.links(TARGET, None, 50).groups == ()


def test_concurrent_pin_cannot_lose_unreviewed_revision(database: Database) -> None:
    repository = observed(database)

    def change(key: bytes) -> str:
        try:
            repository.pin_key(TARGET, key, 1, "owner", str(uuid4()))
        except SourceError as error:
            return error.code
        return "saved"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(change, (KEY_A, KEY_B))) == ["revision_conflict", "saved"]
    assert repository.key(TARGET).revision == 2


def blocks_another(database: Database, pid: int) -> bool:
    with database.session() as session:
        return bool(
            session.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                    "WHERE CAST(:pid AS integer) = ANY(pg_blocking_pids(pid)))"
                ),
                {"pid": pid},
            )
        )


def pin_before_metadata_write(
    database: Database, node_id: str, key: bytes, revision: int, project: Callable[[], object]
) -> IdentityKeyView:
    """Pin a key after the projector has read the node's notes and before it writes them.

    The projector continues once the pin has committed, or once the pin waits for its lock.
    """
    identities = PostgresIdentityRepository(database)
    started = Event()
    pins: list[Future[IdentityKeyView]] = []

    def start_pin(*values: Any) -> None:
        if started.is_set() or not values[2].startswith("UPDATE node_identity_projection"):
            return
        # The pin writes the same table, so its own statement must not start another one.
        started.set()
        pid = values[0].connection.driver_connection.info.backend_pid
        pin = pool.submit(identities.pin_key, node_id, key, revision, "owner", str(uuid4()))
        pins.append(pin)
        deadline = monotonic() + 8
        while not pin.done() and not blocks_another(database, pid):
            assert monotonic() < deadline, "the pin neither finished nor waited"
            sleep(0.01)

    with ThreadPoolExecutor(max_workers=1) as pool:
        event.listen(database.engine, "before_cursor_execute", start_pin)
        try:
            project()
        finally:
            event.remove(database.engine, "before_cursor_execute", start_pin)
        (pin,) = pins
        return pin.result(timeout=20)


def test_telemetry_without_a_key_cannot_restore_a_note_that_a_pin_removed(
    database: Database,
) -> None:
    ingress = seed(database)
    cached = replace(
        observation(),
        packet_id=0,
        ingest_class="device_cache",
        node_claim=NodeClaim(0x12345678, public_key=KEY_A),
        telemetry=(TelemetryValue("battery_level", 80.0, "%"),),
    )
    apply(database, ingress, delivery("cached", cached))
    unverified = {"identity_claim_unverified", "fallback_metadata_unverified"}
    assert projected(database) == ("unverified", unverified)
    # Live telemetry replaces the cached metric, so the projector also rewrites the notes.
    live = replace(
        observation(NOW + timedelta(seconds=1)),
        packet_id=101,
        telemetry=(TelemetryValue("battery_level", 79.0, "%"),),
    )
    pinned = pin_before_metadata_write(
        database, TARGET, KEY_A, 1, lambda: apply(database, ingress, delivery("live", live))
    )
    assert (pinned.trust, pinned.revision) == ("operator_pinned", 2)
    assert PostgresIdentityRepository(database).key(TARGET) == pinned
    assert projected(database) == ("operator_pinned", set())
    with database.session() as session:
        identity = session.get(NodeIdentityRow, TARGET)
        assert identity is not None and identity.metadata_at == live.received_at
        assert [(row["value"], row["ingest_class"]) for row in identity.metrics] == [(79.0, "live")]


def test_meshcore_contact_cannot_restore_a_note_that_a_pin_removed(database: Database) -> None:
    ingress = meshcore.seed(database)
    meshcore.apply(database, ingress, meshcore.delivery("heard", meshcore.heard()))
    target = meshcore.node(meshcore.SENDER)
    assert projected(database, target) == ("unverified", {"identity_claim_unverified"})
    contact = meshcore.delivery("contact", meshcore.contact(meshcore.NOW, "Cached name"))
    pinned = pin_before_metadata_write(
        database,
        target,
        bytes.fromhex(meshcore.SENDER),
        0,
        lambda: meshcore.apply(database, ingress, contact),
    )
    assert (pinned.trust, pinned.revision) == ("operator_pinned", 1)
    assert projected(database, target) == (
        "operator_pinned",
        {"name_from_fallback_metadata", "fallback_metadata_unverified"},
    )
    with database.session() as session:
        node = session.get(NodeProjection, target)
        assert node is not None and node.name == "Cached name"


def test_pin_of_the_longest_meshcore_identity_is_audited_in_full(database: Database) -> None:
    network, key = "n" * 46, "a1" * 32
    target = meshcore_node_id(network, key)
    assert len(target) == 120
    with database.session() as session:
        session.add(
            SourceProjection(
                id="longest-source",
                name="Longest source",
                protocol="meshcore",
                state="unknown",
                capabilities=["observe"],
            )
        )
        session.flush()
        session.add(
            NodeProjection(
                id=target,
                name="Longest node",
                protocol="meshcore",
                network_id=network,
                source_id="longest-source",
                watched=False,
            )
        )
        session.add(
            NodeIdentityRow(
                id=target,
                network_id=network,
                protocol="meshcore",
                native_id=None,
                native_key=key,
                public_key=None,
                identity_state="public_key_verified",
                notes=["advert_signature_verified"],
                metadata_at=None,
                name_at=None,
                metrics=[],
            )
        )
    repository = PostgresIdentityRepository(database)
    pinned = repository.pin_key(target, bytes.fromhex(key), 0, "owner", str(uuid4()))
    assert (pinned.node_id, pinned.trust, pinned.revision) == (target, "operator_pinned", 1)
    assert repository.key(target) == pinned
    history = repository.history(target, None, 10).entries
    assert {(row.node_id, row.action, row.trust) for row in history} == {
        (target, "legacy_baseline", "signature_verified"),
        (target, "operator_pinned", "operator_pinned"),
    }
    assert {row.public_key for row in history} == {pinned.public_key}
    assert projected(database, target) == ("operator_pinned", {"advert_signature_verified"})
    with database.session() as session:
        audited = session.scalars(
            select(AuditRow.target_id).where(AuditRow.action == "identity.key.pin")
        ).all()
        assert audited == [target]
        assert session.get(IdentityTrustRow, target) is not None


def test_unknown_node_does_not_create_identity(database: Database) -> None:
    repository = PostgresIdentityRepository(database)
    with pytest.raises(NodeNotFound):
        repository.pin_key("missing", KEY_A, 0, "owner", str(uuid4()))
    with database.session() as session:
        assert list(session.scalars(select(IdentityTrustRow))) == []


def test_link_candidates_show_names_native_ids_and_exact_paging_without_cross_networks(
    database: Database,
) -> None:
    repository = observed(database)
    with database.session() as session:
        gateway = session.get(NodeProjection, GATEWAY)
        assert gateway is not None
        gateway.name = "Straße successor"
        session.add_all(
            [
                NodeProjection(
                    id=id,
                    name="Straße successor",
                    protocol=protocol,
                    network_id=network,
                    source_id="fictional-source",
                    watched=False,
                )
                for id, network, protocol in (
                    ("another-successor", NETWORK, "meshtastic"),
                    ("other-network-peer", "other-network", "meshtastic"),
                    ("other-protocol-peer", NETWORK, "meshcore"),
                )
            ]
        )
    first = repository.candidates(TARGET, "STRASSE", None, 1)
    assert len(first.candidates) == 1 and first.next_after
    second = repository.candidates(TARGET, "STRASSE", first.next_after, 1)
    assert len(second.candidates) == 1 and second.next_after is None
    assert {row.node_id for row in (*first.candidates, *second.candidates)} == {
        GATEWAY,
        "another-successor",
    }
    native = repository.candidates(TARGET, "!87654321", None, 10)
    assert len(native.candidates) == 1
    assert native.candidates[0].native_id == "!87654321"
    assert native.candidates[0].name == "Straße successor"
    assert repository.candidates(TARGET, "%", None, 10).candidates == ()
    group = repository.link((TARGET, GATEWAY), "owner", str(uuid4()))
    assert repository.candidates(TARGET, "!87654321", None, 10).candidates == ()
    repository.unlink(group.id, group.revision, "owner", str(uuid4()))
    assert repository.candidates(TARGET, "!87654321", None, 10) == native
    with pytest.raises(NodeNotFound):
        repository.candidates("missing", "", None, 10)
