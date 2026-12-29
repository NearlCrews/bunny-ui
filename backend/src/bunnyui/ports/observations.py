"""Public storage and connector submission ports."""

from typing import Protocol

from bunnyui.domain.observations import EventBatch, FixtureBatch, Snapshot, WorkReceipt
from bunnyui.domain.workspace import Workspace, WorkspaceQuery


class ObservationRepository(Protocol):
    def read_workspace(self, query: WorkspaceQuery) -> Workspace: ...

    def read_snapshot(self) -> Snapshot: ...

    def append_watch(self, node_id: str, watched: bool, idempotency_key: str) -> WorkReceipt: ...

    def read_events(self, cursor: str, scopes: frozenset[str], limit: int = 500) -> EventBatch: ...


class ObservationWorkPort(Protocol):
    def submit_fixture(self, batch: FixtureBatch, idempotency_key: str) -> WorkReceipt: ...
