"""A town that a person looks up, to add it as a place for the weather. Nothing here is stored."""

from dataclasses import dataclass

from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.weather import Place

# The provider finds nothing for a single character.
MIN_TOWN_WORDS, MAX_TOWN_WORDS = 2, 80
MAX_TOWNS = 5
MAX_TOWN_LABEL = 100


@dataclass(frozen=True)
class Town:
    """One answer of the lookup. The rounded place is the only one that leaves the service."""

    name: str
    # Unset when the provider names none.
    region: str | None
    country: str | None
    place: Place


@dataclass(frozen=True)
class TownMatches:
    towns: tuple[Town, ...]


def town_words(value: str) -> str:
    """Check what a person typed. An error never repeats it."""
    words = " ".join(value.split())
    if not MIN_TOWN_WORDS <= len(words) <= MAX_TOWN_WORDS or not words.isprintable():
        raise AnalysisError("invalid_town")
    return words


def town_label(value: object) -> str | None:
    """Check a name from the provider. Hidden characters could make it look like another one."""
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > MAX_TOWN_LABEL or not value.isprintable():
        raise ValueError("unusable name")
    return " ".join(value.split()) or None
