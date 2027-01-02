"""Authorized changes of the names that lead to virtual nodes, and of the key that adds them."""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from bunnyui.domain.auth import Principal, require_permissions
from bunnyui.domain.command_routing import require_range
from bunnyui.domain.observations import utc_now
from bunnyui.domain.publications import (
    AccessKey,
    Publication,
    PublicationError,
    PublicationStatus,
    access_key,
    publication_label,
    publication_state,
)
from bunnyui.domain.secrets import SecretBinding
from bunnyui.domain.sources import identifier
from bunnyui.ports.publications import PublicationRepository
from bunnyui.ports.secrets import SecretFingerprinter, SecretSealer
from bunnyui.services.auth import actor_id
from bunnyui.services.virtual_nodes import CHANGE_PERMISSIONS, ENABLE_PERMISSIONS

ACCESS_KEY_BINDING = SecretBinding("api_access_token", "integration", "tailscale")


class PublicationService:
    def __init__(
        self,
        repository: PublicationRepository,
        sealer: SecretSealer | None = None,
        fingerprinter: SecretFingerprinter | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._repository, self._sealer, self._clock = repository, sealer, clock
        self._fingerprinter = fingerprinter

    def _view(self, principal: Principal, item: Publication) -> Publication:
        """Show the present state. A reader who is no administrator sees no name or device."""
        now = self._clock()
        state = publication_state(item, now)
        if state in {"off", "starting", "unknown"}:
            # An old report must not look like the present.
            item = replace(
                item,
                status=PublicationStatus(
                    full_name=item.status.full_name, observed_at=item.status.observed_at
                ),
            )
        if "admin" not in principal.permissions:
            item = replace(
                item,
                label="",
                device_id=None,
                web_account=None,
                status=replace(item.status, full_name=None),
            )
        return replace(item, state=state)

    def publications(self, principal: Principal) -> tuple[Publication, ...]:
        require_permissions(principal, "observe:read")
        return tuple(self._view(principal, item) for item in self._repository.publications())

    def create(
        self,
        principal: Principal,
        virtual_node_id: str,
        label: str | None,
        replaces_id: str | None,
        request_key: str,
        web_account: str | None = None,
    ) -> Publication:
        """Add a name, or use the one of the web page for the account that a person confirmed."""
        require_permissions(principal, *CHANGE_PERMISSIONS, *ENABLE_PERMISSIONS)
        identifier(virtual_node_id)
        if replaces_id is not None:
            identifier(replaces_id)
        if (label is None) == (web_account is None):
            raise PublicationError("invalid_publication_label")
        return self._view(
            principal,
            self._repository.create(
                virtual_node_id,
                publication_label(label) if label is not None else None,
                replaces_id,
                actor_id(principal),
                request_key,
                web_account,
            ),
        )

    def save(
        self,
        principal: Principal,
        publication_id: str,
        revision: int,
        wanted: bool,
        accept_binding: bool,
        request_key: str,
    ) -> Publication:
        require_permissions(principal, *CHANGE_PERMISSIONS)
        if wanted:
            require_permissions(principal, *ENABLE_PERMISSIONS)
        self._target(publication_id, revision)
        return self._view(
            principal,
            self._repository.save(
                publication_id, revision, wanted, accept_binding, actor_id(principal), request_key
            ),
        )

    def retire(
        self,
        principal: Principal,
        publication_id: str,
        revision: int,
        accept_unproven: bool,
        request_key: str,
    ) -> None:
        require_permissions(principal, *CHANGE_PERMISSIONS)
        self._target(publication_id, revision)
        self._repository.retire(
            publication_id, revision, accept_unproven, actor_id(principal), request_key
        )

    def access_key(self, principal: Principal) -> AccessKey:
        require_permissions(principal, "admin")
        return self._repository.access_key()

    def store_access_key(
        self, principal: Principal, value: str, revision: int, request_key: str
    ) -> AccessKey:
        require_permissions(principal, "admin")
        require_range(revision, 0, 2**31 - 1, "invalid_revision")
        raw = access_key(value).encode("ascii")
        if self._sealer is None or self._fingerprinter is None:
            raise PublicationError("secret_storage_unavailable", 503)
        return self._repository.store_access_key(
            self._sealer.seal(raw, ACCESS_KEY_BINDING),
            self._fingerprinter.fingerprint(raw, ACCESS_KEY_BINDING),
            revision,
            actor_id(principal),
            request_key,
        )

    def delete_access_key(self, principal: Principal, revision: int, request_key: str) -> AccessKey:
        require_permissions(principal, "admin")
        require_range(revision, 0, 2**31 - 1, "invalid_revision")
        return self._repository.store_access_key(
            None, "deleted", revision, actor_id(principal), request_key
        )

    @staticmethod
    def _target(publication_id: str, revision: int) -> None:
        identifier(publication_id)
        require_range(revision, 0, 2**31 - 1, "invalid_revision")
