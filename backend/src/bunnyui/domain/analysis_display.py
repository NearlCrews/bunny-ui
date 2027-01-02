"""What a reader sees of a checked answer: its sentences with names and calculated values."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from bunnyui.domain.analysis import METRICS, Fact, Metric, Unit
from bunnyui.domain.analysis_evidence import Evidence, Item, moment, quantity, time_of
from bunnyui.domain.analysis_passages import PLACEHOLDER, REFERENCE, TIME_PARTS
from bunnyui.domain.analysis_quantities import names_count, unit_after
from bunnyui.domain.outbound import ALIAS, Aliases, AliasKind


@dataclass(frozen=True)
class Part:
    """A piece of a sentence: plain text, a name, or a value that BunnyUI calculated."""

    text: str
    kind: Literal["text", "node", "source", "network", "site", "evidence"] = "text"
    # The ID of the named subject, or the name of the evidence.
    ref: str | None = None


def shown(item: Item, part: str | None = None) -> str | None:
    """Write one value of the evidence. A change always has its sign."""
    if part in TIME_PARTS:
        at = time_of(item, part)
        return moment(at) if at is not None else None
    if part == "middle_half":
        if not isinstance(item, Fact) or item.spread is None:
            return None
        return " to ".join(_quantity(edge, item.unit) for edge in item.spread)
    found = quantity(item, part)
    if found is None:
        return None
    change = isinstance(item, Fact) and part in {None, "value"} and METRICS[item.metric].change
    return _quantity(*found, signed=change)


# What a count counts. A sentence needs the word, unless the model already wrote it.
_NOUNS: Mapping[Metric, tuple[str, str]] = {
    Metric.NODES_HEARD: ("node", "nodes"),
    Metric.LOGICAL_PACKETS: ("packet", "packets"),
    Metric.PACKETS_IN_HOUR: ("packet", "packets"),
    Metric.RECEPTIONS: ("reception", "receptions"),
    Metric.EXCLUDED_OBSERVATIONS: ("copy", "copies"),
    Metric.LINK_DIRECTIONS: ("link direction", "link directions"),
    Metric.LINK_SAMPLES: ("sample", "samples"),
    Metric.OBSERVATIONS_LOST: ("observation", "observations"),
}
_RATE_NOUNS: Mapping[Metric, str] = {
    Metric.RECEPTION_RATE: "receptions",
    Metric.RECEPTION_RATE_CHANGE: "receptions",
    Metric.TYPICAL_PACKETS: "packets",
}
# "There are 40 because a reception counts": the noun after "because" names something else.
_NEXT_STATEMENT = re.compile(
    r"[.,;:]|\b(?:because|since|while|when|which|that|if|so)\b", re.IGNORECASE
)
# "There were 0 of link evidence" does not say that link directions are counted.
_LINK_EVIDENCE = re.compile(r"\blink evidence\b", re.IGNORECASE)
# A number before one of these needs no other noun.
_PLAIN = re.compile(r"\b(?:times?|more)\b", re.IGNORECASE)
_PLURAL = re.compile(
    r"((?: (?!and\b|or\b|of\b)[a-z-]+){0,2} )(repl)ies\b"
    r"|((?: (?!and\b|or\b|of\b)[a-z-]+){0,2} (?:packet|reception|node|sample|request|sender"
    r"|observation|direction))s\b"
)
_RATE_NOUN = re.compile(r" (?:packets|receptions)\b(?! (?:per|an|each))")


def _in_sentence(item: Item, part: str | None, before: str, after: str) -> str | None:
    """Write a value so that its unit or noun stands in the sentence exactly once."""
    value = shown(item, part)
    found = quantity(item, part)
    if value is None or found is None or not isinstance(item, Fact):
        return value
    part, unit = None if part == "value" else part, found[1]
    if unit is Unit.COUNT:
        nouns = _NOUNS.get(item.metric) if part is None else None
        if part == "samples" and item.metric is not Metric.RESPONSE_RATE:
            nouns = _NOUNS[Metric.LINK_SAMPLES]
        # Only words of the same part of the sentence can name what the number counts.
        following = _NEXT_STATEMENT.split(after)[0].split()[:3]
        preceding = re.split(r"[.,;]\s", before)[-1].split()
        # "Copies that do not count: 5" names it in the whole heading.
        preceding = preceding if before.rstrip().endswith(":") else preceding[-3:]
        near = ALIAS.sub(" ", PLACEHOLDER.sub(" ", " ".join([*preceding, *following])))
        near = _LINK_EVIDENCE.sub(" ", near)
        if nouns is None or _PLAIN.search(near) or names_count(item, part, near):
            return value
        return f"{value} {nouns[value != '1']}"
    if unit is Unit.PER_HOUR and part is None and unit_after(after) is None:
        # "Received 3 per hour" does not say what was counted.
        noun, clause = _RATE_NOUNS.get(item.metric), re.split(r"[.;]\s", before)[-1]
        if noun and not re.search(
            r"\brates?\b|\b(?:packet|reception)s?\b", clause + after[:20], re.IGNORECASE
        ):
            number = value.removesuffix(" per hour")
            return f"{number} {noun.removesuffix('s') if number == '1' else noun} per hour"
    repeated = unit_after(after)
    if repeated is None or unit not in repeated:
        return value
    return value.removesuffix("%").removesuffix(" per hour").partition(" ")[0]


def _quantity(value: float, unit: Unit, *, signed: bool = False) -> str:
    if unit is Unit.RATIO:
        return (
            f"{value * 100:.0f}%" if round(value * 100, 1).is_integer() else f"{value * 100:.1f}%"
        )
    number = f"{value:+,.2f}" if signed and value else f"{value:,.2f}"
    number = number.rstrip("0").rstrip(".")
    words = {
        Unit.COUNT: "",
        Unit.HOURS: " h",
        Unit.PERCENT: "%",
        Unit.CELSIUS: " °C",
        Unit.PER_HOUR: " per hour",
    }
    return number + words.get(unit, f" {unit.value}")


def parts(
    text: str, evidence: Evidence, aliases: Aliases, names: Mapping[tuple[AliasKind, str], str]
) -> tuple[Part, ...]:
    """Put values and present names into a checked sentence."""
    found: list[Part] = []
    position = 0
    both = re.compile(
        f"{PLACEHOLDER.pattern}|(?P<alias>{ALIAS.pattern})|(?P<reference>{REFERENCE.pattern})"
    )
    for match in both.finditer(text):
        if match.start() > position:
            found.append(Part(text[position : match.start()]))
        position = match.end()
        if (alias := match.group("alias")) is not None:
            subject = aliases.find(alias)
            found.append(
                Part(names.get(subject, alias), subject[0], subject[1])
                if subject is not None
                else Part(alias)
            )
            continue
        if (reference := match.group("reference")) is not None:
            found.append(
                Part(
                    reference,
                    "evidence" if reference in evidence.items else "text",
                    reference if reference in evidence.items else None,
                )
            )
            continue
        name = match.group(1)
        item = evidence.items.get(name)
        before, after = text[: match.start()], text[match.end() :]
        value = _in_sentence(item, match.group(2), before, after) if item is not None else None
        # "saw 6 per hour packets" becomes "saw 6 packets per hour".
        counted = _RATE_NOUN.match(after)
        if value is not None and value.endswith(" per hour") and counted is not None:
            value = value.removesuffix(" per hour") + counted[0] + " per hour"
            position += counted.end()
        elif value == "1" and (plural := _PLURAL.match(after)) is not None:
            # "1 replies" becomes "1 reply".
            value += f"{plural[1]}{plural[2]}y" if plural[2] else plural[3]
            position += plural.end()
        found.append(Part(value or name, "evidence", name))
    if position < len(text):
        found.append(Part(text[position:]))
    return tuple(found)
