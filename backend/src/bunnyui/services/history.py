"""Authorized storage controls and summary queries over the public history port."""

from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.history import SummaryPage
from bunnyui.domain.pages import PageRequest
from bunnyui.domain.retention import StorageConfiguration, StoragePolicy, StorageStatus
from bunnyui.domain.rollups import RollupSelection
from bunnyui.ports.history import HistoryRepository
from bunnyui.services.auth import actor_id


class HistoryService:
    def __init__(self, repository: HistoryRepository) -> None:
        self._repository = repository

    @staticmethod
    def _require(principal: Principal, permission: str) -> None:
        if permission not in principal.permissions:
            raise AuthError("permission_denied", 403)

    def status(self, principal: Principal) -> StorageStatus:
        self._require(principal, "observe:read")
        return self._repository.storage_status()

    def policy(self, principal: Principal) -> StorageConfiguration:
        self._require(principal, "admin")
        return self._repository.storage_policy()

    def save_policy(
        self, principal: Principal, policy: StoragePolicy, revision: int, request_key: str
    ) -> StorageConfiguration:
        self._require(principal, "admin")
        if type(revision) is not int or revision < 1:
            raise AuthError("invalid_revision", 422)
        return self._repository.save_storage_policy(
            policy, revision, actor_id(principal), request_key
        )

    def summaries(
        self, principal: Principal, selection: RollupSelection, page: PageRequest
    ) -> SummaryPage:
        self._require(principal, "observe:read")
        return self._repository.summaries(selection, page)

    def record_export(self, principal: Principal, kind: str, result: str) -> None:
        self._require(principal, "admin")
        self._require(principal, "observe:read")
        self._repository.record_export(actor_id(principal), kind, result)
