"""Actual PostgreSQL secret retries without plaintext request fingerprints."""

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from bunnyui.domain.sources import MqttSettings, SourceError
from bunnyui.security.secret_fingerprints import HmacSecretFingerprinter
from bunnyui.security.secrets import HpkeSecretSealer, generate_key_pair
from bunnyui.services.sources import SourceService
from bunnyui.storage.database import Database
from bunnyui.storage.models import CommittedWork
from bunnyui.storage.source_tables import RequestRow, SourceConfigurationRow
from bunnyui.storage.sources import PostgresSourceRepository
from sqlalchemy import func, select

pytestmark = pytest.mark.integration
KEY = bytes(range(32))


def service(database: Database, public: bytes, key: bytes | None = KEY) -> SourceService:
    return SourceService(
        PostgresSourceRepository(database),
        HpkeSecretSealer("fictional-master", public),
        HmacSecretFingerprinter(key) if key is not None else None,
    )


def settings(source: SourceService) -> MqttSettings:
    network = source.create_network("Fictional retry network", "fixture-owner", str(uuid4()))
    return MqttSettings("Fictional source", network.id, "broker.invalid", ("fictional/2/e/#",))


def test_concurrent_exact_secret_retry_survives_randomized_sealing(database: Database) -> None:
    public, _ = generate_key_pair()
    source = service(database, public)
    config = settings(source)
    key = str(uuid4())
    credentials = ("fictional-account", "fictional-password-canary")

    def save(_index: int):
        return source.save_source(config, credentials, "fixture-owner", key)

    with ThreadPoolExecutor(max_workers=4) as workers:
        receipts = list(workers.map(save, range(4)))
    assert all(receipt == receipts[0] for receipt in receipts)
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(SourceConfigurationRow)) == 1
        changed = CommittedWork.kind == "mqtt.source.changed"
        assert session.scalar(select(func.count()).select_from(CommittedWork).where(changed)) == 1
        row = session.get(RequestRow, key)
        assert row is not None and len(row.fingerprint) == 64
        persisted = json.dumps({"fingerprint": row.fingerprint, "result": row.result})
        assert all(value not in persisted for value in credentials)
        assert KEY.hex() not in persisted


def test_key_rotation_conflicts_old_retry_without_overwriting_ciphertext(
    database: Database,
) -> None:
    public, _ = generate_key_pair()
    source = service(database, public)
    config = settings(source)
    key = str(uuid4())
    credentials = ("fictional-account", "fictional-password-canary")
    first = source.save_source(config, credentials, "fixture-owner", key)
    with database.session() as session:
        stored = session.get(SourceConfigurationRow, first.id)
        assert stored is not None
        original = stored.secret_ciphertext
    rotated = service(database, public, b"z" * 32)
    with pytest.raises(SourceError, match=r"^idempotency_conflict$"):
        rotated.save_source(config, credentials, "fixture-owner", key)
    with database.session() as session:
        stored = session.get(SourceConfigurationRow, first.id)
        assert stored is not None and stored.secret_ciphertext == original and stored.revision == 1
    second = rotated.save_source(
        config, credentials, "fixture-owner", str(uuid4()), first.id, first.revision
    )
    assert second.revision == 2


def test_channel_retry_compares_normalized_key_and_rejects_changed_key(database: Database) -> None:
    public, _ = generate_key_pair()
    source = service(database, public)
    config = settings(source)
    key = str(uuid4())
    short = b"fictional"
    first = source.save_channel(
        config.network_id, "Synthetic", base64.b64encode(short).decode(), "aes_ctr", "owner", key
    )
    retry = source.save_channel(
        config.network_id,
        "Synthetic",
        base64.b64encode(short.ljust(16, b"\0")).decode(),
        "aes_ctr",
        "owner",
        key,
    )
    assert retry == first
    with pytest.raises(SourceError, match=r"^idempotency_conflict$"):
        source.save_channel(
            config.network_id,
            "Synthetic",
            base64.b64encode(b"alternate").decode(),
            "aes_ctr",
            "owner",
            key,
        )


def test_missing_fingerprint_capability_blocks_only_secret_writes(database: Database) -> None:
    public, _ = generate_key_pair()
    source = service(database, public, None)
    config = settings(source)
    assert source.save_source(config, None, "fixture-owner", str(uuid4())).revision == 1
    with pytest.raises(SourceError, match=r"^secret_fingerprint_unavailable$") as failed:
        source.save_source(config, ("fictional-user", "fictional-password"), "owner", str(uuid4()))
    assert failed.value.status == 503
    with pytest.raises(SourceError, match=r"^secret_fingerprint_unavailable$"):
        source.save_channel(
            config.network_id,
            "Synthetic",
            base64.b64encode(bytes(range(16))).decode(),
            "aes_ctr",
            "owner",
            str(uuid4()),
        )
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(RequestRow)) == 2
        stored = session.scalar(select(SourceConfigurationRow))
        assert stored is not None and stored.secret_ciphertext is None
