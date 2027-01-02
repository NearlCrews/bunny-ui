"""Actual PostgreSQL concurrent startup and transactional DDL failure recovery."""

import base64
import json
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.identity import KeyTrust
from bunnyui.domain.sources import mesh_node_id
from bunnyui.storage.commands import PostgresCommandRepository
from bunnyui.storage.database import SCHEMA_REVISION, Database, sqlstate
from bunnyui.storage.evidence_tables import TRACEROUTE_RECEIPTS
from bunnyui.storage.identities import PostgresIdentityRepository
from bunnyui.storage.identity_keys import project_key_claim
from bunnyui.storage.ingestion import ensure_ingestion_partitions
from bunnyui.storage.meshcore_ingestion import meshcore_node_id
from bunnyui.storage.migrations import migrate
from bunnyui.storage.models import Base, NodeProjection, RuntimeState, SourceProjection
from bunnyui.storage.owner_operations import GRANTS
from bunnyui.storage.source_tables import NodeIdentityRow
from bunnyui.storage.sources import PostgresSourceRepository
from sqlalchemy import text
from sqlalchemy.exc import DataError, OperationalError, ProgrammingError

from backend.tests.evidence.support import downgrade

pytestmark = pytest.mark.integration


@contextmanager
def empty_schema(parent: Database) -> Generator[tuple[Database, str]]:
    schema = "ht_migration_" + uuid4().hex
    with parent.session() as session:
        session.execute(text(f'CREATE SCHEMA "{schema}"'))
    isolated = Database(parent.engine.url, schema=schema)
    try:
        yield isolated, schema
    finally:
        isolated.dispose()
        with parent.session() as session:
            session.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


def test_a_job_does_not_wait_long_for_a_lock(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def upgrade(configuration: Config, _target: str) -> None:
        connection = configuration.attributes["connection"]
        seen.append(connection.exec_driver_sql("SHOW lock_timeout").scalar_one())

    monkeypatch.setattr("bunnyui.storage.migrations.command.upgrade", upgrade)
    migrate(database)
    assert seen == ["30s"]
    # The other jobs use ordinary sessions, in which no statement takes longer than this.
    with database.session() as session:
        assert session.execute(text("SHOW statement_timeout")).scalar_one() == "10s"


def test_a_lock_of_another_session_ends_the_migration(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bunnyui.storage.migrations.LOCK_TIMEOUT", "200ms")
    with empty_schema(database) as (isolated, _schema):
        migrate(isolated)
        with isolated.session() as session:
            session.execute(text("LOCK TABLE alembic_version"))
            with pytest.raises(OperationalError) as caught:
                migrate(isolated)
    assert sqlstate(caught.value) == "55P03"


def schema_tables(database: Database, schema: str) -> set[str]:
    with database.session() as session:
        return set(
            session.execute(
                text("""SELECT table_name FROM information_schema.tables t
                    WHERE table_schema=:schema AND NOT EXISTS (
                        SELECT 1 FROM pg_inherits i JOIN pg_class c ON c.oid=i.inhrelid
                        JOIN pg_namespace n ON n.oid=c.relnamespace
                        WHERE c.relname=t.table_name AND n.nspname=t.table_schema)"""),
                {"schema": schema},
            ).scalars()
        )


def test_two_simultaneous_migrators_complete_one_valid_schema(database: Database) -> None:
    with empty_schema(database) as (first, schema):
        second = Database(first.engine.url, schema=schema)
        barrier = Barrier(2)

        def simultaneous_migration(candidate: Database) -> UUID:
            barrier.wait(timeout=10)
            migrate(candidate)
            assert candidate.schema_ready()
            with candidate.session() as session:
                state = session.get(RuntimeState, 1)
                assert state is not None
                return state.epoch

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [
                    pool.submit(simultaneous_migration, candidate) for candidate in (first, second)
                ]
                epochs = [future.result(timeout=20) for future in futures]
            assert epochs[0] == epochs[1]
            assert schema_tables(first, schema) == {
                *Base.metadata.tables,
                TRACEROUTE_RECEIPTS.name,
                GRANTS.name,
                "alembic_version",
            }
            with first.session() as session:
                assert session.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalars().all() == [SCHEMA_REVISION]
                rows = session.execute(
                    text("SELECT sequence, retained_from, transmissions_paused FROM runtime_state")
                ).all()
                assert rows == [(0, 1, True)]
                assert session.execute(text("SELECT count(*) FROM auth_owner")).scalar_one() == 0
        finally:
            second.dispose()


def test_later_revision_failure_rolls_back_prior_ddl_and_releases_migration_lock(
    database: Database,
) -> None:
    with empty_schema(database) as (candidate, schema):
        # A real pre-existing conflict makes revision002 fail after revision001
        # created its tables. No migration function or database behavior is mocked.
        with candidate.session() as session:
            session.execute(text("CREATE TABLE auth_owner (fixture_marker integer NOT NULL)"))
            session.execute(text("INSERT INTO auth_owner (fixture_marker) VALUES (7)"))
        with pytest.raises(ProgrammingError):
            migrate(candidate)
        assert schema_tables(candidate, schema) == {"auth_owner"}
        assert not candidate.schema_ready()
        with candidate.session() as session:
            assert session.execute(text("SELECT fixture_marker FROM auth_owner")).scalar_one() == 7
            session.execute(text("DROP TABLE auth_owner"))
        migrate(candidate)
        assert candidate.schema_ready()
        assert schema_tables(candidate, schema) == {
            *Base.metadata.tables,
            TRACEROUTE_RECEIPTS.name,
            GRANTS.name,
            "alembic_version",
        }


def test_mqtt_configuration_and_pending_checks_survive_direct_source_upgrade(
    database: Database,
) -> None:
    with empty_schema(database) as (candidate, _schema):
        migrate(candidate, "20261223_05")
        with candidate.session() as session:
            original_epoch = session.execute(
                text("SELECT epoch FROM runtime_state WHERE id = 1")
            ).scalar_one()
            session.execute(
                text(
                    "INSERT INTO network_config VALUES "
                    "('prior-network', 'Prior mesh', 'meshtastic')"
                )
            )
            session.execute(
                text("""INSERT INTO mqtt_source_config
                (id,network_id,revision,generation,client_id,settings,secret_key_id,secret_ciphertext)
                VALUES ('prior-source','prior-network',7,3,'prior-client',
                CAST(:settings AS jsonb),'prior-key',decode('010203','hex'))"""),
                {"settings": '{"name":"Prior source","enabled":false}'},
            )
            session.execute(
                text("""INSERT INTO source_check
                (id,source_id,revision,created_at,expires_at,result)
                VALUES ('prior-check','prior-source',7,now(),now()+interval '1 minute',
                '{"state":"queued"}'::jsonb)""")
            )
        migrate(candidate)
        assert candidate.schema_ready()
        with candidate.session() as session:
            row = session.execute(
                text("""SELECT kind,revision,generation,client_id,
                secret_key_id,secret_ciphertext FROM source_configuration
                WHERE id='prior-source'""")
            ).one()
            assert tuple(row) == ("mqtt", 7, 3, "prior-client", "prior-key", bytes([1, 2, 3]))
            assert (
                session.execute(
                    text("SELECT source_id FROM source_check WHERE id='prior-check'")
                ).scalar_one()
                == "prior-source"
            )
            state = session.get(RuntimeState, 1)
            assert state is not None and state.epoch == original_epoch


def test_name_claim_time_backfill_repairs_masked_names_without_trusting_caches(
    database: Database,
) -> None:
    network, day = "prior-network", datetime(2026, 12, 23, tzinfo=UTC)
    measured_at = day + timedelta(hours=10, minutes=30)
    renamed_at = day + timedelta(hours=10, minutes=20)
    # Native ID, name before the upgrade, and whether that name came from a cache.
    nodes = ((1, "Old", False), (2, "Kept", False), (3, "Cached", True), (4, "!00000004", False))
    # Sender, claimed node, name, minutes after 10:00, ingest class, and replay state.
    claims = (
        (1, 1, "Old", -60, "live", False),
        (1, 1, "New", 20, "delayed", False),
        (1, 1, "Replayed", 25, "live", True),
        (1, 1, "Retained", 26, "retained", False),
        (1, 2, "Claim about another node", 27, "live", False),
        (1, 1, "", 28, "live", False),
        (3, 3, "Cached", 10, "device_cache", False),
    )
    with empty_schema(database) as (candidate, _schema):
        migrate(candidate, "20261223_06")
        with candidate.session() as session:
            session.add(
                SourceProjection(
                    id="prior-source",
                    name="Prior source",
                    protocol="meshtastic",
                    state="unknown",
                    capabilities=["observe:read"],
                )
            )
            session.flush()
            for native, name, cached in nodes:
                id = mesh_node_id(network, native)
                session.execute(
                    text("""INSERT INTO node_projection
                    (id,name,protocol,network_id,source_id,watched)
                    VALUES (:id,:name,'meshtastic',:network,'prior-source',:watched)"""),
                    {"id": id, "name": name, "network": network, "watched": native == 1},
                )
                # The mapped class already has the new column, so use the old shape here.
                session.execute(
                    text("""INSERT INTO node_identity_projection
                    (id,network_id,native_id,identity_state,notes,metadata_at,metrics)
                    VALUES (:id,:network,:native,'unverified',CAST(:notes AS jsonb),:at,
                    CAST('[]' AS jsonb))"""),
                    {
                        "id": id,
                        "network": network,
                        "native": native,
                        "notes": json.dumps(["name_from_fallback_metadata"] if cached else []),
                        "at": measured_at,
                    },
                )
            ensure_ingestion_partitions(session, (day.date(),))
            for index, (sender, native, name, minutes, ingest_class, replay) in enumerate(claims):
                # Insert the pre-08 shape without relying on the current mapped columns.
                session.execute(
                    text("""INSERT INTO observation_history
                    (received_at,receipt_id,network_id,source_id,native_sender,packet_id,
                     logical_id,counts_as_traffic,possible_replay,notes,payload)
                    VALUES (:at,:receipt,:network,'prior-source',:sender,:packet,:logical,
                            :counted,:replay,'[]'::jsonb,CAST(:payload AS jsonb))"""),
                    {
                        "at": day + timedelta(hours=10, minutes=minutes),
                        "receipt": f"receipt-{index}",
                        "network": network,
                        "sender": sender,
                        "packet": index + 1,
                        "logical": f"packet-{index}",
                        "counted": ingest_class in {"live", "delayed"} and not replay,
                        "replay": replay,
                        "payload": json.dumps(
                            {
                                "ingest_class": ingest_class,
                                "node_claim": {"native_id": native, "name": name},
                            }
                        ),
                    },
                )
        migrate(candidate)
        assert candidate.schema_ready()
        with candidate.session() as session:
            result: dict[int, tuple[str, datetime | None]] = {}
            for native, _name, _cached in nodes:
                id = mesh_node_id(network, native)
                node, identity = session.get(NodeProjection, id), session.get(NodeIdentityRow, id)
                assert node is not None and identity is not None
                assert identity.metadata_at == measured_at and node.watched == (native == 1)
                result[native] = (node.name, identity.name_at)
            assert result == {
                1: ("New", renamed_at),
                # No claim survives, so nothing older than the metadata can replace this name.
                2: ("Kept", measured_at),
                3: ("Cached", None),
                4: ("!00000004", None),
            }
            source = session.get(SourceProjection, "prior-source")
            assert source is not None and source.capabilities == ["observe"]


ACCEPTED_M3D = "20261224_12"
CLAIMED_KEY, VERIFIED_KEY = b"k" * 32, "a1" * 32
KEPT, REVIEWED = mesh_node_id("prior-network", 1), mesh_node_id("prior-network", 2)
VERIFIED = meshcore_node_id("prior-meshcore", VERIFIED_KEY)
# A direct source as revision 12 stored it, without any MQTT command or proxy field.
M3D_SETTINGS: dict[str, Any] = {
    "name": "Prior radio",
    "network_id": "prior-network",
    "transport": "tcp",
    "endpoint": "radio.invalid",
    "expected_node_id": "!00000001",
    "port": 4403,
    "baudrate": 115200,
    "enabled": False,
    "ingress_per_second": 100,
    "operation_timeout_seconds": 15,
    "handshake_timeout_seconds": 90,
}


def populate_accepted_m3d(database: Database) -> None:
    """Store M3d rows with their own columns, without relying on the current mapped classes."""
    conflicted = ["identity_claim_unverified", "public_key_claim_conflict"]
    signed = ["advert_signature_verified"]
    with database.session() as session:
        for id, protocol in (("prior-network", "meshtastic"), ("prior-meshcore", "meshcore")):
            session.execute(
                text("INSERT INTO network_config (id,name,protocol) VALUES (:id,:id,:protocol)"),
                {"id": id, "protocol": protocol},
            )
        session.execute(
            text("""INSERT INTO source_configuration
                (id,kind,network_id,revision,generation,client_id,settings)
                VALUES ('prior-direct','direct','prior-network',3,2,'prior-direct-client',
                CAST(:settings AS jsonb))"""),
            {"settings": json.dumps(M3D_SETTINGS)},
        )
        session.execute(
            text("""INSERT INTO source_projection (id,name,protocol,state,capabilities)
                VALUES ('prior-direct','Prior radio','meshtastic','unknown',
                CAST('["observe"]' AS jsonb))""")
        )
        for id, native_id, native_key, public_key, state, notes in (
            (KEPT, 1, None, CLAIMED_KEY, "conflicted", conflicted),
            (REVIEWED, 2, None, CLAIMED_KEY, "conflicted", conflicted),
            (VERIFIED, None, VERIFIED_KEY, None, "public_key_verified", signed),
        ):
            scope = {
                "id": id,
                "protocol": "meshtastic" if native_key is None else "meshcore",
                "network": "prior-network" if native_key is None else "prior-meshcore",
            }
            session.execute(
                text("""INSERT INTO node_projection
                    (id,name,protocol,network_id,source_id,watched,name_fold)
                    VALUES (:id,'Prior node',:protocol,:network,'prior-direct',true,
                    'prior node')"""),
                scope,
            )
            session.execute(
                text("""INSERT INTO node_identity_projection
                    (id,network_id,protocol,native_id,native_key,public_key,identity_state,
                     notes,metrics)
                    VALUES (:id,:network,:protocol,:native_id,:native_key,:public_key,:state,
                    CAST(:notes AS jsonb),CAST('[]' AS jsonb))"""),
                {
                    **scope,
                    "native_id": native_id,
                    "native_key": native_key,
                    "public_key": public_key,
                    "state": state,
                    "notes": json.dumps(notes),
                },
            )


def stored_m3d_rows(database: Database) -> list[tuple[object, ...]]:
    with database.session() as session:
        rows = session.execute(
            text("""SELECT id,revision,generation,settings FROM source_configuration
                UNION ALL SELECT 'runtime',1,sequence,
                jsonb_build_object('epoch',epoch,'paused',transmissions_paused)
                FROM runtime_state ORDER BY 1""")
        )
        return [tuple(row) for row in rows]


def assert_m4a_defaults(database: Database) -> None:
    """Check what every upgrade from revision 12 must establish."""
    assert database.schema_ready()
    (source,) = PostgresSourceRepository(database).direct_sources()
    assert (source.id, source.revision) == ("prior-direct", 3)
    settings = source.settings
    assert settings == DirectSettings(**M3D_SETTINGS)
    assert not settings.mqtt_command_radio and not settings.mqtt_proxy_enabled
    assert settings.mqtt_proxy_broker == "" and not settings.mqtt_proxy_allow_insecure
    control = PostgresCommandRepository(database).control()
    assert control.paused and control.revision == 0
    identities = PostgresIdentityRepository(database)
    kept = identities.key(KEPT)
    assert kept.conflict and kept.trust == "unverified_claim" and kept.revision == 0
    assert kept.public_key == base64.b64encode(CLAIMED_KEY).decode()
    # The other key was never stored, so nothing may invent a candidate.
    assert kept.conflicting_key is None
    verified = identities.key(VERIFIED)
    assert (verified.trust, verified.revision) == ("signature_verified", 0)
    assert verified.public_key == base64.b64encode(bytes.fromhex(VERIFIED_KEY)).decode()


def test_populated_accepted_m3d_schema_upgrades_downgrades_and_upgrades_again(
    database: Database,
) -> None:
    with empty_schema(database) as (candidate, schema):
        migrate(candidate, ACCEPTED_M3D)
        populate_accepted_m3d(candidate)
        accepted_tables = schema_tables(candidate, schema)
        accepted_rows = stored_m3d_rows(candidate)
        assert not {"identity_trust", "command_control"} & accepted_tables

        migrate(candidate)
        assert_m4a_defaults(candidate)
        assert stored_m3d_rows(candidate) == accepted_rows
        identities = PostgresIdentityRepository(candidate)
        assert identities.key(REVIEWED).conflict
        with candidate.session() as session:
            identity = session.get(NodeIdentityRow, REVIEWED, with_for_update=True)
            assert identity is not None
            # Hearing the retained key again does not settle an earlier conflict.
            at = datetime(2026, 12, 24, tzinfo=UTC)
            project_key_claim(session, identity, CLAIMED_KEY, KeyTrust.UNVERIFIED_CLAIM, at)
        repeated = identities.key(REVIEWED)
        assert repeated.conflict and repeated.revision == 1
        pinned = identities.pin_key(REVIEWED, CLAIMED_KEY, 1, "owner", str(uuid4()))
        assert not pinned.conflict and (pinned.trust, pinned.revision) == ("operator_pinned", 2)
        history = identities.history(REVIEWED, None, 10).entries
        assert {(row.action, row.trust, row.conflict) for row in history} == {
            ("legacy_baseline", "unverified_claim", True),
            ("observed_claim", "unverified_claim", True),
            ("operator_pinned", "operator_pinned", False),
        }
        with candidate.session() as session:
            identity = session.get(NodeIdentityRow, REVIEWED)
            assert identity is not None and identity.identity_state == "operator_pinned"
            assert identity.notes == []

        downgrade(candidate, ACCEPTED_M3D)
        assert not candidate.schema_ready()
        assert schema_tables(candidate, schema) == accepted_tables
        assert stored_m3d_rows(candidate) == accepted_rows
        with candidate.session() as session:
            rows = session.execute(
                text("SELECT id,identity_state,public_key FROM node_identity_projection")
            )
            assert {tuple(row) for row in rows} == {
                (KEPT, "conflicted", CLAIMED_KEY),
                (REVIEWED, "operator_pinned", CLAIMED_KEY),
                (VERIFIED, "public_key_verified", None),
            }

        migrate(candidate)
        assert_m4a_defaults(candidate)
        assert stored_m3d_rows(candidate) == accepted_rows
        # The downgrade dropped the review, so a leftover label alone must not restore trust.
        dropped = identities.key(REVIEWED)
        assert (dropped.trust, dropped.revision) == ("unverified_claim", 0)
        assert dropped.public_key == base64.b64encode(CLAIMED_KEY).decode()
        assert identities.history(REVIEWED, None, 10).entries == ()
        # An ordinary edit of a source without the new fields needs no command authority.
        renamed = replace(DirectSettings(**M3D_SETTINGS), name="Renamed radio")
        edited = PostgresSourceRepository(candidate).save_direct_source(
            renamed, "owner", "prior-direct", 3, str(uuid4())
        )
        assert edited.revision == 4


SHORT_AUDIT_TARGETS = "20261224_14"
LONGEST_TARGET = meshcore_node_id("n" * 46, VERIFIED_KEY)


def add_audit(database: Database, id: str, target: str) -> None:
    with database.session() as session:
        session.execute(
            text("""INSERT INTO auth_audit (id,occurred_at,actor_id,action,target_id,result)
                VALUES (:id,now(),'owner','identity.key.pin',:target,'saved')"""),
            {"id": id, "target": target},
        )


def audit_targets(database: Database) -> tuple[int, dict[str, str]]:
    """Read the column's length limit and every stored target."""
    with database.session() as session:
        limit = session.execute(
            text("""SELECT character_maximum_length FROM information_schema.columns
                WHERE table_schema=current_schema() AND table_name='auth_audit'
                AND column_name='target_id'""")
        ).scalar_one()
        rows = session.execute(text("SELECT id,target_id FROM auth_audit"))
        return limit, {row.id: row.target_id for row in rows}


def test_audit_targets_widen_to_the_longest_public_identifier(database: Database) -> None:
    assert len(LONGEST_TARGET) == 120
    with empty_schema(database) as (candidate, _schema):
        migrate(candidate, SHORT_AUDIT_TARGETS)
        stored = {"short": "owner", "full": "x" * 80}
        for id, target in stored.items():
            add_audit(candidate, id, target)
        with pytest.raises(DataError):
            add_audit(candidate, "longest", LONGEST_TARGET)
        assert audit_targets(candidate) == (80, stored)

        migrate(candidate)
        assert candidate.schema_ready()
        assert audit_targets(candidate) == (120, stored)
        add_audit(candidate, "longest", LONGEST_TARGET)
        with pytest.raises(DataError):
            add_audit(candidate, "too-long", LONGEST_TARGET + "0")
        assert audit_targets(candidate) == (120, {**stored, "longest": LONGEST_TARGET})


def test_audit_targets_that_fit_survive_a_downgrade_and_another_upgrade(
    database: Database,
) -> None:
    with empty_schema(database) as (candidate, _schema):
        migrate(candidate)
        stored = {"short": "owner", "full": "x" * 80}
        for id, target in stored.items():
            add_audit(candidate, id, target)
        downgrade(candidate, SHORT_AUDIT_TARGETS)
        assert candidate.schema_ready(SHORT_AUDIT_TARGETS)
        assert audit_targets(candidate) == (80, stored)
        migrate(candidate)
        assert candidate.schema_ready()
        assert audit_targets(candidate) == (120, stored)


@pytest.mark.parametrize("target", ["x" * 81, LONGEST_TARGET], ids=["one-over", "longest"])
@pytest.mark.parametrize("revision", [SHORT_AUDIT_TARGETS, ACCEPTED_M3D])
def test_a_long_audit_target_prevents_the_downgrade_without_any_change(
    database: Database, revision: str, target: str
) -> None:
    with empty_schema(database) as (candidate, schema):
        migrate(candidate)
        stored = {"short": "owner", "long": target}
        for id, value in stored.items():
            add_audit(candidate, id, value)
        tables = schema_tables(candidate, schema)
        with pytest.raises(RuntimeError, match="long audit targets"):
            downgrade(candidate, revision)
        assert candidate.schema_ready()
        assert schema_tables(candidate, schema) == tables
        assert audit_targets(candidate) == (120, stored)
