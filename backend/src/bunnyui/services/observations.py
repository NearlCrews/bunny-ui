"""Observation use cases depend only on public domain and repository contracts."""

from bunnyui.domain.observations import EventBatch, Snapshot, WorkReceipt
from bunnyui.domain.workspace import Workspace, WorkspaceQuery
from bunnyui.ports.observations import ObservationRepository


class ObservationService:
    def __init__(self, repository: ObservationRepository) -> None:
        self._repository = repository

    def workspace(self, query: WorkspaceQuery) -> Workspace:
        return self._repository.read_workspace(query)

    def snapshot(self) -> Snapshot:
        return self._repository.read_snapshot()

    def enqueue_watch(self, node_id: str, watched: bool, idempotency_key: str) -> WorkReceipt:
        if not node_id or len(node_id) > 120:
            raise ValueError("invalid watched-node mutation")
        if not 1 <= len(idempotency_key) <= 200:
            raise ValueError("invalid idempotency key")
        return self._repository.append_watch(node_id, watched, idempotency_key)

    def events_after(self, cursor: str, scopes: frozenset[str], limit: int = 500) -> EventBatch:
        if not 1 <= limit <= 500:
            raise ValueError("event limit must be between 1 and 500")
        return self._repository.read_events(cursor, scopes, limit)
