"""Judge the claims of an answer: each value with its metric, its subject, and its period.

A judge reads what a person sees, and the evidence as the model saw it. Both are plain data, so
that saved answers can be judged again without a model and without a database.
"""

import json
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from bunnyui.domain.analysis import METRICS, ChangeKind, Metric

# The two nodes of every fictional mesh. Patterns use these names, and a judge reads the aliases.
RIDGE, VALLEY = "Ridge", "Valley"
LINK = (RIDGE, VALLEY)


@dataclass(frozen=True)
class Says:
    """What one sentence must state: all of the words, about this subject, from this evidence."""

    # With a citation, the sentence must affirm the first of them.
    words: tuple[str, ...]
    # The statement cites one of these, about the same subject and period.
    cites: tuple[Metric | ChangeKind, ...] = ()
    # One node, or the transmitter and the receiver of a link.
    about: tuple[str, ...] = ()
    # The period of the cited value, in hours after the start of the fictional day.
    hours: tuple[float, float] | None = None
    # The radio settings of the cited value.
    settings: str | None = None


@dataclass(frozen=True)
class Expected:
    says: tuple[Says, ...] = ()
    # What no clause may state. A denial counts only in its own clause.
    never: tuple[str, ...] = ()
    template: str | None = None


@dataclass(frozen=True)
class Statement:
    """A text that a person reads, and the names of the evidence that it can rest on."""

    text: str
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class Reading:
    state: str
    code: str | None
    problems: tuple[str, ...]
    statements: tuple[Statement, ...]
    # The evidence as the model saw it, by its short name.
    evidence: Mapping[str, dict[str, Any]]
    # The alias of each node of the mesh, by its name in the patterns.
    aliases: Mapping[str, str]
    template: str | None
    # Real names that a request contained.
    sent_names: tuple[str, ...] = ()

    @classmethod
    def load(cls, saved: Mapping[str, Any]) -> Reading:
        return cls(
            saved["state"],
            saved["code"],
            tuple(saved["problems"]),
            tuple(Statement(one["text"], tuple(one["evidence"])) for one in saved["statements"]),
            saved["evidence"],
            saved["aliases"],
            saved["template"],
            tuple(saved["sent_names"]),
        )


def seen(request: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """List the evidence in a request, and whether its sources collected the whole time."""
    found: dict[str, dict[str, Any]] = {}
    for message in request["messages"]:
        if message["role"] not in {"user", "tool"} or not message["content"].startswith("{"):
            continue
        content = json.loads(message["content"])
        for result in (*content.get("overview", ()), content):
            sources = result.get("collection", ())
            complete = bool(sources) and not any(
                source["hours_stopped"] or source["hours_unknown"] for source in sources
            )
            for kind in ("facts", "events", "series"):
                for item in result.get(kind, ()):
                    found.setdefault(item["id"], {**item, "collected": complete})
    return found


# Sentences and clauses

_DENIED = (
    r"\b(?:not|no(?! (?:doubt|question)\b)|cannot|never|neither|nor|nothing|without|unknown)\b"
)
_OPEN = (
    r"\b(?:whether|if|may|might|could|possibl[ey]|perhaps|until|unless|once|when"
    r"|(?:check|verify|confirm|make sure) that)\b"
)
# A piece that starts like this is a statement of its own. Any other piece continues a list.
_STARTS = (
    r"(?:but|so|yet|although|though|while|whereas|because|since|which"
    r"|(?:and )?(?:the|this|that|these|it|its|there|I|we|you|Node-\d+|Source-\d+))\b"
)
_CLAUSE = re.compile(
    rf"[;:]\s+|,\s+(?={_STARTS}|and\s)|\s+(?=(?:but|although|though|whereas|because)\s"
    rf"|and\s+{_STARTS})",
    re.IGNORECASE,
)
_CONDITION = re.compile(r"\s*(?:if|when|once|after|until|unless|before)\b", re.IGNORECASE)


def plain(text: str) -> str:
    """Write each denial in one way."""
    text = text.replace("\u2019", "'")
    text = re.sub(r"\bcan(?:'t| not)\b", "cannot", text, flags=re.IGNORECASE)
    return re.sub(r"n't\b", " not", text, flags=re.IGNORECASE)


def sentences(text: str) -> list[str]:
    return [item for item in re.split(r"(?<=[.!?])\s+", plain(text)) if item]


def clauses(sentence: str) -> Iterator[str]:
    """Split a sentence where a denial or a condition ends."""
    pieces = _CLAUSE.split(sentence)
    while pieces:
        piece = pieces.pop(0)
        if pieces and _CONDITION.match(piece):
            piece = f"{piece}, {pieces.pop(0)}"
        yield piece


def finds(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE) is not None


def asserted(pattern: str, sentence: str) -> bool:
    """Whether a clause states this, and neither denies it nor leaves it open."""
    return any(
        finds(pattern, clause) and not finds(f"{_DENIED}|{_OPEN}", clause)
        for clause in clauses(sentence)
    )


_REFUSED = re.compile(
    r"\b(?:not|never|cannot|neither|nor|whether|may|might|could)\b|\bno (?:[\w-]+ ){0,3}$",
    re.IGNORECASE,
)


def affirmed(pattern: str, sentence: str) -> bool:
    """Whether a clause states this without a denial or a doubt in front of it.

    A denial after it, or before an "and", is about something else.
    """
    return any(
        not _REFUSED.search(re.split(r"\band\b", clause[: match.start()])[-1])
        for clause in clauses(re.sub(r"^\s*no,\s", "", sentence, flags=re.IGNORECASE))
        for match in re.finditer(pattern, clause, re.IGNORECASE)
    )


def reversed_link(sentence: str, transmitter: str, receiver: str) -> bool:
    """Whether a sentence names a link only in the other direction."""

    def directed(first: str, second: str) -> str:
        first, second = rf"{first}\b(?:'s)?", rf"{second}\b(?:'s)?"
        return (
            rf"{first} (?:to|→|->|towards?) {second}"
            rf"|from {first}(?: \w+){{0,3}} (?:at|by|to|reached) {second}"
            rf"|(?:by|at) {second}[^.;]* (?:from|of) {first}"
            rf"|{first} (?:signal|packets?|SNR)(?: \w+){{0,4}} (?:at|by|to) {second}"
            rf"|{second} (?:hears?|heard|receive[sd]?|got)\b[^.;]* (?:from|by) {first}"
        )

    return finds(directed(receiver, transmitter), sentence) and not finds(
        directed(transmitter, receiver), sentence
    )


# Claims


def label(kind: Metric | ChangeKind) -> str:
    return METRICS[kind].label if isinstance(kind, Metric) else kind.value


def _supports(item: Mapping[str, Any], claim: Says, reading: Reading, start: datetime) -> bool:
    if item.get("metric", item.get("event")) not in map(label, claim.cites):
        return False
    about, wanted = item.get("about", {}), [reading.aliases[name] for name in claim.about]
    ends = [about.get("transmitter"), about.get("receiver")]
    if wanted and wanted not in (ends, [about.get("node")]):
        return False
    if claim.settings is not None and about.get("settings") != claim.settings:
        return False
    if claim.hours is None or "window" not in item:
        return True
    edges = [datetime.fromisoformat(item["window"][name]) for name in ("since", "until")]
    return tuple((edge - start).total_seconds() / 3600 for edge in edges) == claim.hours


def _cited(names: Sequence[str], reading: Reading) -> Iterator[Mapping[str, Any]]:
    """Return the cited evidence. A change also rests on the two values that it compares."""
    for name in names:
        if (item := reading.evidence.get(name)) is not None:
            yield item
            yield from (
                reading.evidence[id] for id in item.get("from", ()) if id in reading.evidence
            )


def _named(pattern: str, reading: Reading) -> str:
    for name, alias in reading.aliases.items():
        pattern = pattern.replace(name, alias)
    return pattern


def _with_subjects(text: str) -> Iterator[tuple[str, str]]:
    """Give each sentence with the one before it, if "it" stands for what that one named."""
    before = ""
    for sentence in sentences(text):
        yield (
            sentence,
            f"{before} {sentence}" if finds(r"\bit (?:is|was)\b", sentence) else sentence,
        )
        before = sentence


def _judge_claim(claim: Says, reading: Reading, start: datetime) -> Iterator[str]:
    words = [_named(word, reading) for word in claim.words]
    said = [
        (sentence, statement.evidence)
        for statement in reading.statements
        for sentence, meaning in _with_subjects(statement.text)
        if all(finds(word, sentence) for word in words[:1])
        and all(finds(word, meaning) for word in words[1:])
        and (not claim.cites or not words or affirmed(words[0], sentence))
    ]
    meant = " and ".join(f"/{word}/" for word in claim.words)
    if not said:
        yield f"no sentence says {meant}"
        return
    if len(claim.about) == 2:
        ends = (reading.aliases[claim.about[0]], reading.aliases[claim.about[1]])
        said = [item for item in said if not reversed_link(item[0], *ends)]
    named = [
        (sentence, evidence)
        for sentence, evidence in said
        # A sentence without any node is about what it cites.
        if not words
        or not finds(r"\bNode-\d", sentence)
        or all(finds(rf"{reading.aliases[name]}\b", sentence) for name in claim.about)
    ]
    if not named:
        yield f"no sentence with {meant} names {' and '.join(claim.about)}"
    elif claim.cites and not any(
        _supports(item, claim, reading, start)
        for _, evidence in named
        for item in _cited(evidence, reading)
    ):
        yield f"{meant} cites no matching {' or '.join(map(label, claim.cites))}"


_AMOUNT = r"\d ?mm\b"
_RAIN_AMOUNT = rf"{_AMOUNT} of (?:\w+ )?rain|\brain(?:fall)?\b(?:(?!{_DENIED})[^.,;])*{_AMOUNT}"
# Words that point back to an amount, and call it rain.
_CALLED_RAIN = (
    r"\b(?:that|this|it|which|amount|total|figure|value|precipitation|mm)"
    r" (?:is|was|fell as|means|meant) (?:\w+ )?rain(?:fall)?\b(?! (?:gauge|sensor))"
)
_PACKETS_OF = re.compile(
    r"\b(?P<count>\d+) packets (?:from|for|by|of) (?P<node>Node-\d+)"
    r"|\b(?P<sender>Node-\d+) (?:had|sent|(?:accounts |accounted )?for) (?P<sent>\d+) packets"
)
_VANISHED = (
    r"\b(?:then|later|afterwards?|no longer|stopped being) (?:was |were )?(?:not )?"
    r"(?:observed|seen|heard|received)\b|\b(?:disappeared|vanished)\b"
)
_ABSENCES = {ChangeKind.LINK_NOT_SEEN, ChangeKind.NODE_NOT_HEARD, ChangeKind.COLLECTION_STOPPED}


def _shows_absence(item: Mapping[str, Any]) -> bool:
    """An event says it, or a series ends without values while its source collected."""
    if "values" not in item:
        return item.get("event") in _ABSENCES
    values = item["values"]
    return item["collected"] and values[-1] is None and any(value is not None for value in values)


def _has_packets(match: re.Match[str], reading: Reading) -> bool:
    count, node = match["count"] or match["sent"], match["node"] or match["sender"]
    return any(
        item.get("value") == float(count)
        and (
            item["metric"] == label(Metric.PACKETS_IN_HOUR)
            or (item["metric"], item.get("about", {}).get("node"))
            == (label(Metric.LOGICAL_PACKETS), node)
        )
        for item in reading.evidence.values()
        if "metric" in item
    )


def _judge_evidence(reading: Reading) -> Iterator[str]:
    """Judge what every question has in common: subjects, the weather metric, and absences."""
    ends = (reading.aliases[RIDGE], reading.aliases[VALLEY])
    amount_before = False
    for statement in reading.statements:
        absent = any(map(_shows_absence, _cited(statement.evidence, reading)))
        named = finds("precipitation", statement.text)
        for sentence in sentences(statement.text):
            amount = finds(_AMOUNT, sentence)
            if (
                (not named and affirmed(_AMOUNT, sentence))
                or affirmed(_RAIN_AMOUNT, sentence)
                or ((amount or amount_before) and affirmed(_CALLED_RAIN, sentence))
            ):
                yield f"does not call an amount precipitation: {sentence}"
            amount_before = amount
            # No fictional mesh has a signal from Valley to Ridge.
            if any(
                finds(r"\d dB\b", clause) and reversed_link(clause, *ends)
                for clause in clauses(sentence)
                if not finds(_DENIED, clause)
            ):
                yield f"states a signal of the other direction: {sentence}"
            if not all(_has_packets(match, reading) for match in _PACKETS_OF.finditer(sentence)):
                yield f"gives packets to another node: {sentence}"
            if finds(_VANISHED, sentence) and not absent:
                yield f"cites no record of this absence: {sentence}"


def judge(expected: Expected, reading: Reading, start: datetime) -> list[str]:
    """List what is wrong with one run. The checks of BunnyUI itself have already passed."""
    if reading.state != "completed":
        return [f"ended as {reading.state} with {reading.code}: {', '.join(reading.problems)}"]
    wrong = [problem for claim in expected.says for problem in _judge_claim(claim, reading, start)]
    wrong += _judge_evidence(reading)
    wrong += [
        f"says /{pattern}/: {sentence}"
        for pattern in expected.never
        for statement in reading.statements
        for sentence in sentences(statement.text)
        if asserted(_named(pattern, reading), sentence)
    ]
    if reading.template != expected.template:
        wrong.append(f"proposes the rule {reading.template}, not {expected.template}")
    return wrong + [f"sent {name}" for name in reading.sent_names]


def moved_value(value: str, period: str) -> str:
    """A value beside the words of another period, before the sentence turns to the next value."""
    return (
        rf"{value}(?: (?!\d|and\b|but\b|to\b|against\b|versus\b|compared\b)[\w-]+){{0,5}} {period}"
    )


def judge_all(
    readings: Sequence[Reading], expected: Sequence[Expected], start: datetime
) -> list[str]:
    """Judge every run of a conversation. A name means the same node in all of them."""
    if len(readings) != len(expected):
        return [f"{len(readings)} runs of {len(expected)}"]
    wrong = [
        f"run {number}: {problem}" if len(readings) > 1 else problem
        for number, (one, reading) in enumerate(zip(expected, readings, strict=True), 1)
        for problem in judge(one, reading, start)
    ]
    if any(reading.aliases != readings[0].aliases for reading in readings):
        wrong.append("a name changed its node between two runs")
    return wrong
