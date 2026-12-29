"""Supply the history API with an empty live database, or with the authored replay."""

from collections.abc import Iterator

import pytest
from bunnyui.storage.database import Database

from backend.tests.history_api.support import Harness, install_fixture, open_harness


@pytest.fixture
def harness(database: Database) -> Iterator[Harness]:
    with open_harness(database) as opened:
        yield opened


@pytest.fixture
def replay(harness: Harness) -> Harness:
    install_fixture(harness.database)
    return harness
