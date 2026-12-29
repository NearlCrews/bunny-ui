"""An administrator's weather sites, and whether BunnyUI asks for their weather at all."""

from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from threading import Lock

from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.auth import Permission, Principal, require_permissions
from bunnyui.domain.command_routing import require_range
from bunnyui.domain.observations import utc_now
from bunnyui.domain.weather import (
    DAY,
    RATE_LIMITED,
    SHORTEST_WAIT,
    Place,
    WeatherError,
    WeatherState,
    retry_at,
    site_name,
)
from bunnyui.domain.weather_towns import TownMatches, town_words
from bunnyui.ports.weather import TownFinder, WeatherRepository
from bunnyui.services.auth import actor_id

READ = (Permission.ANALYSIS.value, Permission.OBSERVE.value)


def require_weather_read(principal: Principal) -> None:
    if Permission.ADMIN.value not in principal.permissions:
        require_permissions(principal, *READ)


# The most lookups of a town in each period, for one app process.
LOOKUP_LIMITS = ((timedelta(minutes=1), 10), (DAY, 200))
_LOOKUP_ERRORS = {
    "weather_unreachable": ("town_lookup_unreachable", 503),
    RATE_LIMITED: ("town_lookup_rate_limited", 429),
}


class LookupBudget:
    """Keep the times of the last lookups in memory, and never their words."""

    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock, self._lock = clock, Lock()
        self._taken: deque[datetime] = deque(maxlen=max(most for _, most in LOOKUP_LIMITS))
        self._quiet_until: datetime | None = None

    def take(self) -> None:
        with self._lock:
            now = self._clock()
            if self._quiet_until is not None and now < self._quiet_until:
                raise AnalysisError("town_lookup_rate_limited", 429)
            for period, most in LOOKUP_LIMITS:
                if len(self._taken) >= most and self._taken[-most] > now - period:
                    raise AnalysisError("town_lookup_limit", 429)
            self._taken.append(now)

    def pause(self, wait: timedelta | None) -> None:
        """Wait as long as the provider asks, or for a minute."""
        with self._lock:
            self._quiet_until = retry_at(self._clock(), wait or SHORTEST_WAIT)


class WeatherService:
    def __init__(
        self,
        repository: WeatherRepository,
        towns: TownFinder | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._repository, self._towns = repository, towns
        self._budget = LookupBudget(clock)

    def state(self, principal: Principal) -> WeatherState:
        require_weather_read(principal)
        return self._repository.state()

    def save(
        self, principal: Principal, revision: int, enabled: bool, request_key: str
    ) -> WeatherState:
        require_permissions(principal, "admin")
        self._repository.save(_revision(revision), enabled, actor_id(principal), request_key)
        return self._repository.state()

    def find_towns(self, principal: Principal, words: str) -> TownMatches:
        """Ask the provider once, because a person asked. Nothing of it is stored or logged."""
        require_permissions(principal, "admin")
        checked = town_words(words)
        if self._towns is None:
            raise AnalysisError("analysis_unavailable", 503)
        self._budget.take()
        try:
            return TownMatches(self._towns.find(checked))
        except WeatherError as error:
            if error.code == RATE_LIMITED:
                self._budget.pause(error.retry_after)
            raise AnalysisError(
                *_LOOKUP_ERRORS.get(error.code, ("town_lookup_failed", 503))
            ) from None

    def add_site(
        self, principal: Principal, name: str, latitude: float, longitude: float, request_key: str
    ) -> WeatherState:
        """Keep only the rounded place. The exact one ends with this call."""
        require_permissions(principal, "admin")
        place = Place(latitude, longitude)
        self._repository.add_site(site_name(name), place, actor_id(principal), request_key)
        return self._repository.state()

    def rename_site(
        self, principal: Principal, site_id: str, name: str, revision: int, request_key: str
    ) -> WeatherState:
        require_permissions(principal, "admin")
        self._repository.rename_site(
            site_id, site_name(name), _revision(revision), actor_id(principal), request_key
        )
        return self._repository.state()

    def delete_site(self, principal: Principal, site_id: str, request_key: str) -> WeatherState:
        require_permissions(principal, "admin")
        self._repository.delete_site(site_id, actor_id(principal), request_key)
        return self._repository.state()


def _revision(value: int) -> int:
    require_range(value, 0, 2**31 - 1, "invalid_revision")
    return value
