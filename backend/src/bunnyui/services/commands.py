"""Authorized manual diagnostics use the same durable queue as future callers."""

from dataclasses import replace
from datetime import timedelta
from uuid import uuid7

from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.command_routing import (
    DIAGNOSTICS,
    CommandError,
    CommandRequest,
    Operation,
    require_range,
)
from bunnyui.domain.command_views import CommandControl, CommandPage, NodeCommandCapabilities
from bunnyui.domain.commands import Command
from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import identifier, mesh_node_id, node_number
from bunnyui.ports.commands import CommandRepository, CommandRoutes
from bunnyui.services.auth import actor_id


def _require(principal: Principal, permission: str) -> None:
    if permission not in principal.permissions:
        raise AuthError("permission_denied", 403)


class CommandService:
    def __init__(self, repository: CommandRepository, routes: CommandRoutes) -> None:
        self._repository, self._routes = repository, routes

    def control(self, principal: Principal) -> CommandControl:
        _require(principal, "observe:read")
        return self._repository.control()

    def set_paused(
        self, principal: Principal, paused: bool, revision: int, request_key: str, epoch: str
    ) -> CommandControl:
        _require(principal, "radio:command")
        _require(principal, "admin")
        if type(paused) is not bool:
            raise CommandError("invalid_request")
        require_range(revision, 0, 2**63 - 1, "invalid_revision")
        return self._repository.set_paused(
            paused, revision, actor_id(principal), request_key, epoch
        )

    def capabilities(self, principal: Principal, node_id: str) -> NodeCommandCapabilities:
        _require(principal, "observe:read")
        identifier(node_id)
        result = self._routes.capabilities(node_id)
        if "radio:command" in principal.permissions:
            return result
        # The names of channels are only for those who can choose one.
        return replace(
            result, sources=tuple(replace(item, channel_names={}) for item in result.sources)
        )

    def submit(
        self,
        principal: Principal,
        *,
        node_id: str,
        source_id: str,
        operation: Operation,
        epoch: str,
        request_key: str,
        channel_index: int = 0,
        hop_limit: int | None = None,
        response_timeout_seconds: int = 60,
        ttl_seconds: int = 3600,
    ) -> Command:
        _require(principal, "radio:command")
        if operation not in DIAGNOSTICS:
            raise CommandError("unsupported_operation")
        identifier(node_id)
        identifier(source_id)
        require_range(ttl_seconds, 30, 86400, "invalid_command_expiry")
        require_range(channel_index, 0, 7, "invalid_channel_index")
        require_range(response_timeout_seconds, 5, 600, "invalid_response_timeout")
        if hop_limit is not None:
            require_range(hop_limit, 0, 7, "invalid_hop_limit")
        prior = self._repository.by_request(actor_id(principal), request_key)
        if prior is not None:
            original = prior.request
            if original.operation not in DIAGNOSTICS or original.target.broadcast:
                raise CommandError("idempotency_conflict", 409)
            original_node = mesh_node_id(
                original.target.network_id, node_number(original.target.native_id)
            )
            if (
                original_node,
                original.radio.source_id,
                original.operation,
                original.channel_index,
                original.hop_limit,
                original.response_timeout_seconds,
                (original.expires_at - original.created_at).total_seconds(),
            ) != (
                node_id,
                source_id,
                operation,
                channel_index,
                hop_limit,
                response_timeout_seconds,
                ttl_seconds,
            ):
                raise CommandError("idempotency_conflict", 409)
            return prior
        route = self._routes.prepare(node_id, source_id, channel_index)
        if route.epoch != epoch:
            raise CommandError("command_restore_epoch", 409)
        now = utc_now()
        request = CommandRequest(
            id=str(uuid7()),
            operation=operation,
            radio=route.radio,
            target=route.target,
            created_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
            response_timeout_seconds=response_timeout_seconds,
            channel_index=channel_index,
            hop_limit=hop_limit,
        )
        return self._repository.submit(request, actor_id(principal), request_key, epoch)

    def get(self, principal: Principal, command_id: str) -> Command:
        _require(principal, "observe:read")
        return self._repository.get(command_id)

    def page(
        self,
        principal: Principal,
        source_id: str | None = None,
        after: str | None = None,
        limit: int = 50,
        node_id: str | None = None,
    ) -> CommandPage:
        _require(principal, "observe:read")
        return self._repository.page(source_id, after, limit, node_id)

    def cancel(self, principal: Principal, command_id: str, request_key: str) -> Command:
        own_message = "radio:command" not in principal.permissions
        if own_message:
            _require(principal, "messages:send")
            _require(principal, "messages:read")
        return self._repository.cancel(
            command_id, actor_id(principal), request_key, own_message=own_message
        )
