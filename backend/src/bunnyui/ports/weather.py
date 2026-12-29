"""What weather needs from storage, and from one provider."""

from collections.abc import Collection
from typing import Protocol

from bunnyui.domain.weather import Batch, Claim, Fetch, Place, WeatherError, WeatherState
from bunnyui.domain.weather_towns import Town


class WeatherProvider(Protocol):
    """One weather host. It receives a rounded place and a time, and nothing else."""

    def fetch(self, place: Place, wanted: Fetch) -> Batch: ...


class TownFinder(Protocol):
    """One host that finds towns. It receives the words of a person, and nothing else."""

    def find(self, words: str) -> tuple[Town, ...]: ...


class WeatherFeed(Protocol):
    """The part of the storage that the process with the network access uses."""

    def claim(self) -> Claim | None:
        """Take the next request, if weather is on and nothing forbids it at this moment."""
        ...

    def permit(self, claim: Claim) -> bool:
        """Say directly before the request whether its place may still leave."""
        ...

    def record(self, site_id: str, batches: Collection[Batch]) -> None: ...

    def fail(self, claim: Claim, error: WeatherError) -> None: ...


class WeatherRepository(Protocol):
    def state(self) -> WeatherState: ...

    def save(self, revision: int, enabled: bool, actor: str, request_key: str) -> None: ...

    def add_site(self, name: str, place: Place, actor: str, request_key: str) -> str: ...

    def rename_site(
        self, site_id: str, name: str, revision: int, actor: str, request_key: str
    ) -> None: ...

    def delete_site(self, site_id: str, actor: str, request_key: str) -> None: ...
