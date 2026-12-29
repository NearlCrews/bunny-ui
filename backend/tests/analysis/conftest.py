"""Supply the analysis API with an empty live database, or with the authored replay."""

from collections.abc import Iterator

import pytest
from bunnyui.domain.workspace import TimeRange
from bunnyui.storage.database import Database

from backend.tests.analysis.desk import Desk, open_desk
from backend.tests.analysis.test_mesh_facts import at, collected, install, links
from backend.tests.history_api.support import Harness, install_fixture, open_harness
from backend.tests.retention.support import SOURCE, packet, reception


@pytest.fixture
def harness(database: Database) -> Iterator[Harness]:
    with open_harness(database) as opened:
        yield opened


@pytest.fixture
def replay(harness: Harness) -> Harness:
    install_fixture(harness.database)
    return harness


@pytest.fixture
def desk(database: Database) -> Iterator[Desk]:
    """One day of a small mesh, and a provider that is ready to answer."""
    with open_desk(database) as opened:
        install(
            database,
            packet("one"),
            reception("one-a", "one", at(1)),
            *links(6, 1, 4.0),
            collected(SOURCE, 0, 24, "connected"),
        )
        opened.window = TimeRange(at(0), at(24))
        opened.configure()
        yield opened
