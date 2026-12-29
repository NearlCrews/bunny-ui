"""Fetch missing weather for the chosen sites, beside the sources and never in their way."""

from threading import Event, Thread

from bunnyui.domain.weather import WeatherError
from bunnyui.ports.weather import WeatherFeed, WeatherProvider
from bunnyui.runtime.background import repeat

POLL_SECONDS = 30.0
# A new site needs about ten answers. This keeps the requests far below the provider's limits.
PAUSE_SECONDS = 2.0


class WeatherKeeper:
    def __init__(self, feed: WeatherFeed, provider: WeatherProvider) -> None:
        self._feed, self._provider = feed, provider
        self._thread: Thread | None = None

    def start(self, stop: Event) -> None:
        def step() -> bool:
            # One request at a time, with a pause after it.
            return self.fetch_once(stop) and not stop.wait(PAUSE_SECONDS)

        self._thread = Thread(
            target=repeat,
            args=(stop, step, POLL_SECONDS, "weather_keeper_failed"),
            name="bunny-ui-weather",
            daemon=True,
        )
        self._thread.start()

    def join(self, timeout: float = 2.0) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def fetch_once(self, stop: Event) -> bool:
        """Make the next request, and store its result at once."""
        claim = None if stop.is_set() else self._feed.claim()
        # Weather can be off by now, or the site can be gone.
        if claim is None or not self._feed.permit(claim):
            return False
        try:
            batch = self._provider.fetch(claim.place, claim.fetch)
        except WeatherError as error:
            self._feed.fail(claim, error)
        else:
            self._feed.record(claim.site_id, [batch])
        return True
