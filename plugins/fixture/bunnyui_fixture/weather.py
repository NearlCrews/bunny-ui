"""Authored weather for the replay. It needs no network, and it describes no real place."""

from collections.abc import Callable
from datetime import datetime
from math import cos, pi

from bunnyui.domain.analysis import Metric
from bunnyui.domain.weather import HOUR, Batch, Fetch, Place, Product, cell_name
from bunnyui.domain.weather_towns import Town

# Every lookup finds these, and "Nowhere" finds nothing.
TOWNS = (
    Town("Fixture Harbor", "Fictional Coast", "Replay", Place(45.1, 11.1)),
    Town("Fixture Harbor", "Fictional Hills", "Replay", Place(45.6, 11.8)),
    Town("Fixture Vale", None, "Replay", Place(44.7, 10.4)),
)


class AuthoredWeather:
    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock

    def fetch(self, place: Place, wanted: Fetch) -> Batch:
        forecast = wanted.product is Product.FORECAST
        hours = [
            wanted.since + index * HOUR for index in range((wanted.until - wanted.since) // HOUR)
        ]
        # The reanalysis is a little colder, so the two products can be told apart.
        values = [_values(hour, 0.0 if forecast else -0.4) for hour in hours]
        return Batch(
            wanted.product,
            "Authored replay",
            "Fictional forecast" if forecast else "Fictional reanalysis",
            cell_name(place.latitude, place.longitude),
            wanted.since if forecast else None,
            self._clock(),
            wanted.since,
            {
                metric: tuple(value[metric] for value in values)
                for metric in values[0]
                if forecast or metric is not Metric.WIND_GUST
            },
        )


class AuthoredTowns:
    def find(self, words: str) -> tuple[Town, ...]:
        return () if words.casefold().startswith("nowhere") else TOWNS


def _values(at: datetime, shift: float) -> dict[Metric, float]:
    day = cos((at.hour - 14) / 24 * 2 * pi)
    # A front passes every fourth day in the afternoon.
    front = at.toordinal() % 4 == 0 and 12 <= at.hour < 20
    return {
        Metric.TEMPERATURE: round(4 + 5 * day + shift - (3 if front else 0), 1),
        Metric.HUMIDITY: 95.0 if front else round(70 - 15 * day),
        Metric.PRESSURE: 992.0 if front else 1009.0,
        Metric.WIND_SPEED: 11.0 if front else 3.0,
        Metric.WIND_GUST: 19.0 if front else 5.0,
        Metric.PRECIPITATION: 1.6 if front else 0.0,
        Metric.SOLAR_RADIATION: round(max(0.0, day) * (90 if front else 320)),
    }
