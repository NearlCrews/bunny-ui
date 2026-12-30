"""Stored fleet facts available to the observation service."""

from typing import Protocol

from bunnyui.domain.fleet import FleetFilters, FleetRadio
from bunnyui.domain.pages import Page, PageRequest


class FleetRepository(Protocol):
    def fleet(self, filters: FleetFilters, page: PageRequest) -> Page[FleetRadio]: ...

    def radio(self, id: str) -> FleetRadio: ...
