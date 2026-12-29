"""Nothing that names or locates something here leaves, however a person writes it."""

import ast
import re
from pathlib import Path
from time import process_time

import pytest
from bunnyui.domain.outbound import (
    REMOVED,
    Aliases,
    Catalog,
    KnownName,
    OutboundRefused,
    filter_text,
    require_clean,
)

INTERNAL = "node-" + "ab" * 16
CATALOG = Catalog(
    (
        KnownName("Ridge Top", "node", "ridge"),
        KnownName("RT", "node", "ridge"),
        KnownName("!12345678", "node", "ridge"),
        KnownName("305419896", "node", "ridge"),
        KnownName(INTERNAL, "node", "ridge"),
        KnownName("Ridge", "node", "other"),
        KnownName("Straße", "node", "street"),
        KnownName("🐰", "node", "rabbit"),
        KnownName("Node-7", "node", "seven"),
        KnownName("Node", "node", "plain"),
        KnownName("Roof radio", "source", "roof"),
        KnownName("PrivateChannel"),
    )
)


def filtered(text: str, catalog: Catalog = CATALOG, aliases: Aliases | None = None) -> str:
    aliases = aliases or Aliases()
    result = filter_text(text, catalog, aliases, typed=True)
    require_clean([result.text], catalog, aliases)
    return result.text


def named(*names: str) -> Catalog:
    return Catalog(KnownName(name, "node", name) for name in names)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Why did ridge  top lose RIDGE?", "Why did Node-1 lose Node-2?"),
        ("Is RT better? rt is a word", "Is Node-1 better? rt is a word"),
        ("STRASSE and straße", "Node-1 and Node-1"),
        ("Ri\u200bdge and \uff32idge", "Node-1 and Node-1"),
        ("!12345678, 305419896, and " + INTERNAL, "Node-1, Node-1, and Node-1"),
        ("🐰 to Roof Radio", "Node-1 to Source-1"),
        # A real name that looks like an alias is a name, and an unknown alias means nothing.
        ("Node-7 and Node-9", f"Node-1 and {REMOVED}"),
        ("Ridges and bridge", "Ridges and bridge"),
        ("Did the node change?", "Did the node change?"),
        ("Key of PrivateChannel", f"Key of {REMOVED}"),
        ("SNR -7.25 dB from 14:00 to 15:30", "SNR -7.25 dB from 14:00 to 15:30"),
    ],
)
def test_names_become_aliases(text: str, expected: str) -> None:
    assert filtered(text) == expected


@pytest.mark.parametrize(
    "secret",
    [
        "!deadbeef",
        "4275878552",
        "0xdeadbeef",
        "deadbeef",
        "node-" + "cd" * 16,
        "40.7128, -74.0060",
        "40.71283",
        "40°42'46\"N",
        "someone@example.org",
        "https://example.org/a?b=c",
        "mesh.example.com",
        "192.0.2.10",
        "2001:db8:0:0:1:2:3:4",
        "aa:bb:cc:dd:ee:ff",
        "AQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE=",
        "ab" * 32,
        "sk-or-v1-" + "0a" * 32,
        "fd7a:115c:a1e0::5b01:2a3c",
        "fe80::1",
        "::ffff:192.0.2.1",
        "mqtt.example.de",
        "nas.fritz.box",
        "münchen.example",
        "40.71, -74.01",
        "-74.006, 40.712",
        "40.712-74.006",
        "40,7128 -74,0060",
        "40,71 -74,01",
        "40.7128N",
        "40.712N 74.006W",
        "N 40.712",
        "N40 42.766 W074 00.360",
        "40 42.766N 074 00.360W",
        "40 42 46 N",
        "40.71°N",
        "40º42'46\"N",
        "40 degrees 42 minutes north",
        "lat 40.712 lon -74.006",
        "latitude: 40, longitude: -74",
        "lat/lon 40.712/-74.006",
        "long -74.006",
        "87G8Q23G+GF",
        "Q23G+GF",
        "52.5200,13.4050",
        "52.52,13.40",
        "lat,52.5200,lon,13.4050",
        "lat. 52.520, lon. 13.405",
        "lat | 52.520 | lon | 13.405",
        "52.520 latitude, 13.405 longitude",
        "52.520 (lat), 13.405 (lon)",
        "52.520 lat 13.405 lon",
        "52.520 and 13.405",
        "52.520 | 13.405",
        "52.520 - 13.405",
        "52.520 degrees, 13.405 degrees",
        "52.520 north and 13.405 east",
        "52 31.2 N, 13 24.3 E",
        "52 31.2 N, 13 24.3 W",
        "52.520N13.405E",
        "N52.520E13.405",
        "52.52N, 13.40W",
    ],
)
def test_identifiers_without_a_known_subject_are_removed(secret: str) -> None:
    # After a digit and a comma, a decimal comma is the same as a part of a list.
    listed = f"7;{secret}" if re.match(r"\d+,", secret) else f"7,{secret}"
    for text in (
        secret,
        f"What about {secret}?",
        f"({secret})",
        f"ip:{secret}: why",
        f"は{secret}の",
        f"Ridge,{secret}",
        listed,
    ):
        found = filtered(text)
        assert secret not in found
        assert REMOVED in found
        # No recognizable part of it stays either.
        kept = found.replace(REMOVED, " ")
        parts = ("40", "74", "52", "13", "Q23G", "example", "fritz", "::")
        assert not any(part in kept for part in parts)


@pytest.mark.parametrize("first", ["245.50", "906.875", "433.1750", "12.50"])
def test_a_number_before_a_position_does_not_hide_it(first: str) -> None:
    for text in (f"{first}, 52.520, 13.405", f"{first} 52.52 13.40", f"{first},52.520,13.405"):
        found = filtered(text)
        assert "52.52" not in found and "13.40" not in found


@pytest.mark.parametrize(
    "text",
    [
        "14:00:30 on 2026-12-25, 25.12.2026, 12/25/2026, and Dec 25,2026",
        "2026-12-25T06:00Z",
        "since 2026, in the last 24 hours, 24/7, and for 7 days",
        "How long 2 nodes and a 7-day window",
        "firmware 2.8.0, v2.7.15.567b8ea, and 2.8.0.beta",
        "906.875 MHz, 433.1750 MHz, and 868 MHz",
        "906.875, 907.125",
        "906.875 and 907.125, or 906.875,907.125",
        "06:00:00: the link died",
        "SNR 7.25 and 8.50, and 3.912 and 3.874 V",
        "Node 5 12.5 W, and 0.25 W, 3.50 W",
        "SNR -7.25, -8.50 dB and RSSI -120 dBm",
        "from -7.25 to 8.50 dB",
        "12.50%, 13.25% and 99.95 %",
        "below -10 °C, 10°C to 12 °C, and 25 degrees",
        "12.55, 13.20 km at 3 m/s from the north",
        "1,234 packets, 1,234, 5,678, 10,20,30,40, and 1,234,567",
        "0.25 W, 7.25 W, and 15 s",
        "e.g. this, i.e. that, 6 a.m. and hm...what",
        "2+3, 2345+23, 3:2:1, and std::vector",
        "SF7 BW125 with LongFast, hop limit 3-5",
        "Is E3 or E12 better?",
    ],
)
def test_ordinary_numbers_and_words_stay(text: str) -> None:
    # The numbers of these texts, as parts of larger numbers, are also names here.
    assert filtered(text) == text
    assert filtered(text, named("20", "71", "875", "2026-1", "-", "...", "!")) == text


@pytest.mark.parametrize(
    ("names", "text", "expected"),
    [
        (["Ridge-Repeater"], "Ridge Repeater", "Node-1"),
        (["Ridge-Repeater"], "RidgeRepeater", "Node-1"),
        (["Ridge-Repeater"], "ridge_repeater", "Node-1"),
        (["Ridge-Repeater"], "Ridge - Repeater", "Node-1"),
        (["Ridge-Repeater"], "RidgeRepeaters", "RidgeRepeaters"),
        (["Long-Fast"], "Long Fast is not LongFast", "Node-1 is not LongFast"),
        (["setup"], "Should I set up a node?", "Should I set up a node?"),
        (["Bob's"], "Is Bob\u2019s node up?", "Is Node-1 node up?"),
        (["\u2600\ufe0f"], "Is \u2600 up?", "Is Node-1 up?"),
        (["\u2600"], "Is \u2600\ufe0f up?", "Is Node-1 up?"),
        (["\U0001f44b\U0001f3ff"], "Is \U0001f44b\U0001f3fd up?", "Is Node-1 up?"),
        (["山頂"], "山頂の信号は?", "Node-1の信号は?"),
        (["山頂"], "山頂2", "Node-1 2"),
        (["ยอดเขา"], "ยอดเขาเงียบ", "Node-1เงียบ"),
        (["산꼭대기"], "산꼭대기의 신호", "Node-1의 신호"),
        (["RT"], "RTの信号", "Node-1の信号"),
        # Two nodes can have short names that differ only in case.
        (["OK", "ok"], "ok and OK", "Node-1 and Node-2"),
        # A number is a name when it stands alone, and not as a part of another number.
        (["725"], "7.25 is not 725", "7.25 is not Node-1"),
        (["2026"], "2026 on 2026-12-25 at 20:26", "Node-1 on 2026-12-25 at 20:26"),
        (["12"], "12 at 12:30 and -7.12 dB", "Node-1 at 12:30 and -7.12 dB"),
        (["12-34"], "12-34 is not 12.34", "Node-1 is not 12.34"),
        # Punctuation alone names nothing.
        (["-", "..."], "a - b...", "a - b..."),
        (["ridge"], "ridge_x", "Node-1 _x"),
        # People leave out what is hard to type.
        (["Hilltop \U0001f3d4"], "Is Hilltop up?", "Is Node-1 up?"),
        (["Hilltop \U0001f3d4"], "Is Hilltop \U0001f3d4 up?", "Is Node-1 up?"),
        (["Hilltop (Solar)"], "Hilltop Solar or hilltop (solar)", "Node-1 or Node-1"),
        (["Bob's Cabin"], "Bobs Cabin", "Node-1"),
        (["\u5c71\u9802\U0001f3d4"], "\u5c71\u9802の信号", "Node-1の信号"),
        # The complete name of another node comes first, in each order.
        (["Hilltop \U0001f3d4", "Hilltop"], "Hilltop, Hilltop \U0001f3d4", "Node-1, Node-2"),
        # What remains must still name something.
        (["Rain \u2614", "At \U0001f3e0", "OK!"], "Rain at 6, ok", "Rain at 6, ok"),
    ],
)
def test_usual_spellings_of_a_name_are_found(names: list[str], text: str, expected: str) -> None:
    assert filtered(text, named(*names)) == expected


def test_an_alias_inside_a_real_name_does_not_hide_the_name() -> None:
    catalog, aliases = named("Smith Node-1", "7"), Aliases()
    aliases.of("node", "another")
    text = "Is Smith Node-1 healthy?"
    with pytest.raises(OutboundRefused):
        require_clean([text], catalog, aliases)
    assert filtered(text, catalog, aliases) == "Is Node-2 healthy?"
    # The number inside an alias is not the node with that name, and an alias hides no address.
    for _ in range(5):
        aliases.of("node", f"more-{_}")
    assert aliases.find("Node-7") is not None
    assert filtered("Is Node-7の信号 good?", catalog, aliases) == "Is Node-7の信号 good?"
    assert filtered("Node-7.example.com", catalog, aliases) == f"Node-7.{REMOVED}"


def test_text_of_a_model_keeps_the_meaning_of_an_alias() -> None:
    for name in ("Node-1", "Node 1"):
        catalog, aliases = named(name), Aliases()
        aliases.of("node", "another")
        kept = filter_text("Is Node-1 up?", catalog, aliases, typed=False)
        assert kept.text == "Is Node-1 up?"
        assert filtered("Is Node-1 up?", catalog, aliases) == "Is Node-2 up?"


@pytest.mark.parametrize(
    "part",
    [
        *("1", "1.", "1,", "1:", "1 ", "1.1,", "1:1.", "5.,:", "12.50 ", "52.520", "99:99:99:"),
        *(
            ".",
            ",",
            ":",
            "+",
            "1+",
            "-",
            "a.",
            "a1.",
            "a:",
            "a@a.",
            "lat ",
            "1\u00b0",
            "1.234 and ",
        ),
    ],
)
def test_no_repeated_text_makes_the_search_slow(part: str) -> None:
    """With the square of the length, the long text of a model would need several seconds."""
    names = named("1", "11", "20", "1.1", "1-1", "a")
    for length, catalog, limit in ((1_000, names, 0.5), (16_000, CATALOG, 1.5)):
        start = process_time()
        filter_text((part * length)[:length], catalog, Aliases(), typed=True)
        assert process_time() - start < limit


def test_the_search_is_fast_enough_for_a_large_mesh() -> None:
    names = [
        KnownName(name, "node", str(index))
        for index in range(5_000)
        for name in (
            f"Meshtastic {index:04x}",
            f"Ridge-Repeater {index}",
            f"!{0x10000000 + index * 7919:08x}",
            f"{0x10000000 + index * 7919}",
            f"node-{index:032x}",
        )
    ]
    aliases = Aliases()
    known = [aliases.of("node", str(index)) for index in range(400)]
    text = ("Node-12 heard 4 nodes at -7.25 dB, 3 times on 2026-12-25. " * 700).strip()
    start = process_time()
    catalog = Catalog(names)
    question = "Why did ridge repeater 77 lose Meshtastic 1387? " * 20
    found = filter_text(question, catalog, aliases, typed=True)
    require_clean([found.text, text, *known * 10], catalog, aliases)
    # The goal is half a second of work. Other programs do not count, a slow computer does.
    assert process_time() - start < 4
    assert found.text.startswith("Why did Node-78 lose Node-401?")


def test_an_alias_keeps_its_meaning_in_a_thread() -> None:
    aliases = Aliases()
    assert filter_text("Compare Ridge Top and Ridge", CATALOG, aliases, typed=True).text == (
        "Compare Node-1 and Node-2"
    )
    assert filter_text("Now only Ridge, not Node-1", CATALOG, aliases, typed=True).text == (
        "Now only Node-2, not Node-1"
    )
    assert aliases.find("Node-2") == ("node", "other")


@pytest.mark.parametrize("text", ["Ridge", "!12345678", "Node-1", "a\u200bb", "10.0.0.1"])
def test_a_leftover_stops_the_run_without_repeating_it(text: str) -> None:
    with pytest.raises(OutboundRefused) as caught:
        require_clean(["fine", text], CATALOG, Aliases())
    assert text not in str(caught.value)


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for item in ast.walk(ast.parse(path.read_text())):
        if isinstance(item, ast.ImportFrom) and item.module and item.module.startswith("bunnyui"):
            names.update({item.module, *(f"{item.module}.{name.name}" for name in item.names)})
    return names


def test_no_part_of_the_analysis_can_reach_a_radio_or_a_rule() -> None:
    """Follow each import of the runner, up to the parts that send packets or store rules."""
    source = Path(__file__).parents[2] / "src"
    files = {
        ".".join(path.relative_to(source).with_suffix("").parts): path
        for path in source.rglob("*.py")
    }
    # The process entry points put all services together, so they are not part of the runner.
    waiting = [
        name
        for name in files
        if name.startswith("bunnyui.services.anal")
        or name
        in {
            "bunnyui.runtime.analysis_worker",
            "bunnyui.runtime.model_sender",
            "bunnyui.runtime.openrouter",
            "bunnyui.storage.analysis_runs",
            "bunnyui.storage.analytics",
            "bunnyui.storage.model_requests",
        }
    ]
    assert len(waiting) >= 10
    reached: set[str] = set()
    while waiting:
        name = waiting.pop()
        if name in reached or name not in files:
            continue
        reached.add(name)
        waiting.extend(_imports(files[name]))
    forbidden = (
        "bunnyui.services.commands",
        "bunnyui.services.messages",
        "bunnyui.services.rules",
        "bunnyui.storage.commands",
        "bunnyui.storage.messages",
        "bunnyui.storage.rules",
        "bunnyui.runtime.direct",
        "bunnyui.runtime.mqtt",
        "bunnyui.runtime.meshcore",
        "bunnyui.runtime.source_supervisor",
    )
    assert {name for name in files if name.startswith(forbidden)}
    assert {name for name in reached if name.startswith(forbidden)} == set()
