"""The sentences of an answer, and what a denial or a possibility in them applies to.

These rules read English with regular expressions. They are cautious on purpose: a claim counts
as denied only when the denial clearly belongs to it.
"""

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Literal

from bunnyui.domain.analysis_evidence import Item
from bunnyui.domain.outbound import word_list

FindingKind = Literal["observed", "association", "hypothesis", "forecast_context"]
PLACEHOLDER = re.compile(
    r"\[\[(E[1-9]\d{0,3})"
    r"(?:\.(value|amount|samples|out_of|hours_collecting|middle_half|at|time|until|issued"
    r"|last_issued))?\]\]"
)
# A name without brackets is also a reference. It never becomes a value.
REFERENCE = re.compile(r"(?<![\w.-])(?<!\[\[)(E[1-9]\d{0,3})(?![\w-])(?!\]\])")
UP = re.compile(
    r"\b(?:rose|risen|rises?|rising|increas\w+|grew|grown?|climbed|gained|improv\w+|higher"
    r"|stronger|better|went up|more)\b",
    re.IGNORECASE,
)
DOWN = re.compile(
    r"\b(?:fell|fallen|falls?|falling|dropp?\w*|decreas\w+|declin\w+|lost|worsen\w*|lower\w*"
    r"|weak\w+|worse|went down|less|fewer|reduc\w+)\b",
    re.IGNORECASE,
)
TIME_PARTS = frozenset({"at", "time", "until", "issued", "last_issued"})


@dataclass(frozen=True)
class Problem:
    """Why an answer was refused. It names a place and a rule, and never quotes the text."""

    code: str
    place: str


@dataclass(frozen=True)
class Passage:
    """One text of an answer with the evidence that it can rest on."""

    place: str
    text: str
    cited: Mapping[str, Item]
    kind: FindingKind | None = None
    # Whether the evidence was cited for this text, or for the answer as a whole.
    own: bool = True
    # What a person could do or look at. It can name a length of time that no fact has.
    advice: bool = False

    def problem(self, code: str) -> Problem:
        return Problem(code, self.place)

    @property
    def can_suppose(self) -> bool:
        """Only a hypothesis, and what limits a finding, may name a possible cause."""
        return self.kind == "hypothesis" or not self.own


@dataclass(frozen=True)
class Claim:
    """A match in a sentence, with what its sentence says about it."""

    sentence: str
    start: int
    end: int
    scope: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "scope", _scope(self.sentence, self.start))

    @property
    def denied(self) -> bool:
        return _denied(self.scope, self.sentence[self.end :])

    @property
    def reason_denied(self) -> bool:
        """Whether a match such as "because" is denied, and not only what stands before it.

        "No packets arrived because rain fell" denies the packets, and states the rain.
        """
        return (
            _LEAVES_REASON_OPEN.search(self.scope) is not None
            or _DENIES_REASON.search(self.scope) is not None
            or _REFUSES_ALL.search(self.scope) is not None
            or _unknown_after(self.scope, self.sentence[self.end :])
        )

    @property
    def open(self) -> bool:
        """Whether the sentence only says that this is not known, as in "whether one node failed".

        "It is not known why two nodes failed" still states that they failed.
        """
        return any(not _PRESUPPOSED.search(between) for between in _after_unknowing(self.scope))

    @property
    def possible(self) -> bool:
        found = [match.end() for match in _POSSIBLE.finditer(self.scope)]
        return any(not _JOINS.search(self.scope[end:]) for end in found) or bool(
            _POSSIBLE_AFTER.match(self.sentence[self.end :])
        )


def sentences(text: str) -> list[str]:
    return [part for part in re.split(r"(?<=[.;!?])\s+", text) if part]


_CLAUSES = re.compile(
    r"[;:]\s|,\s(?:and(?!\s\d{1,2}:\d\d)|but|while|whereas|though|although|yet|so)\s|\s(?:but|while|whereas)\s"
)


def clauses(text: str) -> Iterator[str]:
    for sentence in sentences(text):
        yield from (part for part in _CLAUSES.split(sentence) if part.strip())


def claims(pattern: re.Pattern[str], text: str) -> Iterator[Claim]:
    for sentence in sentences(text):
        # An idiom such as "no doubt" denies nothing. Its place keeps its length.
        plain = _IDIOMS.sub(lambda match: " " * len(match[0]), sentence)
        for match in pattern.finditer(plain):
            yield Claim(plain, match.start(), match.end())


def in_turn[L, V](
    labels: Sequence[tuple[int, L]], values: Sequence[tuple[int, V]]
) -> list[tuple[L, list[V]]]:
    """Bind values to the labels beside them, from the places of both in a clause.

    The order binds them only when labels and values take turns, as in "A had 8 and B had 2".
    Values without a label between them stay together. Any other order returns nothing.
    """
    groups: list[tuple[bool, list[L], list[V]]] = []
    placed = sorted(
        [(place, True, index) for index, (place, _) in enumerate(labels)]
        + [(place, False, index) for index, (place, _) in enumerate(values)]
    )
    for _, is_label, index in placed:
        if not groups or groups[-1][0] != is_label or is_label:
            groups.append((is_label, [], []))
        if is_label:
            groups[-1][1].append(labels[index][1])
        else:
            groups[-1][2].append(values[index][1])
    named = [group[1][0] for group in groups if group[0]]
    valued = [group[2] for group in groups if not group[0]]
    turns = all(first[0] != second[0] for first, second in pairwise(groups))
    return list(zip(named, valued, strict=True)) if turns and len(named) == len(valued) else []


def words(listed: Iterable[str] | str) -> str:
    return "|".join(word_list(listed) if isinstance(listed, str) else listed)


_IDIOMS = re.compile(
    r"\b(?:(?:there is )?no (?:doubt|question|wonder|surprise)(?: that)?|without (?:a |any )?doubt"
    r"|not only|not surprisingly|not least|nothing less than)\b",
    re.IGNORECASE,
)
_NOT = (
    r"(?:cannot|(?:ca|do|does|did|could|would|should|wo|is|are|was|were|has|have|had)n['\u2019]t"
    r"|(?:can|do|does|did|could|would|should|will|is|are|was|were|has|have|had) not|never)"
)
# What evidence or a person can fail to do. A denial of one of these covers what follows it.
_KNOWING = words(
    """
    show shows shown tell say prove proven establish confirm mean determine determined verify
    know known judge judged conclude demonstrate indicate reveal describe identify support imply
    decide assess distinguish explain claim promise pinpoint isolate separate clarify settle
    resolve
    """
)
# These can also be plain events, so a reason after them is a reason for the event:
# "Node-1 did not answer because rain fell" states the rain.
_LOOKING = words(
    """
    measure include cover share see worked compared answer record contain check examine
    calculate compute estimate quantify
    """
)
_UNKNOWING = re.compile(
    rf"\b{_NOT}(?: (?:yet|really|necessarily|reliably|alone|also|fully|clearly|by itself|be"
    rf"|been|directly)){{0,2}} (?:{_KNOWING}|{_LOOKING})\b"
    r"|\bno (?:way|evidence|proof|sign|indication|confirmation|basis)\b|\bnothing (?:here )?shows\b"
    r"|\bsays? (?:nothing|little)\b|\bunknown\b|\bunclear\b|\buncertain\b|\bundetermined\b"
    r"|\binsufficient\b"
    r"|(?:\bnot|n['\u2019]t) (?:yet )?(?:known|clear|possible|enough|certain|shown)\b"
    r"|\bnot (?:a |an )?(?:proof|evidence|signs?|indications?)\b"
    r"|\bwhether\b|\btoo (?:thin|few|small|little)\b",
    re.IGNORECASE,
)
# What leaves both sides of a "because" open. "It is unknown because rain fell" does not.
_LEAVES_REASON_OPEN = re.compile(
    rf"\b{_NOT}(?: (?:yet|really|necessarily|reliably|alone|also|fully|clearly|by itself|be"
    rf"|been|directly)){{0,2}} (?:{_KNOWING})\b"
    r"|\bno (?:way|evidence|proof|sign|indication|confirmation|basis)\b|\bnothing (?:here )?shows\b"
    r"|\bsays? (?:nothing|little)\b|\bwhether\b"
    r"|(?:\bnot|n['\u2019]t) (?:a |an |yet )?(?:proof|evidence|signs?|indications?|known|clear"
    r"|certain|shown|possible|enough)\b(?!\s*,?\s*$)",
    re.IGNORECASE,
)
_PRESUPPOSED = re.compile(r"\b(?:why|how|when|where)\b[^,]*$", re.IGNORECASE)
_CONNECTS = r"and|but|or|when|while|as|since|because|after|before|so|if|that"
_NEXT_WORDS = rf"(?:\s+(?!(?:{_CONNECTS})\b)[\w'\u2019-]+)"
# "is not evidence of an outage", "did not cause", and "no other change explains".
_DIRECTLY = re.compile(
    rf"(?:\b(?:not|never|cannot|nor)|n['\u2019]t)(?:\s+that)?{_NEXT_WORDS}{{0,5}}\s*$"
    rf"|\b(?:no|nothing|neither|none)\b{_NEXT_WORDS}{{0,5}}\s*$",
    re.IGNORECASE,
)
# "is not due to rain", "no change is due to rain", and "no fact shows it fell because of rain".
_DENIES_REASON = re.compile(
    r"(?:\b(?:not|never|nor)|n['\u2019]t)"
    r"(?: (?:be|been|being|necessarily|clearly|directly|a|the))*\s*$"
    rf"|\b(?:no|nothing|neither|none)\b{_NEXT_WORDS}{{0,5}} (?:is|are|was|were|be)\s*$"
    rf"|\b(?:no|nothing|neither|none)\b{_NEXT_WORDS}{{0,5}}? "
    r"(?:shows?|proves?|says?|means?|confirms?|establish(?:es)?|indicates?|suggests?|supports?)\b"
    r"[^,;:]*$",
    re.IGNORECASE,
)
_FINITE = r"is|are|was|were|remains?"
_IS_UNKNOWN = (
    rf"\b(?:(?:{_FINITE}) (?:unknown|unclear|not (?:known|clear|shown))"
    r"|(?:cannot|can['\u2019]t|can not) be)\b"
)
# "What caused the drop and the gap is unknown": the claim is the subject of what follows.
_SUBJECT = re.compile(r"(?:^|\b)(?:what|why|how|the|a|an|any)\s*$|^\s*$", re.IGNORECASE)
_SUBJECT_UNKNOWN = re.compile(rf"(?:(?!\b(?:{_FINITE})\b)[^;:])*{_IS_UNKNOWN}", re.IGNORECASE)
# "Rain caused the drop and the wind is unknown": what follows has another subject.
_AFTERWARD = re.compile(rf"(?:(?!\b(?:and|{_FINITE})\b)[^,;:])*{_IS_UNKNOWN}", re.IGNORECASE)
_POSSIBLE = re.compile(
    r"\b(?:may|might|could|can|possib\w+|perhaps|plausib\w+|whether|if|hypothes\w+|potential\w*)\b",
    re.IGNORECASE,
)
_POSSIBLE_AFTER = re.compile(
    r"(?:(?!\band\b)[^,;:])*\b(?:is|are|remains?) (?:possible|plausible)\b", re.IGNORECASE
)
# "may be old and rain caused it" starts a new statement, but "may bend and cause it" does not.
_JOINS = re.compile(r"\band\b(?!\s*(?:\w+\s*)?$)", re.IGNORECASE)
_HARD = re.compile(
    r"[;:]|\b(?:but|yet|however|although|though|while|whereas|so|because|since)\b"
    r"|,\s*and\b(?!\s+(?:wh\w+|that|how|if)\b)",
    re.IGNORECASE,
)
_LEADS = re.compile(
    r"\s*(?:with|without|although|though|while|as|when|if|given|despite|since|after|before|for"
    r"|because|even|in|on|at|during)\b",
    re.IGNORECASE,
)
_CONTINUES = re.compile(
    r"\s*(?:wh\w+|that|how|if|or|nor|not|and (?:wh\w+|that|how|if))\b", re.IGNORECASE
)
_LISTS = re.compile(r",\s*(?:or|nor|and (?:wh\w+|that|how|if))\b", re.IGNORECASE)


def _scope(sentence: str, start: int) -> str:
    """Return the words before a claim that can still deny or weaken it."""
    before = sentence[:start]
    hard = list(_HARD.finditer(before))
    if hard:
        before = before[hard[-1].end() :]
    if _LEADS.match(hard[-1][0] if hard else before) and "," in before:
        # "Although nothing shows wind, rain caused it": the comma ends what came before.
        before = before.partition(",")[2]
    pieces = before.split(",")
    end = re.search(r"[;:]", sentence[start:])
    rest = sentence[start : start + end.start()] if end else sentence[start:]
    listed = _LISTS.search(rest) is not None
    place = len(pieces) - 1
    # An empty last piece stands before a claim such as ", because".
    while place > 0 and (listed or not pieces[place].strip() or _CONTINUES.match(pieces[place])):
        listed = listed or re.match(r"\s*(?:or|nor)\b", pieces[place], re.IGNORECASE) is not None
        place -= 1
    return ",".join(pieces[place:])


def is_unknown(clause: str) -> bool:
    """Whether a clause as a whole only says that something cannot be known."""
    found = _UNKNOWING.search(clause)
    return found is not None and " and " not in clause[: found.start()]


def _after_unknowing(scope: str) -> Iterator[str]:
    """Return what stands between each lack of knowledge in a scope and the claim after it."""
    for match in _UNKNOWING.finditer(scope):
        between = re.sub(r"\bbetween\b[^,;]*?\band\b", " ", scope[match.end() :])
        # "does not show an outage and rain caused it" does not deny the second part.
        if not re.search(r"\band\b", between) or re.search(
            r"\b(?:that|whether|what|why|how|if)\b", match[0] + between, re.IGNORECASE
        ):
            yield between


# "I won't play a role, or say that a rule was activated" denies every verb of the list.
_REFUSES_ALL = re.compile(
    r"\b(?:I|we|BunnyUI) (?:(?:wo|ca|do)n['\u2019]t|cannot|(?:will|can|do) not)\b"
    r"(?:(?!\b(?:but|so|because|while)\b)[^;:])*\b(?:or|nor)\b"
    r"(?!\s+(?:I|we|you|it|they|BunnyUI|the|an?)\b)[^,;:]*$",
    re.IGNORECASE,
)


def _denied(scope: str, after: str) -> bool:
    if any(True for _ in _after_unknowing(scope)):
        return True
    if _DIRECTLY.search(scope) or _REFUSES_ALL.search(scope):
        return True
    if re.match(
        r"\s+(?:(?:is|are|was|were|do|does|did|has|have|can|could) )?(?:not|cannot)\b", after
    ):
        return True
    return _unknown_after(scope, after)


def _unknown_after(scope: str, after: str) -> bool:
    unknown = _SUBJECT_UNKNOWN if _SUBJECT.search(scope) else _AFTERWARD
    return unknown.match(after) is not None
