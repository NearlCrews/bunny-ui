"""Numbers in the text of an answer, and the calculated values that they stand for.

A placeholder is exact: BunnyUI writes the value. What the sentence calls that value is read
from the words beside it. A number that a model wrote by itself must equal a cited value, with
its scale, its sign, its unit, and the same words.
"""

import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta

from bunnyui.domain.analysis import METRICS, ChangeEvent, ChangeKind, Fact, Metric, Series, Unit
from bunnyui.domain.analysis_evidence import Evidence, Item, quantity, window_of
from bunnyui.domain.analysis_passages import (
    DOWN,
    PLACEHOLDER,
    REFERENCE,
    TIME_PARTS,
    Claim,
    Passage,
    Problem,
    clauses,
    words,
)
from bunnyui.domain.analysis_times import Mention, stated_hours, times_fit, without_times
from bunnyui.domain.outbound import ALIAS
from bunnyui.domain.workspace import TimeRange

_NUMBER_WORDS: Mapping[str, float] = {
    "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
    "thousand": 1000, "dozen": 12,
}  # fmt: skip
# These also have other uses, such as "one of the nodes", so they count only before a noun.
_SMALL_WORDS: Mapping[str, float] = {"zero": 0, "one": 1, "two": 2}
_NUMBER = re.compile(
    rf"(?:(?<![\w.)])(?P<sign>[-+\u2212]))?(?<![\w.])(?P<digits>\d+(?:,\d{{3}})*(?:\.\d+)?)"
    rf"|\b(?P<word>{words(_NUMBER_WORDS)})\b|\b(?P<small>{words(_SMALL_WORDS)})\b",
    re.IGNORECASE,
)
_SPAN = re.compile(r"[\s-]?(minutes?|days?|weeks?|hours?)\b", re.IGNORECASE)
_ADVICE = re.compile(
    rf"\b(?:\d+|{words(_NUMBER_WORDS)}|{words(_SMALL_WORDS)})[\s-](?:more )?"
    r"(?:minutes?|hours?|days?|weeks?)\b",
    re.IGNORECASE,
)
_SPANS = {"minute": 1 / 60, "hour": 1.0, "day": 24.0, "week": 168.0}
_RATIO_WORDS = re.compile(
    r"\b(?:(?<!middle )half|halved|twice|doubled?|tripled?|threefold|tenfold|quarter"
    r"|a third|two[- ]thirds)\b",
    re.IGNORECASE,
)

# Units

_UNITS: tuple[tuple[str, tuple[Unit, ...]], ...] = (
    (r"dBm\b", ()),
    (r"dB\b|decibels?\b", (Unit.DECIBEL,)),
    (r"%|percent\b|percentage points?\b", (Unit.PERCENT, Unit.RATIO)),
    (r"km\b|kilomet(?:er|re)s?\b", (Unit.KILOMETERS,)),
    (r"(?:°\s?C|degC|degrees C(?:elsius)?)\b", (Unit.CELSIUS,)),
    (r"hPa\b", (Unit.HECTOPASCAL,)),
    (r"m/s\b", (Unit.METERS_PER_SECOND,)),
    (r"mm\b|millimet(?:er|re)s?\b", (Unit.MILLIMETERS,)),
    (r"W/m(?:2|²)", (Unit.WATTS_PER_SQUARE_METER,)),
    (r"(?:[\w]+ ){0,2}(?:per hour|an hour|/h\b|/hour|each hour)", (Unit.PER_HOUR,)),
    (r"(?:full |usable )?(?:hours?|hrs?|h)\b", (Unit.HOURS,)),
)
# Words that can follow a finished value. Any other word after a measured value would be its unit.
_ORDINARY = re.compile(
    r"[^\w%°µ/]|$|(?:a|about|above|across|after|against|and|around|as|at|average|based|because"
    r"|before|being|below|between|both|but|by|compared|down|during|each|earlier|for|from|had|has"
    r"|higher|in|into|is|later|less|lower|median|more|of|on|or|out|over|overall|per|so|starting"
    r"|than|that|the|then|there|this|through|to|under|until|up|versus|was|were|when|where|which"
    r"|while|with|within|SNR|UTC|Z)\b",
    re.IGNORECASE,
)


# Units that no fact has. After a placeholder, they would follow its own unit.
_FOREIGN_UNIT = re.compile(
    r"\s?(?:[kMGm\u00b5]?(?:Hz|W|V|A|J|bps)|\u00b0\s?[FK]|ppm|mph|km/h|kPa|Pa|ms|(?:kilo|mega)?hertz"
    r"|(?:milli)?(?:volt|watt|amp)s?|knots?|seconds?|bytes?|miles?|feet|inch(?:es)?|degrees?)\b(?!-)"
)


def unit_after(text: str) -> tuple[Unit, ...] | None:
    """Return the units that the first words of a text name, or None without a known one."""
    text = text.lstrip(" -")
    return next((units for pattern, units in _UNITS if re.match(pattern, text)), None)


# What a word for a value or a count can refer to


def _metrics(*listed: Metric) -> frozenset[Metric]:
    return frozenset(listed)


_SIGNAL = _metrics(Metric.SNR_MEDIAN, Metric.SNR_CHANGE)
_RATES = _metrics(Metric.RECEPTION_RATE, Metric.RECEPTION_RATE_CHANGE)
_MEASURES: tuple[tuple[str, frozenset[Metric]], ...] = (
    # BunnyUI calculates no such value.
    (r"RSSI|signal strength", _metrics()),
    (r"SNR|signal[- ]to[- ]noise", _SIGNAL),
    (r"battery", _metrics(Metric.BATTERY_LEVEL)),
    (r"temperature", _metrics(Metric.TEMPERATURE, Metric.TEMPERATURE_LOW)),
    (r"humidity", _metrics(Metric.HUMIDITY)),
    (r"(?:air |surface )?pressure", _metrics(Metric.PRESSURE)),
    (r"wind|gusts?", _metrics(Metric.WIND_SPEED, Metric.WIND_GUST)),
    (r"radiation|sunshine", _metrics(Metric.SOLAR_RADIATION)),
    (r"precipitation|rain\w*", _metrics(Metric.PRECIPITATION)),
    (r"packet loss|loss|lost", _metrics(Metric.OBSERVATIONS_LOST)),
    (r"delivery rate", _metrics()),
    (r"repl(?:y|ies|ied)|answered|responses?|response rate", _metrics(Metric.RESPONSE_RATE)),
    (
        # "Collected for 24 h and received 3 per hour": it only describes the value beside it.
        r"collection share|(?:share of |amount of )?time with collection|collected for(?=\s*$)",
        _metrics(Metric.COLLECTION_SHARE),
    ),
    (r"reception rate|receptions per hour", _RATES),
)
_MEASURE = re.compile(
    "|".join(rf"(?P<m{index}>\b(?:{word})\b)" for index, (word, _) in enumerate(_MEASURES)),
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _Noun:
    pattern: str
    metrics: frozenset[Metric]
    # Parts of any fact that the word also fits.
    parts: frozenset[str] = frozenset()
    replies: frozenset[str] = frozenset()
    events: frozenset[ChangeKind] = frozenset()


_OBSERVED = frozenset(
    {
        ChangeKind.LINK_APPEARED,
        ChangeKind.LINK_NOT_SEEN,
        ChangeKind.NODE_APPEARED,
        ChangeKind.NODE_NOT_HEARD,
    }
)
_NOUNS = (
    _Noun(
        r"packets?|transmissions?",
        _metrics(Metric.LOGICAL_PACKETS, Metric.PACKETS_IN_HOUR, Metric.TYPICAL_PACKETS),
        events=_OBSERVED,
    ),
    _Noun(r"receptions?", _RATES | {Metric.RECEPTIONS}, events=_OBSERVED),
    _Noun(r"messages?", _metrics()),
    _Noun(r"nodes?|senders?", _metrics(Metric.NODES_HEARD)),
    _Noun(r"samples?", _metrics(Metric.LINK_SAMPLES), frozenset({"samples"}), events=_OBSERVED),
    _Noun(
        r"observations?",
        _metrics(Metric.OBSERVATIONS_LOST, Metric.EXCLUDED_OBSERVATIONS, Metric.LINK_SAMPLES),
        frozenset({"samples"}),
        events=_OBSERVED | {ChangeKind.OBSERVATIONS_LOST},
    ),
    _Noun(r"cop(?:y|ies)", _metrics(Metric.EXCLUDED_OBSERVATIONS)),
    _Noun(r"directions?|links?", _metrics(Metric.LINK_DIRECTIONS)),
    _Noun(
        r"requests?|attempts?|traceroutes?", _metrics(), replies=frozenset({"samples", "out_of"})
    ),
    _Noun(r"repl(?:y|ies)|answers?|responses?", _metrics(), replies=frozenset({"samples"})),
)
_ANY_NOUN = "|".join(noun.pattern for noun in _NOUNS)
_NOUN = re.compile(rf"\b(?:{_ANY_NOUN})\b", re.IGNORECASE)
_ADJECTIVE = (
    r"distinct|independent|active|other|different|successful|counted|received|recorded|observed"
    r"|excluded|typical|separate|single|reception|packet|traceroute|link|new|total|lost|more|test"
)
# The noun that directly follows a number, such as "independent reception samples".
_FOLLOWING = re.compile(rf"\s*(?:(?:{_ADJECTIVE})\s+){{0,3}}(?P<noun>{_ANY_NOUN})\b", re.IGNORECASE)
# "Packets: 48", and "the number of nodes heard was 2".
_NAMING = re.compile(
    r"(?::|\b(?:was|were|is|are|of|numbered|numbering|totall?ed|totall?ing|count(?:ed)?))\s*$",
    re.IGNORECASE,
)
# "25% of 3 requests" names the requests, and not the replies among them.
_OF_REQUESTS = re.compile(
    r"\b(?:of|to|from)\s*\|\s*(?:requests?|attempts?|traceroutes?)\b"
    r"|\|\s*(?:\w+\s+)?(?:requests?|attempts?|traceroutes?) (?:was|were|have been) (?:sent|made)\b",
    re.IGNORECASE,
)
# "The median SNR was" announces a measured value, and never the number of its samples.
_VALUE = re.compile(
    rf"\b(?:median|average|mean|level|value|rate|share|percentage)\b|{_MEASURE.pattern}",
    re.IGNORECASE,
)
_COUNT = re.compile(
    r"\b(?:numbers?|count\w*|totals?|samples?|observations?|requests?|attempts?|how many)\b",
    re.IGNORECASE,
)
_CHANGED = re.compile(
    r"\b(?:chang\w+|differ\w*|(?:rose|risen|rises?|grew|grown|fell|fallen|falls?|dropped|drop"
    r"|dropping|climbed|improved|worsened|declined|increased?|decreased?|gained?|lost|shift\w*)"
    r"(?=\s+(?:by|of|was|is)?\s*$))",
    re.IGNORECASE,
)
_CHANGED_BY = re.compile(
    r"\b(?:chang\w+|differ\w*|rose|risen|rises?|grew|fell|fallen|falls?|drop\w*|climb\w*|improv\w+"
    r"|worsen\w*|declin\w+|increas\w+|decreas\w+|lower|higher|weaker|stronger|better|worse)\s+by"
    r"\s*$"
    r"|\b(?:change|drop|rise|fall|decline|increase|decrease|difference)\s+(?:of|was|is)\s*$",
    re.IGNORECASE,
)
_STATED = re.compile(r"\b(?:was|were|is|are|of|at|had|averaged)\s*$", re.IGNORECASE)
_NOT_COLLECTED = re.compile(
    r"\b(?:stopped|stopping|gap|unknown|offline|down|missed|missing"
    r"|(?:not|n['\u2019]t) collect(?:ed|ing)?)\b[^,\]]*$",
    re.IGNORECASE,
)
# A measure before one of these describes a cause or another question, and not the next value.
_NEW_PART = re.compile(
    r"\b(?:caus\w+|led to|leads? to|explain\w*|brought|reasons?|may|might|could)\b"
    r"|,\s*(?:whether|if|how|what|or)\b",
    re.IGNORECASE,
)
_COLLECTED = re.compile(r"\bcollect(?:ed|ing)\s+(?:for|during)\s*$", re.IGNORECASE)


def names_count(item: Item, part: str | None, text: str) -> bool | None:
    """Whether the words for things in a text fit a count. None means that it has no such word."""
    found = [noun for noun in _NOUNS if re.search(rf"\b(?:{noun.pattern})\b", text, re.IGNORECASE)]
    return any(_fits_noun(noun, item, part) for noun in found) if found else None


def _fits_noun(noun: _Noun, item: Item, part: str | None) -> bool:
    if isinstance(item, ChangeEvent):
        return item.kind in noun.events
    if item.metric is Metric.RESPONSE_RATE:
        return part in noun.replies
    if part in noun.parts:
        return True
    # The sample count of a rate or a total counts the same things.
    return part in {None, "value", "samples"} and item.metric in noun.metrics


def fits_words(item: Item, part: str | None, before: str, after: str) -> bool:
    """Whether the words beside a value name the metric and the kind of value that it has."""
    if part == "hours_collecting":
        return _NOT_COLLECTED.search(before) is None
    found = quantity(item, None if part == "middle_half" else part)
    unit = item.unit if isinstance(item, Series) else found[1] if found is not None else None
    # Another value before this one ends what the earlier words can describe.
    own = re.split(r"\]\]", before)[-1]
    following = _FOLLOWING.match(after)
    if part == "samples" and _OF_REQUESTS.search(before + "|" + after):
        return False
    if (
        part in {"samples", "out_of"}
        and following is None
        and _NAMING.search(own)
        and _VALUE.search(own)
        and not _COUNT.search(own)
        and not re.search(r"\bout of\s*$", own)
    ):
        return False
    if following is not None and unit in {Unit.COUNT, Unit.PER_HOUR}:
        if names_count(item, part, following["noun"]) is False:
            return False
    elif unit is Unit.COUNT and _NAMING.search(own) and names_count(item, part, own) is False:
        return False
    if isinstance(item, ChangeEvent):
        stopped = item.kind is ChangeKind.COLLECTION_STOPPED
        return not (
            stopped and _COLLECTED.search(before) and not _NOT_COLLECTED.search(before)
        ) and (unit is Unit.COUNT or _measure(before, after) is None)
    if part not in {None, "value", "middle_half"} or unit is Unit.COUNT:
        return True
    named = _measure(before, after)
    if named is not None and item.metric not in named and following is None:
        return False
    if METRICS[item.metric].change:
        return not (_STATED.search(own) and named is not None and not _CHANGED.search(before))
    return _CHANGED_BY.search(own) is None


def _measure(before: str, after: str) -> frozenset[Metric] | None:
    """Return what the nearest measure beside a value can be, or None without one."""
    # "4 mm of precipitation" names its own measure, whatever the sentence measured before.
    match = re.match(rf"\s*(?:of\s+)?(?:median\s+)?(?:{_MEASURE.pattern})", after, re.IGNORECASE)
    if match is None:
        found = list(_MEASURE.finditer(_NEW_PART.split(before)[-1]))
        match = found[-1] if found else None
    if match is None:
        match = re.match(
            rf"\s*(?:(?:of|in|is|was|as|the|a|median|average|typical)\s+){{0,4}}(?:{_MEASURE.pattern})",
            after,
            re.IGNORECASE,
        )
    if match is None:
        return None
    return next(
        metrics for index, (_, metrics) in enumerate(_MEASURES) if match[f"m{index}"] is not None
    )


# Checks


def mentions_of(passage: Passage, evidence: Evidence) -> Callable[[str], list[Mention]]:
    """Return what finds the values of a clause, with every cited item that each can come from."""
    return _reader(passage, evidence).mentions


def _reader(passage: Passage, evidence: Evidence) -> _Reader:
    cited = _with_parents(passage.cited, evidence)
    windows = [
        *(window_of(item) for item in cited.values()),
        *(
            window
            for result in evidence.results
            for window in (result.window, result.baseline)
            if window is not None
        ),
    ]
    lengths = {(window.until - window.since) / timedelta(hours=1) for window in windows}
    lengths |= stated_hours(passage.text)
    return _Reader(passage, cited, evidence, windows, lengths)


def check_quantities(passage: Passage, evidence: Evidence) -> Iterator[Problem]:
    text = passage.text
    if passage.advice:
        text = _ADVICE.sub(lambda match: " " * len(match[0]), text)
    reader = _reader(passage, evidence)
    codes = [
        problem
        for clause in clauses(text)
        for problem in (*reader.placeholders(clause), *reader.literals(clause)[1])
    ]
    if _RATIO_WORDS.search(text):
        codes.append("unsupported_number")
    if not times_fit(passage, evidence, reader.windows, reader.mentions):
        codes.append("wrong_time")
    yield from (passage.problem(code) for code in dict.fromkeys(codes))


def _with_parents(cited: Mapping[str, Item], evidence: Evidence) -> dict[str, Item]:
    """A change also supports the two values that it was calculated from."""
    ids = {parent for item in cited.values() if isinstance(item, Fact) for parent in item.parents}
    parents = {name: item for name, item in evidence.items.items() if item.id in ids}
    return {**cited, **parents}


@dataclass(frozen=True)
class _Value:
    """One number that a cited item supports."""

    name: str
    item: Item
    part: str | None
    value: float
    unit: Unit


@dataclass(frozen=True)
class _Reader:
    passage: Passage
    cited: Mapping[str, Item]
    evidence: Evidence
    windows: Sequence[TimeRange]
    # Lengths of time, in hours, that a sentence can state without a fact.
    lengths: set[float]

    def mentions(self, clause: str) -> list[Mention]:
        found = [
            Mention(*match.span(), ((match[1], self.cited[match[1]]),))
            for match in PLACEHOLDER.finditer(clause)
            if match[2] not in TIME_PARTS and match[1] in self.cited
        ]
        return sorted([*found, *self.literals(clause)[0]], key=lambda item: item.start)

    def placeholders(self, clause: str) -> Iterator[str]:
        for match in PLACEHOLDER.finditer(clause):
            item, part = self.cited.get(match[1]), match[2]
            if item is None or part in TIME_PARTS or isinstance(item, Series):
                continue
            before, after = clause[: match.start()], clause[match.end() :]
            found = quantity(item, None if part == "middle_half" else part)
            named = unit_after(after)
            if found is not None and (
                found[1] not in named if named is not None else _FOREIGN_UNIT.match(after)
            ):
                yield "wrong_unit"
            elif not fits_words(item, part, before, after):
                yield "wrong_metric"

    def literals(self, clause: str) -> tuple[list[Mention], list[str]]:
        """Find the values behind the numbers that a model wrote, and the reasons against them."""
        rest = clause
        for pattern in (PLACEHOLDER, REFERENCE, ALIAS):
            rest = pattern.sub(lambda match: " " * len(match[0]), rest)
        rest = without_times(rest, self.windows)
        mentions: list[Mention] = []
        problems: list[str] = []
        for match in _NUMBER.finditer(rest):
            before, after = clause[: match.start()], rest[match.end() :]
            if match["small"] is not None and not _is_quantity(before, after):
                continue
            if self._counts_nothing(Claim(clause, *match.span()), match["small"] is not None):
                continue
            number, tolerance = _number(match)
            if self._is_length(number, after) or self._is_list(number, after):
                continue
            sign = {"-": -1, "\u2212": -1, "+": 1}.get(match["sign"] or "", 0)
            found = [
                item
                for item in self._candidates(after)
                if _equals(item, number, sign, tolerance, before, after)
            ]
            named = [item for item in found if _unit_fits(item.unit, after)]
            bound = [
                item
                for item in named
                if fits_words(item.item, item.part, before, clause[match.end() :])
            ]
            if bound:
                items = tuple({item.name: item.item for item in bound}.items())
                mentions.append(Mention(*match.span(), items, number * (sign or 1), tolerance))
            else:
                problems.append(
                    "wrong_metric" if named else "wrong_unit" if found else "unsupported_number"
                )
        return mentions, problems

    def _candidates(self, after: str) -> Iterator[_Value]:
        yield from _values(self.cited, self.evidence)
        if not self.passage.own and _FOLLOWING.match(after):
            # What limits a finding has no citations of its own. It can repeat a total of the mesh.
            totals = {
                name: item
                for name, item in self.evidence.items.items()
                if name not in self.cited
                and isinstance(item, Fact)
                and item.unit is Unit.COUNT
                and not (item.subject.node_id or item.subject.transmitter)
            }
            yield from _values(totals, self.evidence)

    def _counts_nothing(self, claim: Claim, small: bool) -> bool:
        """Whether a number beside a thing is no statement about how many were observed."""
        clause = claim.sentence
        # "Ten or more traceroutes"
        after = re.sub(r"^\s+or \w+(?=\s)", "", clause[claim.end :])
        if _FOLLOWING.match(after) is None or _DEFINITE.search(clause[: claim.start]):
            return False
        if self.passage.advice:
            # "Send three more requests, and check who received them"
            asked = _LOOK.split(clause)[0]
            return claim.start < len(asked) and _SEEN.search(asked) is None
        return small and (
            claim.open or _GENERAL.match(clause) is not None or _SEEN.search(clause) is None
        )

    def _is_length(self, number: float, after: str) -> bool:
        span = _SPAN.match(after)
        hours = number * _SPANS[span[1].lower().rstrip("s")] if span is not None else None
        return hours is not None and any(abs(hours - length) < 0.01 for length in self.lengths)

    def _is_list(self, number: float, after: str) -> bool:
        """Whether a number such as "two nodes" counts the names of the text itself."""
        noun = re.match(r"\s*(node|source|site)s?\b", after, re.IGNORECASE)
        if noun is None:
            return False
        kind = noun[1].capitalize() + "-"
        listed = {name for name in ALIAS.findall(self.passage.text) if name.startswith(kind)}
        return len(listed) == number


def _number(match: re.Match[str]) -> tuple[float, float]:
    if match["digits"] is None:
        word = (match["word"] or match["small"]).lower()
        return {**_NUMBER_WORDS, **_SMALL_WORDS}[word], 1e-9
    digits = match["digits"].replace(",", "")
    decimals = len(digits.partition(".")[2])
    return float(digits), 0.5 * 10**-decimals + 1e-9


_DEFINITE = re.compile(r"\b(?:the|these|those|all|its|your|only)\s*$", re.IGNORECASE)
_LOOK = re.compile(r"\b(?:check|see|look|verify|confirm|compare|note)\b", re.IGNORECASE)
# "Heard by both" can describe a packet in general, but "were heard" and "heard two" cannot.
_SEEN = re.compile(
    r"\b(?:is|are|was|were|has|have|had|did|shows?|lists?|sent|heard|saw|got|gave|came|lost|fell|rose"
    r"|kept|left|took|went|\w+ed)\b"
    r"(?! by\b)",
    re.IGNORECASE,
)
# "A packet is one message"
_GENERAL = re.compile(
    rf"\W*(?:(?:and|so|because|while|since)\s+)*(?:an?|each|every|any)\s+(?:{_ANY_NOUN})\s+"
    r"(?:is|can|may|counts?|means?|gives?)\b",
    re.IGNORECASE,
)
_GENERIC = re.compile(
    r"\b(?:the|these|those|both|than|least|most|any|each|every|per|same|as|or)\s*$", re.IGNORECASE
)


def _is_quantity(before: str, after: str) -> bool:
    """Whether "zero", "one", or "two" counts something that BunnyUI also counts or measures."""
    if _GENERIC.search(before) or re.search(r"\b(?:can|could|may|might)\b", before):
        return False
    following = _FOLLOWING.match(after)
    if following is not None:
        if following["noun"].lower().startswith("direction"):
            # A link has one or two directions, whatever was counted.
            return False
        # "One packet can have several receptions" is no count.
        return not re.match(r"\s+(?:can|could|may|might)\b", after[following.end() :])
    if _SPAN.match(after):
        return re.search(r"\b(?:for|lasted|of|by)\s*$", before, re.IGNORECASE) is not None
    return unit_after(after) is not None


def _equals(
    found: _Value, number: float, sign: int, tolerance: float, before: str, after: str
) -> bool:
    value = found.value
    if found.unit is Unit.RATIO and re.match(r"\s?(?:%|percent)", after):
        value *= 100
    if sign or value >= 0:
        # Zero has no sign, and "+" can only name a change.
        return abs(number * (sign or 1) - value) <= tolerance
    # "Fell by 7 dB" carries the sign in its words, and the check of changes compares them.
    change = isinstance(found.item, Fact) and METRICS[found.item.metric].change
    return change and DOWN.search(before + after) is not None and abs(number + value) <= tolerance


# "Observed 40 times", and not "40 times higher".
_TIMES = re.compile(r"\s+times\b(?!\s+(?:as|the|more|less|\w+er)\b)", re.IGNORECASE)


def _unit_fits(unit: Unit, after: str) -> bool:
    named = unit_after(after)
    if named is not None:
        return unit in named
    if unit is Unit.COUNT and (_FOLLOWING.match(after) or _TIMES.match(after)):
        return True
    # Any other word would be a unit such as MHz, or something that BunnyUI does not count.
    return _ORDINARY.match(after.lstrip(" -")) is not None


def _values(items: Mapping[str, Item], evidence: Evidence) -> Iterator[_Value]:
    for name, item in items.items():
        if isinstance(item, Series):
            known: Iterable[float] = {
                point.value for point in evidence.points(name) if point.value is not None
            }
            yield from (_Value(name, item, None, value, item.unit) for value in known)
            continue
        parts = (None, "samples", "out_of", "hours_collecting")
        for part in parts:
            found = quantity(item, part)
            if found is not None:
                yield _Value(name, item, part, *found)
        if isinstance(item, Fact) and item.spread is not None:
            yield from (_Value(name, item, "middle_half", edge, item.unit) for edge in item.spread)
