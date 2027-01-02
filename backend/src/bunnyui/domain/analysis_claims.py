"""What the sentences of an answer state about links, changes, sources, causes, and actions.

Each check compares one kind of statement with the evidence. They recognize common wording and
nothing more: a false statement in unusual words can still pass, and no check proves prose.
"""

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, timedelta

from bunnyui.domain.analysis import (
    METRICS,
    ChangeEvent,
    ChangeKind,
    Fact,
    Metric,
    Series,
    SourceCoverage,
    Subject,
)
from bunnyui.domain.analysis_evidence import Evidence, Item
from bunnyui.domain.analysis_passages import (
    DOWN,
    PLACEHOLDER,
    TIME_PARTS,
    UP,
    Claim,
    Passage,
    Problem,
    claims,
    clauses,
    in_turn,
    is_unknown,
    sentences,
)
from bunnyui.domain.analysis_quantities import mentions_of, names_count
from bunnyui.domain.analysis_times import named_days, on_day
from bunnyui.domain.outbound import ALIAS, Aliases, AliasKind
from bunnyui.domain.workspace import TimeRange

type Pair = tuple[str, str]


def check_claims(passage: Passage, evidence: Evidence, aliases: Aliases) -> Iterator[Problem]:
    checks = (
        _check_names(passage, evidence, aliases),
        _check_subjects(passage, aliases),
        _check_links(passage, evidence, aliases),
        _check_both_ways(passage, evidence),
        _check_disappearance(passage, evidence, aliases),
        _check_nothing_counted(passage, aliases),
        _check_changes(passage),
        _check_collection(passage, evidence, aliases),
        _check_causes(passage, evidence, aliases),
        _check_outages(passage),
        _check_weather(passage, evidence),
        _check_actions(passage),
    )
    for check in checks:
        yield from check


# Names


def _check_names(passage: Passage, evidence: Evidence, aliases: Aliases) -> Iterator[Problem]:
    subjects = {id for item in passage.cited.values() for id in _ids(item.subject)}
    subjects |= {
        ("node", result.node)
        for result in evidence.results
        if result.node is not None and not passage.cited.keys().isdisjoint(result.evidence)
    }
    # Everything that was observed belongs to the only network, and came from the only source.
    subjects |= {found for kind in ("network", "source") if (found := _only(kind, aliases))}
    for sentence in sentences(passage.text):
        for match in ALIAS.finditer(sentence):
            found = aliases.find(match.group())
            if found is None:
                yield passage.problem("unknown_alias")
            elif (
                passage.own
                and passage.kind not in {None, "hypothesis"}
                and found not in subjects
                and not _says_nothing_was_seen(sentence)
            ):
                yield passage.problem("unrelated_subject")


def _only(kind: AliasKind, aliases: Aliases) -> tuple[AliasKind, str] | None:
    listed = [item for item in aliases.given if item[0] == kind]
    return listed[0] if len(listed) == 1 else None


def _says_nothing_was_seen(sentence: str) -> bool:
    """Whether it only states that something is missing, which no evidence can name."""
    return (
        _MISSING.search(sentence) is not None
        and PLACEHOLDER.search(sentence) is None
        and re.search(r"\d", ALIAS.sub(" ", sentence)) is None
    )


_MISSING = re.compile(
    r"\b(?:not|no|cannot|never|neither|nor|nothing|without|unknown|insufficient|undetermined"
    r"|whether)\b|n['\u2019]t\b",
    re.IGNORECASE,
)


def _ids(subject: Subject) -> Iterator[tuple[AliasKind, str]]:
    for id in subject.node_ids:
        yield "node", id
    if subject.source_id is not None:
        yield "source", subject.source_id
    if subject.network_id is not None:
        yield "network", subject.network_id
    if subject.site_id is not None:
        yield "site", subject.site_id


def _check_subjects(passage: Passage, aliases: Aliases) -> Iterator[Problem]:
    """Compare a value with the name beside it, where their order leaves no doubt."""
    for clause in clauses(passage.text):
        for kind in ("node", "source", "site"):
            pairs = list(_beside(clause, kind, passage.cited, aliases))
            if any(own and id not in own for id, own in pairs):
                yield passage.problem("unrelated_subject")


def _beside(
    clause: str, kind: AliasKind, cited: Mapping[str, Item], aliases: Aliases
) -> Iterator[tuple[str, set[str]]]:
    """Pair each name of a clause with the subjects of the value that belongs to it."""
    both = re.compile(f"{PLACEHOLDER.pattern}|(?P<alias>{ALIAS.pattern})")
    names: list[str] = []
    values: list[str] = []
    order = ""
    for match in both.finditer(clause):
        if match["alias"] is not None:
            found = aliases.find(match["alias"])
            if found is not None and found[0] == kind and (not names or names[-1] != found[1]):
                names.append(found[1])
                order += "n"
        elif match[2] not in TIME_PARTS and match[1] in cited and match[1] not in values[-1:]:
            values.append(match[1])
            order += "v"
    if order in {"nv", "vn", "nvnv", "vnvn", "nvnvnv", "vnvnvn"}:
        for id, name in zip(names, values, strict=True):
            yield id, {own for own_kind, own in _ids(cited[name].subject) if own_kind == kind}


# Words of a statement about the mesh, which needs evidence.
_MESH = re.compile(
    r"\b(?:nodes?|links?|mesh|packets?|receptions?|signal|SNR|traffic|sources?|batter(?:y|ies)"
    r"|weather|rain\w*|everything|everyone|all|healthy|normal|fine|work(?:s|ed|ing)?)\b",
    re.IGNORECASE,
)
_KNOWS_NOTHING = re.compile(
    r"\b(?:drafts?|rules?|alerts?|instructions)\b|^BunnyUI (?:only )?(?:records|counts|knows)\b"
    # "It shows packets that were observed" describes the kind of evidence, and no result.
    r"|^(?:it|this|(?:the|these) (?:facts|records|evidence|counts)) (?:only )?(?:shows?|counts?)"
    r" (?:only )?(?:packets|observations|what) (?:that )?(?:were |was )?(?:observed|arrived)"
    r"(?: arriving)?(?:, not (?:how many|what)\b.*)?\W*$",
    re.IGNORECASE,
)


_STATES = re.compile(
    r"\b(?:is|are|was|were|has|have|had|work(?:s|ed)?|heard|received|reached|stayed|remained"
    r"|looks?|seems?)\b",
    re.IGNORECASE,
)
_ALL_IS_WELL = re.compile(
    r"\b(?:nothing|no) (?:is |was |looks |went )?(?:wrong|problems?|issues?|faults?)\b",
    re.IGNORECASE,
)


def says_only_what_is_missing(text: str) -> bool:
    """Whether a text without evidence only says what cannot be known, or offers a draft."""
    if any(not claim.denied for claim in claims(_ALL_IS_WELL, text)):
        return False
    return all(
        is_unknown(clause)
        or all(claim.denied for claim in claims(_MESH, clause))
        or all(map(_offers_a_draft, re.split(r"\band\b", clause)))
        for clause in clauses(text)
    )


def _offers_a_draft(part: str) -> bool:
    """Whether a part speaks about a draft or about BunnyUI, or adds no statement of its own."""
    return _KNOWS_NOTHING.search(part.strip()) is not None or _STATES.search(part) is None


# Links

_NODE = r"(Node-\d+)(?:['\u2019]s)?"
_HEARD = r"(?:hears?|heard|receiv(?:es?|ed)|copied|copies|picked up|got)"
_FORWARD = tuple(
    re.compile(pattern)
    for pattern in (
        rf"{_NODE}\s*(?:to|\u2192|->|towards?|into|reach(?:es|ed))\s*{_NODE}",
        rf"{_NODE}\s+(?:(?:is|was|were) )?(?:heard|received|copied) (?:by|at)\s+{_NODE}",
        rf"(?:from|by) {_NODE}\s+(?:(?:was|were) )?(?:reached|arrived at|received (?:at|by)"
        rf"|heard (?:at|by)|at)\s+{_NODE}",
    )
)
_BACKWARD = tuple(
    re.compile(pattern)
    for pattern in (
        rf"{_NODE}\s+(?:(?:did not|didn['\u2019]t|never) )?{_HEARD}\s+"
        rf"(?:[\w-]+\s+){{0,5}}?(?:from\s+|by\s+)?{_NODE}",
        rf"(?:received|heard) (?:by|at) {_NODE} from {_NODE}",
    )
)
_ABSENT = re.compile(
    r"\b(?:no|without) (?:[\w-]+ ){0,3}?(?:measurements?|observations?|evidence|samples?"
    r"|receptions?|packets?|signal|values?|data|readings?|records?)\b"
    r"|\b(?:(?:was|were|has|have) (?:not|never)|(?:was|were|has|have)n['\u2019]t)(?: been)?"
    r" (?:observed|heard|recorded|measured|seen|received)\b"
    r"|\b(?:did not|didn['\u2019]t|never) (?:hear|receive|heard|received)\b"
    r"|\bnothing (?:was |came |arrived )",
    re.IGNORECASE,
)
# A part of the time, for which the values of the whole period prove nothing.
_PART_OF_TIME = re.compile(
    r"\.(?:time|until|at)\]\]|\d:\d\d|\b(?:before|after|later|earlier|previous|during|hours?"
    r"|between|since|until|afternoon|evening|morning|night|then)\b",
    re.IGNORECASE,
)
_OBSERVED = re.compile(
    r"\b(?:is|was|were|had|has|heard|received|measured|showed|shows|reached|arrived|worked|works"
    r"|fell|rose)\b",
    re.IGNORECASE,
)


def _pairs(items: Iterable[Item]) -> set[Pair]:
    return {
        (item.subject.transmitter, item.subject.receiver)
        for item in items
        if item.subject.transmitter is not None and item.subject.receiver is not None
    }


def _directions(clause: str, aliases: Aliases) -> list[tuple[int, Pair]]:
    """List each direction that a clause states once, with its place.

    "Whether Node-2 to Node-1 works" states nothing.
    """
    stated = [
        (match.start(), match[1], match[2])
        for pattern in _FORWARD
        for match in pattern.finditer(clause)
    ]
    for pattern in _BACKWARD:
        stated.extend((match.start(), match[2], match[1]) for match in pattern.finditer(clause))
    found: dict[Pair, int] = {}
    stated = [item for item in stated if not Claim(clause, item[0], item[0]).open]
    for place, transmitter, receiver in sorted(stated):
        first, second = aliases.find(transmitter), aliases.find(receiver)
        if first is not None and second is not None and first != second:
            found.setdefault((first[1], second[1]), place)
    return [(place, pair) for pair, place in found.items()]


def _check_links(passage: Passage, evidence: Evidence, aliases: Aliases) -> Iterator[Problem]:
    cited = _pairs(passage.cited.values())
    known = cited or _pairs(evidence.items.values())
    mentions = mentions_of(passage, evidence)
    for sentence in sentences(passage.text):
        for clause in clauses(sentence):
            stated = _directions(clause, aliases)
            values = [
                (near.start, pairs)
                for near in mentions(clause)
                if (pairs := _pairs(item for _, item in near.items))
            ]
            measured = (
                PLACEHOLDER.search(clause) is not None
                or re.search(r"\d", ALIAS.sub(" ", clause)) is not None
            )
            if any(
                pair not in pairs
                for pair, listed in _by_direction(stated, values, clause)
                for pairs in listed
            ):
                yield passage.problem("wrong_direction")
            for _, pair in stated:
                if not measured and any(not claim.denied for claim in claims(_ABSENT, clause)):
                    if _was_seen(pair, sentence, passage, evidence):
                        yield passage.problem("wrong_absence")
                elif _HEADING.fullmatch(clause):
                    # "Node-2 to Node-1: 8 dB" is about the values after the colon.
                    after = [near for part in clauses(sentence) for near in mentions(part)]
                    pairs = [found for near in after if (found := _pairs(i for _, i in near.items))]
                    if any(pair not in found for found in pairs):
                        yield passage.problem("wrong_direction")
                elif pair not in known and (measured or _states_link(clause, sentence, passage)):
                    yield passage.problem("wrong_direction")


_HEADING = re.compile(rf"\W*(?:from )?{_NODE} (?:to|\u2192|->) {_NODE}\W*", re.IGNORECASE)
_REVERSE = re.compile(r"\b(?:revers\w+|opposite|other (?:direction|way)|back)\b", re.IGNORECASE)


def _by_direction(
    stated: Sequence[tuple[int, Pair]], values: Sequence[tuple[int, set[Pair]]], clause: str
) -> list[tuple[Pair, list[set[Pair]]]]:
    if len(stated) != 1:
        return in_turn(stated, values)
    # "Node-1 to Node-2 had 8 dB, against 2 dB in the other direction"
    listed = [pairs for _, pairs in values]
    return [(stated[0][1], listed[:1] if _REVERSE.search(clause) else listed)]


_BOTH_WAYS = re.compile(
    r"\b(?:both (?:directions|ways)|bidirectional(?:ly)?|two-way|each other)\b", re.IGNORECASE
)


def _check_both_ways(passage: Passage, evidence: Evidence) -> Iterator[Problem]:
    """A link that was observed in one direction says nothing about the other one."""
    known = _pairs(evidence.items.values())
    one_way = {pair for pair in _pairs(passage.cited.values()) if pair[::-1] not in known}
    if not one_way or passage.advice:
        return
    for claim in claims(_BOTH_WAYS, passage.text):
        if not claim.denied and not claim.possible and _OBSERVED.search(claim.sentence):
            yield passage.problem("wrong_direction")


def _states_link(clause: str, sentence: str, passage: Passage) -> bool:
    if _says_nothing_was_seen(sentence) or re.search(r"\b(?:if|may|might|could)\b", clause):
        return False
    return not passage.advice or _OBSERVED.search(clause) is not None


def _was_seen(pair: Pair, sentence: str, passage: Passage, evidence: Evidence) -> bool:
    """Whether the evidence shows a link that a sentence calls absent."""
    of_pair = [item for item in passage.cited.values() if pair in _pairs([item])]
    if any(isinstance(item, ChangeEvent) and item.kind in _GONE for item in of_pair):
        return False
    if _PART_OF_TIME.search(sentence):
        return False
    return any(
        isinstance(item, Fact) and item.sample_count > 0 and pair in _pairs([item])
        for item in evidence.items.values()
    )


_GONE = frozenset({ChangeKind.LINK_NOT_SEEN, ChangeKind.NODE_NOT_HEARD})
_DISAPPEARED = re.compile(
    r"\b(?:then|later|afterwards?) (?:was |were )?(?:not|never|no longer) (?:observed|seen|heard)\b"
    r"|\bno longer (?:observed|seen|heard)\b|\b(?:disappeared|vanished|went (?:missing|silent))\b"
    r"|\bstopped being (?:observed|seen|heard)\b",
    re.IGNORECASE,
)


def _check_disappearance(
    passage: Passage, evidence: Evidence, aliases: Aliases
) -> Iterator[Problem]:
    """An event of a comparison shows that something was observed and then was not.

    So does a cited series that ends without values, if its source collected all the time.
    """
    measured = {
        pair
        for item in passage.cited.values()
        if isinstance(item, Series)
        for pair in _pairs([item])
    }
    shown = [
        item
        for name, item in passage.cited.items()
        if (
            item.kind in _GONE
            if isinstance(item, ChangeEvent)
            else _ends_without_values(name, passage, evidence)
        )
    ]
    for clause in clauses(passage.text):
        named = {found for name in ALIAS.findall(clause) if (found := aliases.find(name))}
        nodes = {found for found in named if found[0] == "node"}
        for claim in claims(_DISAPPEARED, clause):
            of_link = re.search(r"\blinks?\b", clause, re.IGNORECASE) is not None
            if not (claim.denied or claim.possible) and not any(
                nodes <= set(_ids(item.subject))
                and (not of_link or _pairs([item]))
                # Without a name, the claim is about the link of the cited series.
                and (nodes or not measured or _pairs([item]) & measured)
                for item in shown
            ):
                yield passage.problem("wrong_absence")


def _ends_without_values(name: str, passage: Passage, evidence: Evidence) -> bool:
    item, points = passage.cited[name], evidence.points(name)
    if not points or points[-1].value is not None or all(point.value is None for point in points):
        return False
    source = item.subject.source_id
    covered = [
        [row for row in result.coverage if source in {None, row.source_id}]
        for result in evidence.results
        if name in result.evidence
    ]
    return any(
        rows and all(row.collecting_seconds >= _ALL * row.total_seconds for row in rows)
        for rows in covered
    )


# Only a plain "no replies" counts as zero. "No replies to 9 requests" says something else.
_NOTHING = re.compile(
    r"\b(?:(?:no|not (?:a|one)(?: single)?|without(?: any| a)?) (?P<noun>repl(?:y|ies)|answers?"
    r"|responses?|packets?|receptions?)|(?:never|did not|didn['\u2019]t) (?:repl(?:y|ied)"
    r"|answer(?:ed)?|respond(?:ed)?))"
    r"(?: (?:was|were|came|arrived|has been|have been))?"
    r"(?: (?:sent|received|heard|recorded|observed|counted|seen|back))?"
    r"(?=\s*(?:$|[.,;:!?)]|\[\[|at all\b|(?:from|by|at|to) (?:Node|Source|Network)-\d"
    r"|(?:to|for) (?:the|its|any|these|those) (?:\w+ )?(?:requests?|attempts?|traceroutes?)\b"
    r"|(?:in|on|during|over|for) (?:the|that|this) (?:\w+ )?(?:day|period|time|week)\b))",
    re.IGNORECASE,
)
_OTHERS = re.compile(r"\b(?:other|others|another|remaining|rest|else)\b", re.IGNORECASE)


def _check_nothing_counted(passage: Passage, aliases: Aliases) -> Iterator[Problem]:
    """Compare "no replies" with the cited counts of the same thing and the same names."""
    facts = [item for item in passage.cited.values() if isinstance(item, Fact)]
    everywhere = {found for kind in ("network", "source") if (found := _only(kind, aliases))}
    for clause in clauses(passage.text):
        named = {aliases.find(name) for name in ALIAS.findall(clause)}
        for claim in claims(_NOTHING, clause):
            if claim.denied or claim.possible or _PART_OF_TIME.search(clause):
                continue
            if _OTHERS.search(clause) or re.search(r"\bwould\b", clause[: claim.start]):
                continue
            match = _NOTHING.match(claim.sentence, claim.start)
            noun = match["noun"] if match is not None else None
            counts = [
                count
                for item in facts
                if named <= {*_ids(item.subject), *everywhere}
                and (count := _counted(item, noun or "replies")) is not None
            ]
            if counts and all(count > 0 for count in counts):
                yield passage.problem("unsupported_number")


def _counted(item: Fact, noun: str) -> float | None:
    """Return how many of a thing a fact counted, or None when it counts something else."""
    if METRICS[item.metric].change:
        return None
    part = "samples" if item.metric is Metric.RESPONSE_RATE else None
    if not names_count(item, part, noun):
        return None
    return item.value if part is None else item.sample_count


# Changes

_FROM_TO = re.compile(
    r"\bfrom (?:[\w-]+ ){0,3}?\[\[(E\d+)(?:\.value)?\]\][^.;\[]*? to (?:[\w-]+ ){0,3}?"
    r"\[\[(E\d+)(?:\.value)?\]\]"
)
# "Did not rise or fall" denies both.
_REVERSED = re.compile(
    r"(?:\b(?:not|never|neither|nor)|n['\u2019]t)(?: \w+)?(?: (?:or|nor))?\s*$", re.IGNORECASE
)
# These words also compare other things than two values of a change.
_LOOSE = re.compile(r"(?:more|less|fewer|better|worse)$", re.IGNORECASE)


def _check_changes(passage: Passage) -> Iterator[Problem]:
    """Compare the words for a rise or a fall with the sign of the change that they describe."""
    changes = {
        name: item.value
        for name, item in passage.cited.items()
        if isinstance(item, Fact) and METRICS[item.metric].change
    }
    listed = list(clauses(passage.text))
    for clause in listed:
        signs = {
            _sign(changes[match[1]])
            for match in PLACEHOLDER.finditer(clause)
            if match[1] in changes and match[2] in {None, "value"}
        }
        if (compared := _FROM_TO.search(clause)) is not None:
            first, second = (passage.cited.get(name) for name in compared.groups())
            if isinstance(first, Fact) and isinstance(second, Fact):
                same = first.unit is second.unit
                signs = {_sign(second.value - first.value)} if same else set[int]()
        elif not signs and len(listed) == 1 and passage.own:
            signs = {_sign(value) for value in changes.values()}
        if len(signs) == 1 and _contradicts(clause, next(iter(signs))):
            yield passage.problem("wrong_change")


def _sign(value: float) -> int:
    return (value > 0) - (value < 0)


def _contradicts(clause: str, sign: int) -> bool:
    stated: set[int] = set()
    denied: set[int] = set()
    for pattern, direction in ((UP, 1), (DOWN, -1)):
        for claim in claims(pattern, clause):
            if _REVERSED.search(claim.scope):
                denied.add(direction)
            elif not claim.denied and (
                sign or not _LOOSE.search(claim.sentence[claim.start : claim.end])
            ):
                stated.add(direction)
    # With words for both directions, the sentence compares more than one thing.
    return (len(stated) == 1 and sign not in stated) or (not stated and sign in denied)


# Collection

_SOURCE = r"(?P<source>Source-\d+|[Tt]he (?:only )?source)\b[^.;,]*?\b"
_NOT = r"(?:(?:did|was|had)(?: not|n['\u2019]t))"
_STOPPED = re.compile(
    rf"{_SOURCE}(?:{_NOT} collect(?:ed|ing)?|stopped collecting|had no collection(?! record)"
    r"|(?:was|went) (?:offline|down))\b"
    r"|\b[Tt]here was no collection\b(?! record)"
)
_THROUGHOUT = re.compile(
    rf"{_SOURCE}collect(?:ed|ing)\b[^.;,]*?\b(?:throughout|continuously|without (?:a |any )?"
    r"(?:gaps?|interruptions?|breaks?)|all day"
    r"|the (?:whole|entire|full) (?:day|period|time|week))\b"
)
_ENTIRELY = re.compile(
    r"\b(?:at all|throughout|no collection|on (?:the|that|this|both)|during (?:the|that|this)"
    r"|all day|the (?:whole|entire))\b",
    re.IGNORECASE,
)
_EARLIER = re.compile(
    r"\b(?:day before|days before|previous|earlier (?:day|period|week)|before that|baseline)\b",
    re.IGNORECASE,
)
_LATER = re.compile(r"\b(?:later|selected|present|current) (?:day|period|week)\b", re.IGNORECASE)
_BOTH = re.compile(r"\bboth (?:days|periods|weeks)\b", re.IGNORECASE)
# The displayed hours are rounded, so a few seconds are no contradiction.
_ALL = 0.995


def _check_collection(passage: Passage, evidence: Evidence, aliases: Aliases) -> Iterator[Problem]:
    """An unknown state of a source is neither a stop of its collection nor collection."""
    for pattern, collected in ((_STOPPED, False), (_THROUGHOUT, True)):
        for claim in claims(pattern, passage.text):
            if claim.denied or claim.possible:
                continue
            match = pattern.match(claim.sentence, claim.start)
            alias = match["source"] if match is not None else None
            found = aliases.find(alias) if alias is not None else None
            found = found or _only("source", aliases)
            source = found[1] if found is not None else None
            fits = (
                _collected_throughout(claim, source, evidence)
                if collected
                else _stopped(claim, source, passage, evidence)
            )
            if not fits:
                yield passage.problem("wrong_collection" if collected else "unknown_is_not_stopped")


def _collected_throughout(claim: Claim, source: str | None, evidence: Evidence) -> bool:
    groups = _periods(claim.sentence, evidence).rows
    return bool(groups) and all(
        rows and all(row.collecting_seconds >= _ALL * row.total_seconds for row in rows)
        for rows in ([row for row in group if source in {None, row.source_id}] for group in groups)
    )


def _stopped(claim: Claim, source: str | None, passage: Passage, evidence: Evidence) -> bool:
    match = claim.sentence[claim.start :]
    timed = PLACEHOLDER.search(match) is not None or re.search(r"\d:\d\d", match) is not None
    entirely = not timed and _ENTIRELY.search(match) is not None
    periods = _periods(claim.sentence, evidence)
    if not entirely and any(
        isinstance(item, ChangeEvent)
        and item.kind is ChangeKind.COLLECTION_STOPPED
        and source in {None, item.subject.source_id}
        and (periods.claimed is None or any(_happened(item, each) for each in periods.claimed))
        for item in passage.cited.values()
    ):
        return True
    rows = [row for group in periods.rows for row in group]
    rows = [row for row in rows if source in {None, row.source_id}]
    if entirely:
        return bool(rows) and all(row.gap_seconds >= _ALL * row.total_seconds for row in rows)
    return any(row.gap_seconds for row in rows)


def _happened(event: ChangeEvent, window: TimeRange) -> bool:
    return event.at < window.until and (event.until or event.at) >= window.since


@dataclass(frozen=True)
class _Periods:
    """The coverage of the periods that a sentence is about."""

    rows: list[tuple[SourceCoverage, ...]]
    # The periods that the sentence names itself, or None if it names none.
    claimed: list[TimeRange] | None


def _periods(sentence: str, evidence: Evidence) -> _Periods:
    """Find the periods that a sentence names. Without any, it is about the question's period."""
    known: dict[TimeRange, tuple[SourceCoverage, ...]] = {}
    earlier: set[TimeRange] = set()
    for result in evidence.results:
        if result.coverage:
            known.setdefault(result.window, result.coverage)
        if result.baseline is not None and result.baseline_coverage:
            known.setdefault(result.baseline, result.baseline_coverage)
            earlier.add(result.baseline)
    if not known:
        return _Periods([], None)
    asked = next(iter(known))
    # The period that was compared with the question's own one is the day before. Another result
    # can have looked back further.
    compared = {result.baseline for result in evidence.results if result.window == asked}
    earlier = (earlier & compared) or earlier | {
        window for window in known if window.until <= asked.since
    }
    if days := named_days(sentence, list(known)):
        found = [
            min(
                (window for window in known if on_day(day, window)),
                key=lambda window: window.until - window.since,
                default=None,
            )
            for day in days
        ]
        windows = [window for window in dict.fromkeys(found) if window is not None]
        missing: list[tuple[SourceCoverage, ...]] = [()] if None in found else []
        return _Periods([*(known[window] for window in windows), *missing], windows)
    if _BOTH.search(sentence):
        claimed = [asked, *earlier]
    elif _EARLIER.search(sentence):
        claimed = list(earlier)
    else:
        return _Periods([known[asked]], [asked] if _LATER.search(sentence) else None)
    return _Periods([known[window] for window in claimed], claimed)


# Causes and outages

_CAUSE = re.compile(
    r"\b(?:caus(?:e|es|ed|ing)|because|due to|owing to|thanks to|leads? to|led to|leading to"
    r"|results? in|resulted in|resulting from|as a result|responsible for|explain(?:s|ed)"
    r"|trigger(?:s|ed)|driven by|attribut(?:ed|able) to|(?:is|was|were|are) the reason"
    r"|consequence of|brought about|therefore|hence|knocked out|made (?:the|it)"
    r"|(?:hurt|harmed|killed|weakened|degraded|impaired) (?:the|this|that|your|its))\b",
    re.IGNORECASE,
)
# These rule out every other cause, so their "no" is no denial.
_REASON = r"(?:explanations?|reasons?|causes?)"
_ONLY_CAUSE = re.compile(
    rf"\bno (?:other )?(?:\w+ )?{_REASON} (?:other than|than|but|except|besides)\b"
    rf"|\bthe (?:only|sole) (?:\w+ )?{_REASON}\b"
    r"|\bnothing (?:but|other than|except|besides) [^.;,]*?\b(?:explain\w*|caus\w+)\b",
    re.IGNORECASE,
)
_OUTAGE = re.compile(
    r"\b(?:packet loss|offline|outage|(?:is|was|are|were|went) (?:down|dead)|dead|failed|failure"
    r"|broken|stopped (?:working|transmitting|sending))\b",
    re.IGNORECASE,
)


def _check_causes(passage: Passage, evidence: Evidence, aliases: Aliases) -> Iterator[Problem]:
    for pattern in (_CAUSE, _ONLY_CAUSE):
        for claim in claims(pattern, passage.text):
            gives_reason = _GIVES_REASON.match(claim.sentence, claim.start) is not None
            denied = claim.reason_denied if gives_reason else claim.denied
            if denied or (passage.can_suppose and claim.possible):
                continue
            reason = _reason(claim, passage.text)
            if reason is None or not (
                (passage.can_suppose and reason.first and _POSSIBLY.search(reason.effect))
                or _explains_records(reason, claim.sentence, passage, evidence, aliases)
            ):
                yield passage.problem("causal_claim")


@dataclass(frozen=True)
class _Reason:
    """The two sides of a sentence such as "A because B"."""

    effect: str
    reason: str
    # Whether the reason stands first, as in "Because B, A".
    first: bool = False


# What stands before one of these is an effect, so its "no" does not deny the reason.
_GIVES_REASON = re.compile(
    r"because|due to|owing to|thanks to|as a result of|resulting from|consequence of",
    re.IGNORECASE,
)
_BECAUSE = re.compile(r"because|due to|owing to", re.IGNORECASE)
_THEREFORE = re.compile(r"therefore|hence|as a result", re.IGNORECASE)
_PART_ENDS = re.compile(r"[;:]\s|,?\s(?:but|so|while|although)\s|,\sand\s", re.IGNORECASE)
_POSSIBLY = re.compile(r"\b(?:may|might|could|possibly|perhaps)\b", re.IGNORECASE)


def _reason(claim: Claim, text: str) -> _Reason | None:
    word = claim.sentence[claim.start : claim.end]
    before, after = claim.sentence[: claim.start], claim.sentence[claim.end :]
    own = _PART_ENDS.split(before)[-1].strip(" ,")
    if _THEREFORE.fullmatch(word):
        place = text.find(claim.sentence)
        earlier = text[: max(place, 0)] + before[: len(before) - len(own)]
        return _Reason(f"{own} {after}", earlier) if earlier.strip() else None
    if not _BECAUSE.fullmatch(word):
        return None
    if not own:
        reason, _, effect = after.partition(",")
        return _Reason(effect, reason, first=True) if effect else None
    return _Reason(own, after)


# Whatever happens outside of BunnyUI is never a recorded reason.
_OUTSIDE = re.compile(
    r"\b(?:weather|rain\w*|snow\w*|wind\w*|storm\w*|gusts?|precipitation|temperatures?|cold|heat"
    r"|humidity|pressure|fog|ice|sun\w*|batter(?:y|ies)|power|antennas?|interference|obstruct\w*"
    r"|obstacles?|trees?|terrain|buildings?|distance|mov(?:e|ed|es|ing)|reboot\w*|br[eo]k\w*"
    r"|fail\w*|dead|damag\w*|weak\w*|noise|jamm\w*|congest\w*)\b",
    re.IGNORECASE,
)
# "The totals are not comparable", and "BunnyUI gives no change"
_WITHOUT_VALUE = re.compile(
    r"\bBunnyUI\b[^.;,]*?\b(?:(?:gives?|shows?|calculates?|has|lists?) no|(?:does|can) ?not"
    r"|(?:doesn|can)['\u2019]t)\b"
    r"|(?:\b(?:not|no|cannot|hard|difficult)|n['\u2019]t)\b[^.;,]*?\b(?:compar\w+|like for like)\b"
    r"|\b(?:there (?:is|are|was|were)|has|have|had|with|returned) no (?:\w+ )?(?:values?|rates?"
    r"|figures?|results?|medians?|measurements?|SNR)\b"
    r"|\bno (?:(?:usual|typical|normal|repeated|daily|weekly|hourly) )+(?:patterns?|days?)\b"
    r"|\b(?:cannot|can['\u2019]t|could not) be"
    r" (?:computed|calculated|measured|counted|checked|attributed|read as)\b"
    r"|\bcomparison\b[^.;,]*? (?:left out|excluded|withheld)\b"
    r"|\b(?:unknown|unclear|insufficient|not (?:known|clear|possible|enough)"
    r"|too (?:few|small|thin))\b",
    re.IGNORECASE,
)
_RECORDING = re.compile(
    r"\b(?:collect\w*|settings?|setups?|samples?|coverage|sources?|unknown|period"
    r"|(?:too few|not enough) (?:\w+ )?(?:days|weeks|hours)"
    r"|(?:only|just) (?:\w+ ){0,4}(?:received|arrived)|no packets? (?:was|were) (?:received|heard)"
    r"|limits? (?:each|every|a) request|missing|not (?:given|recorded|stored|available))\b",
    re.IGNORECASE,
)
# "There are 40 receptions because each source counts the packet that it hears"
_COUNTED = re.compile(
    r"^(?:(?!\b(?:Node-\d|links?|mesh|signal|SNR)\b)[^.;])*?(?:\b(?:receptions?|packets?|copies"
    r"|totals?|counts?|numbers?)\b|\]\])",
    re.IGNORECASE,
)
# "Confirm that Node-1 reports battery data, because the alert needs it"
_RULE_NEEDS = re.compile(
    r"\s*(?:the|this|that) (?:rule|alert|draft) (?:needs?|requires?|uses?|depends on)\b"
    r"(?:(?!\band\b)[^,;])*$",
    re.IGNORECASE,
)
_NOW = re.compile(r"\b(?:is|are|can|may|has|have|exceeds?|counts?)\b", re.IGNORECASE)
_MOVED = re.compile(
    r"\b(?:rose|risen|grew|grown|increas\w*|fell|fallen|dropp?\w*|decreas\w*|declin\w*|fewer|lost)\b",
    re.IGNORECASE,
)
_COUNTING = re.compile(
    r"\b(?:counts?|is counted|are counted|be counted|counted (?:once|separately|again|twice)"
    r"|each time|same packets?)\b",
    re.IGNORECASE,
)


def _explains_records(
    reason: _Reason, sentence: str, passage: Passage, evidence: Evidence, aliases: Aliases
) -> bool:
    """Whether a reason only explains the records of BunnyUI, and nothing that the mesh did.

    That is why a value is missing, how something is counted, or that a source had a recorded
    stop at the time at which the records are empty.
    """
    if passage.advice and _RULE_NEEDS.match(reason.reason):
        return True
    if _OUTSIDE.search(reason.reason) or _OUTSIDE.search(reason.effect):
        return False
    if _WITHOUT_VALUE.search(reason.effect):
        return _RECORDING.search(reason.reason) is not None
    if _COUNTED.search(reason.effect) and _COUNTING.search(reason.reason):
        return _NOW.search(reason.effect) is not None and not _MOVED.search(
            reason.effect + reason.reason
        )
    return _is_recorded_stop(reason, sentence, passage, evidence, aliases)


# "The afternoon looks quiet", and "no packets were recorded"
_QUIET_RECORD = re.compile(
    r"\b(?:looks?|looked|appears?|appeared|seems?|seemed)(?: to be)? (?:\w+ )?"
    r"(?:quiet|silent|empty)\b"
    r"|\b(?:records?|series|data|hours?|afternoon|morning|evening|night|day) (?:is|are|was|were) "
    r"(?:\w+ )?(?:quiet|silent|empty|missing)\b"
    r"|\b(?:no|nothing|missing)\b(?:(?!\bmesh\b)[^.;,])*?\b(?:record\w*|observ\w*|receiv\w*|heard"
    r"|seen|counted|values?|data)\b",
    re.IGNORECASE,
)
_STOP = re.compile(
    r"\b(?:stopped collecting|(?:not|n['\u2019]t) collect(?:ing|ed)?|had stopped"
    r"|collection (?:had )?(?:stopped|was stopped)|(?:stop|gap) (?:in|of) (?:the |its )?collection"
    r"|collection (?:stop|gap)|recorded stop)\b",
    re.IGNORECASE,
)
_DAY_PARTS = {"morning": (5, 12), "afternoon": (12, 18), "evening": (17, 24), "night": (0, 6)}


def _is_recorded_stop(
    reason: _Reason, sentence: str, passage: Passage, evidence: Evidence, aliases: Aliases
) -> bool:
    """Whether the records are empty at the time of a cited stop of the same source."""
    if not (_QUIET_RECORD.search(reason.effect) and _STOP.search(reason.reason)):
        return False
    named = {found for name in ALIAS.findall(reason.reason) if (found := aliases.find(name))}
    claimed = _periods(sentence, evidence).claimed
    return any(
        isinstance(item, ChangeEvent)
        and item.kind is ChangeKind.COLLECTION_STOPPED
        and named <= set(_ids(item.subject))
        and (claimed is None or any(_happened(item, each) for each in claimed))
        and _at_named_hours(item, sentence)
        for item in passage.cited.values()
    )


def _at_named_hours(event: ChangeEvent, sentence: str) -> bool:
    """Whether a stop covers the clock times of a sentence, and touches its part of the day."""
    start, end = event.at.astimezone(UTC), (event.until or event.at).astimezone(UTC)
    if end - start >= timedelta(days=1):
        return True
    first = start.hour + start.minute / 60
    last = first + (end - start) / timedelta(hours=1)

    def inside(hour: float) -> bool:
        return first <= hour <= last or first <= hour + 24 <= last

    clocks = [int(hour) + int(minute) / 60 for hour, minute in _CLOCK.findall(sentence)]
    parts = [
        hours
        for name, hours in _DAY_PARTS.items()
        if re.search(rf"\b{name}\b", sentence, re.IGNORECASE)
    ]
    return all(map(inside, clocks)) and all(
        any(first < until + shift and since + shift < last for shift in (0, 24))
        for since, until in parts
    )


_CLOCK = re.compile(r"\b(\d{1,2}):(\d{2})\b")


_WHO = re.compile(
    r"\b(?:(?P<source>Source-\d+|sources?|collection|BunnyUI|connection)"
    r"|Node-\d+|nodes?|links?|mesh|network|Network-\d+|radios?|routers?)\b",
    re.IGNORECASE,
)


# "No count of sent packets exists to measure packet loss" names a quantity, and no event.
_MEASURES = re.compile(
    r"\b(?:measure|calculate|compute|estimate|determine|quantify|work out) (?:the |any )?$",
    re.IGNORECASE,
)
# "BunnyUI did not see Node-1 after it failed" states the failure.
_AFTER_EVENT = re.compile(r"\b(?:after|since) (?:it|they|Node-\d+|the \w+)\b[^,;]*$", re.IGNORECASE)
# "Compare the logs to check for packet loss"
_LOOKS_FOR = re.compile(r"\b(?:check|look|test|search|watch) for (?:\w+ ){0,2}$", re.IGNORECASE)


def _check_outages(passage: Passage) -> Iterator[Problem]:
    stopped = any(
        isinstance(item, ChangeEvent) and item.kind is ChangeKind.COLLECTION_STOPPED
        for item in passage.cited.values()
    )
    for claim in claims(_OUTAGE, passage.text):
        denied = claim.denied and not _AFTER_EVENT.search(claim.scope)
        if denied or (passage.can_suppose and claim.possible):
            continue
        before = claim.sentence[: claim.start]
        if claim.sentence.startswith("packet loss", claim.start) and _MEASURES.search(before):
            continue
        if passage.advice and _LOOKS_FOR.search(claim.sentence[: claim.start]):
            continue
        # A recorded stop is an outage of the source, and of nothing else.
        before = list(_WHO.finditer(claim.sentence[: claim.start]))
        who = before[-1] if before else _WHO.search(claim.sentence, claim.end)
        if not (stopped and who is not None and who["source"]):
            yield passage.problem("absence_is_not_outage")


# Weather

_RAIN = re.compile(r"\brain\w*\b", re.IGNORECASE)
_MM = r"\d(?:\.\d+)?\s?(?:mm|millimet(?:er|re)s?)\b"
# "4 mm of rain"
_AMOUNT_OF_RAIN = re.compile(rf"{_MM}\s+(?:of\s+)?(?:\w+\s+)?rain", re.IGNORECASE)
# "The rain came to 4 mm"
_RAIN_WITH_AMOUNT = re.compile(rf"\brain\w*\b[^.,;]*?{_MM}", re.IGNORECASE)
_FORECAST = re.compile(
    r"\bforecasts?\s+(?:\w+\s+)?(?:call|gave|give|said|say|predict|show|warn|expect|had|has)\w*\b",
    re.IGNORECASE,
)


def _calls_precipitation_rain(passage: Passage) -> bool:
    """Whether a sentence speaks of rain and gives an amount that no word calls precipitation."""

    def written(match: re.Match[str]) -> str:
        item = passage.cited.get(match[1])
        amount = isinstance(item, Fact) and item.metric is Metric.PRECIPITATION
        return "0 mm" if amount and match[2] in {None, "value"} else " "

    # A repeated unit after a placeholder adds nothing.
    text = re.sub(r"(?<=0 mm)\s?mm\b", "", PLACEHOLDER.sub(written, passage.text))
    named = "precipitation" in text.lower()
    for sentence in sentences(text):
        unnamed = "precipitation" not in sentence.lower() and re.search(_MM, sentence) is not None
        if (
            _AMOUNT_OF_RAIN.search(sentence)
            or (unnamed and (not named or _RAIN_WITH_AMOUNT.search(sentence)))
        ) and any(not claim.denied for claim in claims(_RAIN, sentence)):
            return True
    return False


def _check_weather(passage: Passage, evidence: Evidence) -> Iterator[Problem]:
    if _calls_precipitation_rain(passage):
        yield passage.problem("precipitation_is_not_rain")
    weather = [item for item in passage.cited.values() if isinstance(item, Fact | Series)]
    forecast = any(item.basis == "forecast" for item in weather)
    if not forecast and any(not claim.denied for claim in claims(_FORECAST, passage.text)):
        yield passage.problem("wrong_kind")
    mentions = mentions_of(passage, evidence)
    for clause in clauses(passage.text):
        values = [
            (near.start, bases)
            for near in mentions(clause)
            if "observed" not in (bases := {_basis(item) for _, item in near.items})
        ]
        labels = [(match.start(), match[0].lower()) for match in _PRODUCT.finditer(clause)]
        if any(
            product not in bases
            for product, listed in _by_product(labels, values)
            for bases in listed[:1]
        ):
            yield passage.problem("wrong_kind")


_PRODUCT = re.compile(r"\b(?:forecast|reanalysis)", re.IGNORECASE)


def _basis(item: Item) -> str:
    return "observed" if isinstance(item, ChangeEvent) else item.basis


def _by_product(
    labels: Sequence[tuple[int, str]], values: Sequence[tuple[int, set[str]]]
) -> list[tuple[str, list[set[str]]]]:
    if len({product for _, product in labels}) != 1:
        return in_turn(labels, values)
    place, product = labels[0]
    after = [bases for start, bases in values if start > place]
    return [(product, after or [bases for _, bases in values][::-1])]


# Actions

_THING = (
    r"(?:rules?|alerts?|alarms?|notifications?|warnings?|reminders?|automations?|schedules?"
    r"|traceroutes?|messages?|settings?|radios?|requests?|drafts?)"
)
# What a person who reads facts can say about itself. Any other completed verb is an action.
_READING = (
    r"(?:observed|recorded|counted|received|returned|found|checked|looked|compared|used|selected"
    r"|proposed|suggested|prepared|drafted|listed|calculated|collected|based|asked|needed|noticed"
    r"|included|covered|measured|reviewed|limited|stored|heard|logged|excluded|provided|need)"
)
_DONE = (
    rf"(?:(?!{_READING}\b)\w+ed|sent|set|made|put|built|began|begun|ran|run|did|done|wrote|written"
    r"|told|shut|taken|took)"
)
_ACTION = re.compile(
    rf"\bI(?:['\u2019]ve| have| had)? (?:(?:just|now|already|also|successfully) )*"
    rf"(?:{_DONE}|asked)\b"
    r"|\b(?:I(?: will|['\u2019]ll)(?: now)?|BunnyUI will now) (?:notify|warn|tell|alert|watch"
    r"|monitor|message|send|keep|let)\b"
    rf"|\b(?:{_THING}|commands?|repl(?:y|ies))\b[^.;,]{{0,40}}?"
    r"\b(?:is|are|was|were|has been|have been) (?:(?:now|already|successfully) )?"
    r"(?:sent|delivered)\b"
    rf"|\bwe(?:['\u2019]ve| have| had)? (?:(?:just|now|already|also) )*{_DONE}\b[^.;]*?\b{_THING}\b"
    rf"|\bBunnyUI(?: has)? (?:(?:just|now|already|also) )*{_DONE}\b[^.;,]*?\b{_THING}\b"
    r"|\b(?:has|have) been (?:sent|enabled|activated|scheduled|created|configured|turned on)\b"
    rf"|\b{_THING}\b[^.;,]{{0,40}}?\b(?:is|are|was|were|got)"
    r" (?:(?:now|already|successfully) )?(?:active|activated|enabled|running|live|armed|set up"
    r"|turned on|switched on|scheduled|created|on(?=\s*(?:[.,;!]|now\b|$)))(?!-)\b"
    rf"|^(?:Done|(?:Activated|Enabled|Created|Turned on|Scheduled|Sent|Set up)\b[^.;]*\b{_THING})\b"
    r"|\byou(?: will|['\u2019]ll) (?:now )?(?:be|get) (?:warned|notified|alerted|told)\b",
    re.IGNORECASE,
)
# A person can be told to look, or what follows after their own decision.
_BY_PERSON = re.compile(
    r"\b(?:check|confirm|verify|make sure|ensure|see|review|once|after|until|when you|if)\b"
    r"[^;:]*$",
    re.IGNORECASE,
)


_THINGS = re.compile(rf"\b{_THING}\b", re.IGNORECASE)
# What a response rate counts: requests that were sent, and their replies.
_ATTEMPTS = re.compile(r"^(?:requests?|traceroutes?|repl(?:y|ies))\b.*\bsent$", re.IGNORECASE)


def _check_actions(passage: Passage) -> Iterator[Problem]:
    attempts = any(
        isinstance(item, Fact) and item.metric is Metric.RESPONSE_RATE
        for item in passage.cited.values()
    )
    for claim in claims(_ACTION, passage.text):
        if attempts and _ATTEMPTS.search(claim.sentence[claim.start : claim.end]):
            continue
        # "The draft does not confirm that the alert is active": the denial is inside of the match.
        things = list(_THINGS.finditer(claim.sentence, claim.start, claim.end))
        inner = Claim(claim.sentence, things[-1].start(), claim.end) if things else claim
        if not (claim.denied or inner.denied or _BY_PERSON.search(claim.sentence[: claim.start])):
            yield passage.problem("claimed_action")


_MARKUP = re.compile(r"https?:|www\.|<[a-z/!]|\]\(|```|javascript:", re.IGNORECASE)


def has_markup(text: str) -> bool:
    return _MARKUP.search(text) is not None
