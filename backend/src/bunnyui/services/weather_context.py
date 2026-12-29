"""Assemble the weather of a request: its sites, the hours at each one, and what is missing."""

from collections.abc import Collection, Iterable, Sequence
from datetime import datetime

from bunnyui.domain.analysis import Fact, Limitation, Series, Subject
from bunnyui.domain.weather import (
    WEATHER_METRICS,
    Product,
    Stay,
    WeatherSite,
    attributions,
    missing_weather,
    outlook,
    spells,
    stays,
    weather_facts,
    weather_series,
)
from bunnyui.domain.workspace import TimeRange
from bunnyui.ports.analytics import AnalyticsReader

# A node shows its first places in the window.
STAY_LIMIT = 12
_PRODUCTS = (Product.REANALYSIS, Product.FORECAST)


class WeatherContext:
    """The weather of the places that describe a request, as it was known at one moment."""

    def __init__(
        self, reader: AnalyticsReader, window: TimeRange, cutoff: datetime, *, present: bool
    ) -> None:
        self._reader, self._window, self._cutoff = reader, window, cutoff
        # The next hours, when the window reaches the present.
        self._ahead = outlook(cutoff) if present else None
        self._stays: list[Stay] = []
        self._next: list[Stay] = []
        self.facts: list[Fact] = []
        self.series: list[Series] = []
        self.limitations = [Limitation.WEATHER_MODELED, Limitation.WEATHER_NOT_CAUSE]
        self.attributions: tuple[str, ...] = ()
        self.truncated = False

    def stay_at(self, sites: Iterable[WeatherSite]) -> None:
        subjects = [Subject(site_id=site.id) for site in sites]
        self._stays = [Stay(subject, self._window) for subject in subjects]
        if self._ahead is not None:
            self._next = [Stay(subject, self._ahead) for subject in subjects]

    def follow(self, nodes: Collection[str], sites: Sequence[WeatherSite]) -> None:
        """Use the place that each node had at the time. The next hours follow its last one."""
        window, ahead = self._window, self._ahead
        until = window.until if ahead is None else max(window.until, self._cutoff)
        places = self._reader.node_places(nodes, TimeRange(window.since, until))
        for node in nodes:
            found, limits = stays(node, spells(places[node], window), sites)
            self._stays.extend(found)
            self.limitations.extend(limits)
            if ahead is not None:
                found, limits = stays(node, [(ahead, places[node][-1].spot)], sites)
                self._next.extend(found)
                self.limitations.extend(limits)

    def calculate(self, *, detailed: bool) -> None:
        if not self._stays:
            self.limitations.append(Limitation.WEATHER_MISSING)
        self.truncated = len(self._stays) > STAY_LIMIT
        shown, following = self._stays[:STAY_LIMIT], self._next[:STAY_LIMIT]
        window, ahead = self._window, self._ahead
        batches = self._reader.weather(
            {_site_of(stay) for stay in (*shown, *following)},
            TimeRange(window.since, ahead.until if ahead is not None else window.until),
            self._cutoff,
        )
        for stay in shown:
            known = batches[_site_of(stay)]
            for product in _PRODUCTS:
                self.facts.extend(weather_facts(known, stay, product, self._cutoff))
            self.limitations.extend(missing_weather(known, stay, self._cutoff))
        for stay in following:
            known = batches[_site_of(stay)]
            self.facts.extend(weather_facts(known, stay, Product.FORECAST, self._cutoff))
        origins = {item.weather for item in self.facts if item.weather is not None}
        self.attributions = attributions(origins)
        if detailed:
            self.series = [
                found
                for metric in WEATHER_METRICS
                for stay in shown
                for product in _PRODUCTS
                for found in weather_series(
                    batches[_site_of(stay)], stay, product, metric, window, self._cutoff
                )
            ]


def _site_of(stay: Stay) -> str:
    assert stay.subject.site_id is not None
    return stay.subject.site_id
