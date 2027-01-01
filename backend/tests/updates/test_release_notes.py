"""The notes of a release become plain data, whatever they contain."""

import json
from pathlib import Path
from time import monotonic

import pytest
from bunnyui.domain.release_notes import (
    MAX_BLOCKS,
    MAX_LINK,
    MAX_NOTES,
    BlockKind,
    Notes,
    Span,
    read_notes,
)

# The public releases of January 1, 2027, with their notes as GitHub returned them.
PUBLISHED = json.loads((Path(__file__).parent / "releases.json").read_text())


def forms(text: str) -> list[tuple[BlockKind, str]]:
    return [
        (block.kind, "".join(span.text for span in block.spans))
        for block in read_notes(text).blocks
    ]


def spans(text: str) -> tuple[Span, ...]:
    (block,) = read_notes(text).blocks
    return block.spans


@pytest.mark.parametrize("entry", PUBLISHED, ids=lambda entry: entry["tag_name"])
def test_the_published_notes_need_no_more_than_this(entry: dict[str, str]) -> None:
    notes = read_notes(entry["body"])
    assert notes.blocks and not notes.cut
    for block in notes.blocks:
        shown = "".join(span.text for span in block.spans)
        if block.kind is not BlockKind.CODE:
            assert not any(mark in shown for mark in ("**", "](", "`", "##")), shown
            assert not shown.startswith(("- ", "#"))


def test_the_forms_of_a_block() -> None:
    assert forms(
        "## What is new\r\n\r\nFirst line\nsecond line\n\n- One\n  more of one\n* Two\n"
        "### End ###\n```text\n  a **b**\n\n# c\n```\nAfter"
    ) == [
        (BlockKind.HEADING, "What is new"),
        (BlockKind.PARAGRAPH, "First line second line"),
        (BlockKind.ITEM, "One more of one"),
        (BlockKind.ITEM, "Two"),
        (BlockKind.HEADING, "End ###"),
        (BlockKind.CODE, "  a **b**\n\n# c"),
        (BlockKind.PARAGRAPH, "After"),
    ]


def test_the_forms_inside_a_line() -> None:
    link = "https://example.org/a?b=1#c"
    assert spans(f"Use **bold `x`**, `**raw**`, and [the **page**]({link}).") == (
        Span("Use "),
        Span("bold ", strong=True),
        Span("x", strong=True, code=True),
        Span(", "),
        Span("**raw**", code=True),
        Span(", and "),
        Span("the ", href=link),
        Span("page", strong=True, href=link),
        Span("."),
    )


@pytest.mark.parametrize(
    "text",
    [
        "<script>alert(1)</script>",
        '<img src=x onerror="alert(1)">',
        "<!-- hidden -->",
        "| a | b |",
        "**open",
        "`open",
        "[open](https://example.org",
        "[x](javascript:alert(1))".replace("(1)", ""),
        "[x](JavaScript:alert)",
        "[x](data:text/html,hello)",
        "[x](http://example.org)",
        "[x](//example.org)",
        "[x](/api/v1/session)",
        "[x](https://)",
        "[x](https://name@example.org)",
        "[x](https://name:word@example.org)",
        "[x](https://example.org:port)",
        "[x](https://[bad)",
        "[x](https://ex\u00e4mple.org)",
        "[x](https://example.org\\@other.example)",
        '[x](https://example.org "title")',
        "[x](https://example.org/" + "a" * MAX_LINK + ")",
        "a * b ** c",
        "****",
        "``",
    ],
)
def test_what_is_not_known_or_not_safe_stays_text(text: str) -> None:
    assert spans(text) == (Span(text),)


def test_an_image_loads_nothing() -> None:
    assert spans("See ![the map](https://example.org/a.png) here") == (
        Span("See "),
        Span("the map"),
        Span(" here"),
    )


def test_marks_without_a_form_of_their_own_are_removed() -> None:
    hidden = "a\u202eb\u200bc\x00d\x1b[31me\u2028f\ufeffg\udc80h\ti"
    assert spans(hidden) == (Span("abcd[31mefgh    i"),)
    family = "\U0001f469\u200d\U0001f467"
    assert spans(family) == (Span(family),)


def test_long_notes_are_cut() -> None:
    notes = read_notes("- x\n" * (MAX_BLOCKS + 1))
    assert notes.cut and len(notes.blocks) == MAX_BLOCKS
    notes = read_notes("x" * (MAX_NOTES + 1))
    assert notes.cut and len(notes.blocks[0].spans[0].text) == MAX_NOTES
    assert not read_notes("x" * MAX_NOTES).cut
    assert read_notes("") == read_notes(" \n\n\u200b\n```\n\n```\n") == Notes((), cut=False)


@pytest.mark.parametrize(
    "part",
    [
        "*",
        "**",
        "`",
        "[",
        "![",
        "[a](",
        "](",
        "[a](https://b",
        "**[`",
        "```\n",
        "# ",
        "\u202e",
        "a ",
    ],
)
def test_no_input_takes_long(part: str) -> None:
    text = (part * MAX_NOTES)[: MAX_NOTES - 1] + ")"
    started = monotonic()
    read_notes(text)
    # It takes a few hundredths of a second. Reading the rest again for each mark takes minutes.
    assert monotonic() - started < 2
