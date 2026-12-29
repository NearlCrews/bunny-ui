"""Authorized changes of the endpoints that Meshtastic apps connect to.

An enabled endpoint reads and sends messages for anyone who can reach its port, so enabling
one needs every permission that its apps then have.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from bunnyui.domain.auth import Principal, require_permissions
from bunnyui.domain.command_routing import require_range
from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import identifier
from bunnyui.domain.virtual_nodes import (
    VirtualNode,
    VirtualNodeSettings,
    current_status,
)
from bunnyui.ports.virtual_nodes import VirtualNodeRepository
from bunnyui.services.auth import actor_id

CHANGE_PERMISSIONS = ("admin", "radio:command")
ENABLE_PERMISSIONS = ("messages:read", "messages:send")


class VirtualNodeService:
    def __init__(
        self, repository: VirtualNodeRepository, clock: Callable[[], datetime] = utc_now
    ) -> None:
        self._repository, self._clock = repository, clock

    def _view(self, principal: Principal, node: VirtualNode) -> VirtualNode:
        """Show the present state. Only an administrator sees where apps connect, and from where."""
        now = self._clock()
        status = current_status(node, now)
        if "admin" not in principal.permissions:
            status = replace(
                status,
                addresses=(),
                sessions=tuple(replace(item, address=None) for item in status.sessions),
            )
        until = node.administration_until if node.administration(now) else None
        return replace(node, administration_until=until, status=status)

    def nodes(self, principal: Principal) -> tuple[VirtualNode, ...]:
        require_permissions(principal, "observe:read")
        return tuple(self._view(principal, node) for node in self._repository.nodes())

    def create(
        self, principal: Principal, settings: VirtualNodeSettings, request_key: str
    ) -> VirtualNode:
        self._authorize(principal, settings)
        return self._view(
            principal, self._repository.create(settings, actor_id(principal), request_key)
        )

    def save(
        self,
        principal: Principal,
        node_id: str,
        revision: int,
        settings: VirtualNodeSettings,
        request_key: str,
    ) -> VirtualNode:
        self._authorize(principal, settings)
        self._change(node_id, revision)
        return self._view(
            principal,
            self._repository.save(node_id, revision, settings, actor_id(principal), request_key),
        )

    def delete(self, principal: Principal, node_id: str, revision: int, request_key: str) -> None:
        require_permissions(principal, *CHANGE_PERMISSIONS)
        self._change(node_id, revision)
        self._repository.delete(node_id, revision, actor_id(principal), request_key)

    def set_administration(
        self, principal: Principal, node_id: str, revision: int, allowed: bool, request_key: str
    ) -> VirtualNode:
        require_permissions(principal, *CHANGE_PERMISSIONS)
        self._change(node_id, revision)
        return self._view(
            principal,
            self._repository.set_administration(
                node_id, revision, allowed, actor_id(principal), request_key
            ),
        )

    @staticmethod
    def _authorize(principal: Principal, settings: VirtualNodeSettings) -> None:
        require_permissions(principal, *CHANGE_PERMISSIONS)
        if settings.enabled:
            require_permissions(principal, *ENABLE_PERMISSIONS)

    @staticmethod
    def _change(node_id: str, revision: int) -> None:
        identifier(node_id)
        require_range(revision, 0, 2**31 - 1, "invalid_revision")
