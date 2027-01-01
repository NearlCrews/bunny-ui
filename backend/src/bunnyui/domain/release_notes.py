"""Read the notes of a release, which come from outside, into plain data.

The result holds only text and checked links, so no page has to trust any markup. What this
reader does not know, such as HTML or a table, stays visible as the text that it is. Each
function reads its input once, because a long line must not take long.
"""

import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

MAX_NOTES = 64 * 1024
MAX_BLOCKS = 300
MAX_LINK = 500


class BlockKind(StrEnum):
    HEADING = "heading"
    ITEM = "item"
    PARAGRAPH = "paragraph"
    CODE = "code"


@dataclass(frozen=True)
class Span:
    text: str
    strong: bool = False
    code: bool = False
    # An https address, or nothing.
    href: str | None = None


@dataclass(frozen=True)
class Block:
    kind: BlockKind
    spans: tuple[Span, ...]


@dataclass(frozen=True)
class Notes:
    blocks: tuple[Block, ...] = ()
    # The release has more text than this.
    cut: bool = False


def read_notes(text: str) -> Notes:
    """Read at most `MAX_NOTES` characters and `MAX_BLOCKS` blocks."""
    visible = _visible(text[:MAX_NOTES])
    blocks: list[Block] = []
    for kind, content in _blocks(visible):
        spans = (Span(content, code=True),) if kind is BlockKind.CODE else tuple(_spans(content))
        if not any(span.text.strip() for span in spans):
            continue
        if len(blocks) == MAX_BLOCKS:
            return Notes(tuple(blocks), cut=True)
        blocks.append(Block(kind, spans))
    return Notes(tuple(blocks), cut=len(text) > MAX_NOTES)


def _visible(text: str) -> str:
    """Remove what has no form of its own, such as a mark that reverses the text after it."""
    kept: list[str] = []
    for character in text.replace("\r\n", "\n").replace("\t", "    "):
        # The joiner makes one emoji of several.
        if character not in "\n\u200d" and unicodedata.category(character) in _INVISIBLE:
            continue
        kept.append(character)
    return "".join(kept)


_INVISIBLE = {"Cc", "Cf", "Cs", "Zl", "Zp"}


def _blocks(text: str) -> Iterator[tuple[BlockKind, str]]:
    kind, lines = BlockKind.PARAGRAPH, list[str]()

    def finished() -> Iterator[tuple[BlockKind, str]]:
        if lines:
            separator = "\n" if kind is BlockKind.CODE else " "
            yield kind, separator.join(lines)
            lines.clear()

    for line in text.split("\n"):
        plain = line.strip()
        if plain.startswith("```"):
            ended = kind is BlockKind.CODE
            yield from finished()
            kind = BlockKind.PARAGRAPH if ended else BlockKind.CODE
        elif kind is BlockKind.CODE:
            lines.append(line.rstrip())
        elif not plain:
            yield from finished()
            kind = BlockKind.PARAGRAPH
        elif plain.startswith(("- ", "* ", "+ ")):
            yield from finished()
            kind = BlockKind.ITEM
            lines.append(plain[2:].strip())
        elif (title := _title(plain)) is not None:
            yield from finished()
            yield BlockKind.HEADING, title
            kind = BlockKind.PARAGRAPH
        else:
            lines.append(plain)
    yield from finished()


def _title(line: str) -> str | None:
    marks = len(line) - len(line.lstrip("#"))
    return line[marks:].strip() if 1 <= marks <= 6 and line[marks : marks + 1] == " " else None


class _Marks:
    """Find the next mark from a place that only moves forward, and look at no part twice."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._next: dict[str, int] = {}

    def after(self, mark: str, start: int) -> int:
        """Return the place of the mark, or the length of the text."""
        found = self._next.get(mark, -1)
        if found < start:
            found = self._text.find(mark, start)
            found = len(self._text) if found < 0 else found
            self._next[mark] = found
        return found


def _spans(text: str, *, strong: bool = False) -> Iterator[Span]:
    marks, end = _Marks(text), len(text)
    begin = position = 0
    while position < end:
        found = _marked(text, marks, position, strong=strong)
        if found is None:
            position += 1
            continue
        spans, following = found
        if begin < position:
            yield Span(text[begin:position], strong)
        yield from spans
        begin = position = following
    if begin < end:
        yield Span(text[begin:], strong)


def _marked(
    text: str, marks: _Marks, position: int, *, strong: bool
) -> tuple[tuple[Span, ...], int] | None:
    """Read the marked text that begins here, and say where the text after it begins."""
    character = text[position]
    if character == "`":
        end = marks.after("`", position + 1)
        if position + 1 < end < len(text):
            return (Span(text[position + 1 : end], strong, code=True),), end + 1
    elif character == "*" and not strong and text.startswith("**", position):
        end = marks.after("**", position + 2)
        if position + 2 < end < len(text):
            return tuple(_spans(text[position + 2 : end], strong=True)), end + 2
    elif character == "[" or (character == "!" and text.startswith("[", position + 1)):
        return _link(text, marks, position, strong=strong)
    return None


def _link(
    text: str, marks: _Marks, position: int, *, strong: bool
) -> tuple[tuple[Span, ...], int] | None:
    image = text[position] == "!"
    label = position + (2 if image else 1)
    middle = marks.after("](", label)
    # A label with another bracket in it is no link here.
    if middle >= len(text) or marks.after("[", label) < middle:
        return None
    end = marks.after(")", middle + 2)
    if end >= len(text):
        return None
    words = text[label:middle]
    if image:
        # Its description stands for it, because the page loads nothing from outside.
        return (Span(words, strong),), end + 1
    href = _address(text[middle + 2 : end])
    if href is None:
        return None
    return tuple(
        Span(span.text, span.strong, span.code, href)
        for span in _spans(words.replace("[", ""), strong=strong)
    ), end + 1


def _address(value: str) -> str | None:
    """Accept one https address without a user name. Everything else stays text."""
    address = value.strip()
    if (
        not address.startswith("https://")
        or len(address) > MAX_LINK
        or not address.isascii()
        or not address.isprintable()
        or any(character in address for character in ' "<>\\')
    ):
        return None
    try:
        parts = urlsplit(address)
        named = parts.hostname is not None and parts.username is None and parts.password is None
        _ = parts.port
    except ValueError:
        return None
    return address if named else None
