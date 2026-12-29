"""Exclusive ownership of one gateway port among saved direct sources."""

from dataclasses import replace

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.sources import SourceError, SourceMutation
from bunnyui.services.sources import SourceService
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.database import Database
from bunnyui.storage.models import CommittedWork
from bunnyui.storage.source_tables import RequestRow, SourceConfigurationRow
from bunnyui.storage.sources import PostgresSourceRepository
from sqlalchemy import func, select

from .test_runtime import SOURCE, seed

pytestmark = pytest.mark.integration
OTHER = "other-direct-source"


def stored_state(database: Database) -> tuple[list[int | None], dict[str, tuple[int, int, bool]]]:
    """Return everything that a refused save must leave unchanged."""
    with database.session() as session:
        counts = [
            session.scalar(select(func.count()).select_from(model))
            for model in (CommittedWork, RequestRow, AuditRow)
        ]
        rows = {
            row.id: (row.revision, row.generation, bool(row.settings["enabled"]))
            for row in session.scalars(select(SourceConfigurationRow))
        }
    return counts, rows


def test_one_gateway_port_serves_one_enabled_direct_source_whatever_its_identity(
    database: Database,
) -> None:
    repository = seed(database, 4403)
    service = SourceService(PostgresSourceRepository(database), None)

    def save(
        settings: DirectSettings, key: str, source_id: str, revision: int | None = None
    ) -> SourceMutation:
        return service.save_direct_source(settings, "fixture", key, source_id, revision)

    def refuse(
        settings: DirectSettings, key: str, source_id: str, revision: int | None = None
    ) -> None:
        before = stored_state(database)
        with pytest.raises(SourceError) as raised:
            save(settings, key, source_id, revision)
        assert (raised.value.code, raised.value.status) == ("radio_ownership_conflict", 409)
        assert stored_state(database) == before

    (seeded,) = service.direct_sources()
    owner = replace(seeded.settings, endpoint="Gateway.invalid")
    owned = save(owner, "owner-host", SOURCE, seeded.revision)
    assert repository.start_generation(SOURCE, owned.revision).generation == 1

    # Another expected identity does not make the same host and port another radio.
    contender = replace(
        owner,
        name="Other fictional radio",
        endpoint="GATEWAY.INVALID",
        expected_node_id="!22222222",
    )
    refuse(contender, "contender-create", OTHER)
    waiting = save(replace(contender, enabled=False), "contender-save", OTHER)
    refuse(contender, "contender-enable", OTHER, waiting.revision)

    # Another port is another radio, but one identity still has one owner on any transport.
    save(replace(contender, port=4404, expected_node_id="!33333333"), "next-port", "third")
    bluetooth = replace(owner, transport="ble", endpoint="02:00:00:00:00:01")
    refuse(bluetooth, "same-identity", "fourth")

    # The owner does not conflict with itself. Disabling it releases the port.
    renamed = save(replace(owner, name="Renamed gateway"), "rename", SOURCE, owned.revision)
    released = save(replace(owner, enabled=False), "release", SOURCE, renamed.revision)

    # A refusal is not remembered, so the same request now succeeds, and only once.
    enabled = save(contender, "contender-enable", OTHER, waiting.revision)
    assert enabled.revision == waiting.revision + 1
    assert save(contender, "contender-enable", OTHER, waiting.revision) == enabled
    assert repository.start_generation(OTHER, enabled.revision).generation == 1
    refuse(owner, "owner-return", SOURCE, released.revision)
