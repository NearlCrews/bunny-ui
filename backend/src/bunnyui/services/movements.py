"""Authorized reads of the notable packets that the map can show."""

from datetime import datetime

from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.movements import MovementPage
from bunnyui.ports.movements import MovementRepository


class MovementService:
    def __init__(self, repository: MovementRepository) -> None:
        self._repository = repository

    def movements(self, principal: Principal, after: datetime | None) -> MovementPage:
        if "observe:read" not in principal.permissions:
            raise AuthError("permission_denied", 403)
        return self._repository.movements(after)
