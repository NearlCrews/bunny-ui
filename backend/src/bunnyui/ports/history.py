"""Storage controls and versioned history summaries are replaceable repository operations."""

from typing import Protocol

from bunnyui.domain.history import SummaryPage
from bunnyui.domain.pages import PageRequest
from bunnyui.domain.retention import StorageConfiguration, StoragePolicy, StorageStatus
from bunnyui.domain.rollups import RollupSelection


class HistoryRepository(Protocol):
    def storage_status(self) -> StorageStatus: ...

    def storage_policy(self) -> StorageConfiguration: ...

    def save_storage_policy(
        self, policy: StoragePolicy, revision: int, actor: str, request_key: str
    ) -> StorageConfiguration: ...

    def summaries(self, selection: RollupSelection, page: PageRequest) -> SummaryPage: ...

    def record_export(self, actor: str, kind: str, result: str) -> None: ...
