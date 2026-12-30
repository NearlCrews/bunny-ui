"""Read an inventory without acquiring a connector or dispatching radio commands."""

from bunnyui.domain.auth import Principal, require_permissions
from bunnyui.domain.fleet import FleetFilters, FleetRadio
from bunnyui.domain.pages import Page, PageRequest
from bunnyui.ports.fleet import FleetRepository


class FleetService:
    def __init__(self, repository: FleetRepository) -> None:
        self._repository = repository

    def fleet(
        self, principal: Principal, filters: FleetFilters, page: PageRequest
    ) -> Page[FleetRadio]:
        require_permissions(principal, "observe:read")
        return self._repository.fleet(filters, page)

    def radio(self, principal: Principal, id: str) -> FleetRadio:
        require_permissions(principal, "observe:read")
        return self._repository.radio(id)
