"""The only path from the mesh to a model provider: aliases instead of names, or nothing.

Calculated facts leave as numbers, times, and closed labels. Text that a person typed is
searched for every known name and for everything that looks like an identifier. A value with
a known subject becomes an alias, and any other one is removed. The complete result is then
searched once more, and a hit there stops the run.
"""

import re
import unicodedata
from bisect import bisect_right
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Literal

AliasKind = Literal["node", "source", "network", "site"]
ALIAS_WORDS: Mapping[AliasKind, str] = {
    "node": "Node",
    "source": "Source",
    "network": "Network",
    "site": "Site",
}
# Only a Latin letter or a digit continues the word, because other scripts write no space.
_WORD = "A-Za-z0-9_\u00c0-\u024f"
ALIAS = re.compile(rf"(?<![{_WORD}])(?:Node|Source|Network|Site)-[1-9][0-9]{{0,4}}(?![{_WORD}])")
REMOVED = "[removed]"
MAX_ALIASES = 5_000
# The form of every time that BunnyUI writes itself. A text of exactly this form names nothing.
MOMENT = re.compile(r"[0-9]{4}-[01][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]Z")


def word_list(text: str) -> list[str]:
    return text.split()


# Words that name nothing by themselves, even if an owner gave one to a node. A default channel
# has the name of its preset, and a question about a preset must keep it.
PLAIN_WORDS = frozenset(
    word_list(
        """
    a an and are as at be by did do for from had has have how i if in is it its me my no not
    of on or our so than that the their them then there they this to up us was we were what
    when where which who why will with you node nodes link links source sources network mesh
    radio signal snr weather rain wind battery power packet packets day week hour today
    yesterday compare change changes changed show removed unknown

    meshtastic meshcore longfast longslow longmod longturbo mediumslow mediumfast mediumturbo
    shortslow shortfast shortturbo litefast liteslow narrowfast narrowslow tinyfast tinyslow
    """
    )
)
# Every pattern sees ASCII digits only, and its word boundaries also hold beside other scripts.
_COMPASS = "(?-i:[NSEW])"
_DECIMAL = r"[-+]?\d{1,3}(?:[.,]\d+)?"
_MARKS = "'\"\u2032\u2033\u2019\u201d"
_LABEL = "(?:lat|latitude|lon|lng|longitude)(?![a-z])"
# After a latitude, a number before W is a longitude and not a power.
_WEST = r"(?:\W{0,3}\d{1,3}(?:[\s:]\d{1,2})?[.,]\d+\s?'?(?-i:W)(?![a-z]))?"
_IDENTIFIERS = re.compile(
    "|".join(
        (
            r"!\s?[0-9a-f]{8}\b",
            r"\b(?:node|source|network|channel|site)-[0-9a-f-]{8,40}\b",
            r"\b[a-z][a-z0-9+.-]{1,15}://\S+",
            r"(?u:[\w.+-]){1,64}@(?u:[\w-]){1,63}(?:\.(?u:[\w-]){1,63})+",
            r"\b[0-9a-f]{2}(?:[:-][0-9a-f]{2}){5}\b",
            # IPv6: two colons in a row, or at least three groups that end in a colon.
            r"(?<![a-z0-9_])(?=[0-9a-f:]{0,38}::)(?=:{0,2}[0-9a-f])[0-9a-f:]{3,45}"
            r"(?:(?:\.\d{1,3}){3})?(?:%\w+)?",
            # A time such as 06:00:00 before a colon is not one.
            r"\b(?!\d{1,2}:\d\d:\d\d:(?![0-9a-f]))(?:[0-9a-f]{1,4}:){3,7}[0-9a-f]{0,4}"
            r"(?![0-9a-z])",
            r"\b\d{1,3}(?:\.\d{1,3}){3}\b",
            # A host, but not a version such as 2.8.0.beta. Without the limits, the time for a text
            # such as a.a.a.a would grow with the square of its length.
            r"(?<![a-z0-9_])(?!v?\d{1,63}(?:\.\d{1,63}){0,40}\.[a-z]{1,63}\b)"
            r"(?:(?u:[\w-]){1,63}\.){1,40}"
            r"(?:xn--[a-z0-9-]+|(?u:[^\W\d_]){2,63})(?![a-z0-9_])",
            # Positions with a label, a degree sign, a compass letter, or a plus code.
            rf"(?<![a-z]){_LABEL}[\W_]{{0,6}}(?:(?:is|of|at)\s)?{_DECIMAL}"
            rf"(?:[\s,;/:]{{1,3}}{_DECIMAL}){{0,3}}",
            r"\blong(?![a-z])[\W_]{0,6}\d{1,3}[.,]\d{2,}",
            # The label after a number can also belong to the next number, so it is only seen.
            rf"\d{{1,3}}[.,](?:\d+(?=[\s(]{{0,2}}{_LABEL})|\d{{3,}}(?=[\s(]{{0,2}}long\b))",
            rf"[-+]?\d{{1,3}}(?:[.,]\d+)?\s?\u00b0(?!\s?[CFK]\b)"
            rf"(?:[\d.,{_MARKS}]|\s(?=[\d{_MARKS}]))*(?:\s?{_COMPASS}\b)?",
            rf"\d{{1,3}}\s?o\s?\d{{1,2}}(?:[.,]\d+)?\s?[{_MARKS}][\d.,\s{_MARKS}]*{_COMPASS}?",
            r"\b\d{1,3}(?:[.,]\d+)?\s?deg(?:rees?)?\.?\s(?:\d[\d.,]*\s?m[a-z]*\s)?"
            rf"(?:\d[\d.,]*\s?s[a-z]*\s)?(?:north|south|east|west|{_COMPASS})\b",
            r"\b\d{1,3}[.,]\d{2,}\s(?:north|south|east|west)\b",
            rf"(?<![a-z]){_COMPASS}\s?\d{{1,3}}[.,]\d{{2,}}",
            rf"(?<![a-z]){_COMPASS}\s?\d{{1,3}}[\s:]\s?\d{{1,2}}"
            r"(?:[.,]\d+|[\s:]\d{1,2}(?:[.,]\d+)?)",
            rf"\b\d{{1,3}}[\s:]\d{{1,2}}[.,]\d+\s?'?(?-i:[NSE])(?![a-z]){_WEST}",
            rf"\b\d{{1,3}}[\s:]\d{{1,2}}(?:[.,]\d{{2,}}|[\s:]\d{{1,2}}(?:[.,]\d+)?)"
            rf"\s?'?{_COMPASS}(?![a-z])",
            # A number before W is more often a power, so W needs the digits of a position.
            rf"(?<!\d)\d{{1,3}}[.,]\d{{2,}}\s?(?-i:[NSE])(?![a-z]){_WEST}",
            r"(?<!\d)\d{1,3}[.,]\d{3,}\s?(?-i:W)(?![a-z])",
            r"(?<![a-z0-9])(?=[0-9+]{0,9}[cfghjmpqrvwx])[2-9cfghjmpqrvwx0]{4,8}\+"
            r"(?:[2-9cfghjmpqrvwx]{2,4})?(?![a-z0-9])",
            r"(?<![a-z0-9+/])[a-z0-9+/_-]{22,}={0,2}",
            r"\b(?:0x[0-9a-f]{4,}|[0-9a-f]{8,})\b",
            r"\b\d{7,}\b",
        )
    ),
    re.IGNORECASE | re.ASCII,
)
# A number of a list can follow a comma. With a decimal comma, it would be a part of a number.
_FREE = r"(?<!\d)(?<!\d\.)"
_FREE_COMMA = r"(?<!\d)(?<!\d[.,])"
# What can stand between two numbers with three decimals. Two bars in a row are a masked alias.
_BETWEEN = (
    r"(?:[^\w.|]|\|(?!\|)|(?:and|by|x|north|south|east|west)(?![a-z])|deg(?:rees?)?\.?(?![a-z])"
    rf"|{_COMPASS}(?![a-z])){{1,8}}"
)
# The second number is only seen, because it can be the first number of the next pair.
_PAIRS = re.compile(
    "|".join(
        rf"{free}([-+]?\d{{1,3}}{first})(?!\d)(?={between}([-+]?\d{{1,3}}{second})(?!\d))"
        for free, first, between, second in (
            (_FREE, r"\.\d{2,}", r"\s?(?-i:[NS])?\s?[,;/|\u3001 ]\s?", r"\.\d{2,}"),
            (_FREE, r"\.\d{3,}", _BETWEEN, r"\.\d{3,}"),
            # A decimal comma, but not a list or thousands, such as 1,234 5,678.
            (_FREE_COMMA, r",\d{4,}", r"\s?[;/ ]\s?", r",\d{2,}"),
            (_FREE_COMMA, r",\d{2,}", r"\s?[;/ ]\s?(?=[-+])", r",\d{2,}"),
        )
    ),
    re.IGNORECASE | re.ASCII,
)
_DEGREES = re.compile(
    rf"(?:{_FREE}[-+]?(?=\d{{1,3}}\.)|{_FREE_COMMA}[-+]?(?=\d{{1,3}},))"
    r"(\d{1,3}(?:\.\d{4,}|,(?!(?:19|20)\d\d\b)\d{4,}))",
    re.ASCII,
)
_MONTH = re.compile(r"(?:0?[1-9]|1[0-2])\.(?:19|20)\d\d")
_UNIT = re.compile(
    r"\s?(?:dBm?|[kMG]?Hz|m?V|%|\u00b0?[CF]|hPa|mm|km|hours?|minutes?|seconds?|USD)(?![a-z])"
)
# A number of only digits inside one of these belongs to a date, a time, or a larger number.
_ORDINARY = re.compile(
    r"(?<!\d)(?:\d{4}-\d\d-\d\d(?:T\d\d:\d\d(?::\d\d)?Z?)?|\d{1,2}([./])\d{1,2}\1\d{2,4}|"
    r"\d{4}([./])\d{1,2}\2\d{1,2}|\d{1,2}:\d\d(?::\d\d)?|\d+(?:\.\d+){1,2}|\d+(?:,\d+)+)",
    re.ASCII,
)
_SEPARATORS = frozenset(" -_.\u2010\u2011\u2012\u2013\u2014\u2015\u2212")
# People write no spaces between words in these scripts, or attach particles to a name.
_UNSPACED = re.compile(
    "[\u0e00-\u109f\u1100-\u11ff\u1780-\u17ff\u3005-\u30ff\u3130-\u318f\u31f0-\u31ff"
    "\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U0003ffff]"
)


class OutboundRefused(RuntimeError):
    """Something that must not leave is still present. The message never repeats it."""

    def __init__(self, code: str = "outbound_filter_refused") -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class KnownName:
    """A name or an identifier of something in this installation.

    Without a kind, the name has no alias, and it is removed instead. Examples are a channel
    or a broker host.
    """

    name: str
    kind: AliasKind | None = None
    id: str = ""


@dataclass
class Aliases:
    """The aliases of one thread. They never change, so a later question means the same."""

    given: dict[tuple[AliasKind, str], str] = field(
        default_factory=dict[tuple[AliasKind, str], str]
    )

    def of(self, kind: AliasKind, id: str) -> str:
        key = (kind, id)
        if key not in self.given:
            if len(self.given) >= MAX_ALIASES:
                raise OutboundRefused("too_many_names")
            count = sum(1 for known, _ in self.given if known == kind)
            self.given[key] = f"{ALIAS_WORDS[kind]}-{count + 1}"
        return self.given[key]

    def find(self, alias: str) -> tuple[AliasKind, str] | None:
        return next((key for key, value in self.given.items() if value == alias), None)


@dataclass(frozen=True)
class Filtered:
    text: str
    # How many values were removed because they have no alias.
    removed: int


def plain(text: str) -> str:
    """Give each character one form, and drop hidden ones, so that they cannot break a match.

    This joins forms such as full-width letters. Letters of different scripts that only look
    alike, such as a Latin and a Cyrillic "a", stay different.
    """
    if text.isascii() and text.isprintable():
        return " ".join(text.split())
    normal = unicodedata.normalize("NFKC", text)
    kept = (
        " " if unicodedata.category(character) in {"Cc", "Zl", "Zp"} else character
        for character in normal
        if unicodedata.category(character) not in {"Cf", "Co", "Cs", "Cn"}
    )
    return " ".join("".join(kept).split())


type Hit = tuple[int, int, KnownName]


@dataclass(frozen=True, slots=True)
class _Spelling:
    """One name without its separators, and where it had them."""

    item: KnownName
    folded: str
    cased: str
    gaps: frozenset[int]
    # Without its separators, this name would be an ordinary word.
    exact: bool


class _Letters:
    """A text without separators, and the place of each letter in the original text."""

    __slots__ = ("cased", "folded", "gaps", "places", "text")

    def __init__(self, text: str) -> None:
        self.text = text
        folded: list[str] = []
        cased: list[str] = []
        self.places: list[int] = []
        self.gaps: set[int] = set()
        if text.isascii() and text.isalnum():
            # Most names are IDs, so this saves most of the time of a large catalog.
            self.folded, self.cased = text.lower(), text
            self.places.extend(range(len(text)))
            return
        gap = False
        for index, character in enumerate(text):
            if character in _SEPARATORS:
                gap = True
                continue
            if _ignored(text, index):
                continue
            if gap and folded:
                if folded[-1].isdecimal() and character.isdecimal():
                    # Without a separator, 7.25 would be the name 725.
                    folded.append(".")
                    cased.append(".")
                    self.places.append(index - 1)
                else:
                    self.gaps.add(len(folded))
            gap = False
            if character in "\u2018\u2019":
                character = "'"
            for part in character.casefold():
                folded.append(part)
                cased.append(character)
                self.places.append(index)
        self.folded, self.cased = "".join(folded), "".join(cased)

    def bounded(self, place: int) -> bool:
        """Can a name start or end here? A name inside a longer word is not that name."""
        if place in {0, len(self.folded)} or place in self.gaps:
            return True
        return not (_joins(self.folded[place - 1]) and _joins(self.folded[place]))

    def span(self, start: int, end: int) -> tuple[int, int]:
        last = self.places[end - 1] + 1
        while last < len(self.text) and _ignored(self.text, last):
            last += 1
        return self.places[start], last


def _ignored(text: str, index: int) -> bool:
    """Variation selectors and skin tones only change how the character before them looks."""
    character = text[index]
    if character < "\ufe00":
        return False
    if character <= "\ufe0f" or "\U000e0100" <= character <= "\U000e01ef":
        return True
    return (
        "\U0001f3fb" <= character <= "\U0001f3ff"
        and index > 0
        and unicodedata.category(text[index - 1]) in {"So", "Mn"}
    )


def _joins(character: str) -> bool:
    return character.isalnum() and _UNSPACED.match(character) is None


class Catalog:
    """Every name that this installation knows, prepared for one search.

    A separator inside a name is optional in the text, and one kind stands for each other.
    """

    def __init__(self, names: Iterable[KnownName]) -> None:
        self._names: dict[str, list[_Spelling]] = {}
        # The lengths of the names that start with these characters.
        self._lengths: dict[str, set[int]] = {}
        # Names such as 12-34 have no letter, so only their exact form is a name.
        self._literal: dict[str, KnownName] = {}
        # A shorter form comes last, so that the same words as a complete name are that name.
        shorter: list[tuple[KnownName, str]] = []
        for item in names:
            name = plain(item.name)
            self._add(item, name)
            words = _words(name)
            if words != name:
                shorter.append((item, words))
        for item, words in shorter:
            self._add(item, words)

    def _add(self, item: KnownName, name: str) -> None:
        folded = name.casefold()
        if folded in PLAIN_WORDS:
            return
        worded = any(_names_something(character) for character in name)
        if not worded:
            if not any(character.isalnum() for character in name):
                # Punctuation alone would match in every sentence.
                return
            if not folded.isalnum():
                present = self._literal.get(folded)
                if present is None or present.kind is None:
                    self._literal[folded] = item
                return
        letters = _Letters(name)
        key = letters.folded
        spelling = _Spelling(
            item, folded, letters.cased, frozenset(letters.gaps), key in PLAIN_WORDS
        )
        spellings = self._names.setdefault(key, [])
        for index, present in enumerate(spellings):
            same = present.cased == spelling.cased if len(key) <= 2 else present.folded == folded
            if same and present.gaps == spelling.gaps:
                if present.item.kind is None and item.kind is not None:
                    spellings[index] = spelling
                return
        spellings.append(spelling)
        self._lengths.setdefault(key[:3], set()).add(len(key))

    def spans(self, text: str) -> Iterator[Hit]:
        """Find each whole occurrence of a name, in every usual spelling."""
        letters = _Letters(text)
        folded, total = letters.folded, len(letters.folded)
        ordinary = [match.span() for match in _ORDINARY.finditer(text)]
        for start in range(total):
            lengths = [
                length
                for size in (1, 2, 3)
                if start + size <= total
                for length in self._lengths.get(folded[start : start + size], ())
            ]
            if not lengths or not letters.bounded(start):
                continue
            for length in lengths:
                end = start + length
                if end > total or not letters.bounded(end):
                    continue
                item = self._named(letters, start, end)
                if item is None:
                    continue
                span = letters.span(start, end)
                if not (folded[start:end].isdecimal() and _part(span, ordinary)):
                    yield *span, item
        if self._literal:
            yield from self._exact(text)

    def _named(self, letters: _Letters, start: int, end: int) -> KnownName | None:
        spellings = self._names.get(letters.folded[start:end])
        if spellings is None:
            return None
        gaps = frozenset(place - start for place in range(start + 1, end) if place in letters.gaps)
        fitting = [
            spelling
            for spelling in spellings
            if (gaps == spelling.gaps if spelling.exact else gaps <= spelling.gaps)
            # One or two letters are only a name in their exact form. "ok" is not the node "OK".
            and (end - start > 2 or letters.cased[start:end] == spelling.cased)
        ]
        if len(fitting) > 1:
            first, last = letters.span(start, end)
            typed = letters.text[first:last].casefold()
            fitting.sort(key=lambda spelling: spelling.folded != typed)
        return fitting[0].item if fitting else None

    def _exact(self, text: str) -> Iterator[Hit]:
        for name, item in self._literal.items():
            start = text.find(name)
            while start >= 0:
                end = start + len(name)
                around = text[start - 1 : start] + name[0], name[-1] + text[end : end + 1]
                if not any(len(pair) == 2 and all(map(_joins, pair)) for pair in around):
                    yield start, end, item
                start = text.find(name, start + 1)


def _names_something(character: str) -> bool:
    """A letter or a symbol such as an emoji can name something without anything else."""
    return character.isalpha() or (
        character > "\u007f" and unicodedata.category(character).startswith("S")
    )


def _words(name: str) -> str:
    """The form that people type for a name with an emoji, parentheses, or an apostrophe.

    A form that is too short to name something is the name itself.
    """
    if name.isalnum():
        return name
    kept = "".join(
        character
        if character.isalnum()
        or character in _SEPARATORS
        or unicodedata.category(character).startswith("M")
        else ""
        if character in "'\u2018\u2019"
        else " "
        for character in name
    )
    letters = sum(character.isalpha() for character in kept)
    enough = letters >= 3 or (letters == 2 and _UNSPACED.search(kept) is not None)
    return " ".join(kept.split()) if enough else name


def _part(span: tuple[int, int], longer: list[tuple[int, int]]) -> bool:
    """Is this only a part of one of these sorted places?"""
    index = bisect_right(longer, span[0], key=lambda place: place[0]) - 1
    return index >= 0 and span[1] <= longer[index][1] and span != longer[index]


def _identifiers(text: str) -> Iterator[tuple[int, int]]:
    """Find what looks like an ID, an address, a key, or a position."""
    if not text.isascii():
        # One digit replaces one digit, so each place stays the same.
        text = "".join(
            str(unicodedata.decimal(character)) if character.isdecimal() else character
            for character in text
        )
    for match in _IDENTIFIERS.finditer(text):
        yield match.span()
    for match in _PAIRS.finditer(text):
        groups = [index for index, group in enumerate(match.groups(), 1) if group is not None]
        first, second = (abs(float(match[index].replace(",", "."))) for index in groups)
        end = match.end(groups[1])
        if max(first, second) <= 180 and min(first, second) <= 90 and not _UNIT.match(text, end):
            yield match.start(), end
    for match in _DEGREES.finditer(text):
        if (
            float(match.group(1).replace(",", ".")) <= 180
            and _MONTH.fullmatch(match.group(1)) is None
            and not _UNIT.match(text, match.end())
        ):
            yield match.span()


def _hits(text: str, catalog: Catalog, known: Collection[str], *, typed: bool) -> list[Hit]:
    """Find everything that must not leave. Both searches use this, so that they agree.

    An alias of this thread stays, unless a longer name contains it. In typed text, a name that
    looks exactly like an alias is the name.
    """
    names = list(catalog.spans(text))
    listed = [(match.span(), match.group()) for match in ALIAS.finditer(text)]
    kept: list[tuple[int, int]] = []
    unknown: list[Hit] = []
    for span, alias in listed:
        near = [hit for hit in names if hit[0] < span[1] and span[0] < hit[1]]
        if any(hit[0] < span[0] or hit[1] > span[1] for hit in near):
            continue
        if typed and any(hit[:2] == span and hit[2].kind is not None for hit in near):
            continue
        if alias in known:
            kept.append(span)
        else:
            unknown.append((*span, KnownName(alias)))
    kept.extend(match.span() for match in re.finditer(re.escape(REMOVED), text))
    masked = text
    for start, end in kept:
        masked = masked[:start] + "|" * (end - start) + masked[end:]
    return [
        *(hit for hit in names if not any(s <= hit[0] and hit[1] <= e for s, e in kept)),
        *unknown,
        *((start, end, KnownName(text[start:end])) for start, end in _identifiers(masked)),
    ]


def filter_text(
    text: str, catalog: Catalog, aliases: Aliases, *, typed: bool, new_aliases: bool = True
) -> Filtered:
    """Replace every known name with its alias, and remove every other identifier.

    Only a person types names. In an earlier question or in the text of a model, an alias of this
    thread stays an alias, also when a node has the same name.
    """
    source, removed = plain(text), 0
    if MOMENT.fullmatch(source):
        return Filtered(source, 0)
    # What remains beside a removed value can look like an identifier of its own.
    for turn in range(4):
        found = _hits(source, catalog, frozenset(aliases.given.values()), typed=typed and turn == 0)
        if not found:
            break
        source, count = _replace(source, found, aliases, new_aliases=new_aliases)
        removed += count
    return Filtered(source, removed)


def _replace(
    source: str, found: list[Hit], aliases: Aliases, *, new_aliases: bool
) -> tuple[str, int]:
    parts: list[str] = []
    position = removed = 0
    # The longest match at a place wins, and a known subject wins over an unknown one.
    for start, end, item in sorted(
        found, key=lambda entry: (entry[0], -entry[1], entry[2].kind is None)
    ):
        if end <= position:
            continue
        if start < position:
            # The rest of an overlapping match must not remain either.
            position = end
            continue
        parts.append(source[position:start])
        if item.kind is None or (not new_aliases and (item.kind, item.id) not in aliases.given):
            parts.append(REMOVED)
            removed += 1
        else:
            # Beside a script without spaces, a letter or a digit could extend the alias.
            before = " " if re.match(f"[{_WORD}]", source[start - 1 : start]) else ""
            after = " " if re.match(f"[{_WORD}]", source[end : end + 1]) else ""
            parts.append(before + aliases.of(item.kind, item.id) + after)
        position = end
    parts.append(source[position:])
    return plain("".join(parts)), removed


def require_clean(texts: Iterable[str], catalog: Catalog, aliases: Aliases) -> None:
    """Search what is about to leave once more. One remaining name or identifier stops it."""
    known = frozenset(aliases.given.values())
    for text in texts:
        if text in known or MOMENT.fullmatch(text):
            continue
        if plain(text) != text or _hits(text, catalog, known, typed=False):
            raise OutboundRefused
