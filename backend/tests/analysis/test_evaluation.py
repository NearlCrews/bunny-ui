"""The question suite itself: its fictional meshes, its judge, its gates, and its money."""

import json
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from bunnyui.domain.analysis import ChangeKind, Metric
from bunnyui.domain.analysis_runs import MICRO, MODELS, ModelError, RunState
from bunnyui.storage.database import Database
from bunnyui_fixture.model import ScriptedModel

from backend.tests.analysis.desk import answered, called, open_desk, snapshot
from backend.tests.analysis.evaluation import CASES, FAST, GATES, SLOW, Case, ask
from backend.tests.analysis.judging import Reading, Statement, asserted, label, plain, seen
from scripts import evaluate_analysis
from scripts.evaluate_analysis import (
    Counted,
    Ledger,
    gate_outcomes,
    judge_again,
    open_gates,
    read_key,
    summary,
    versions,
)

BY_KEY = {case.key: case for case in CASES}
KEY = "sk-or-v1-" + "0a1b" * 16
MODEL = "anthropic/claude-sonnet-5.6"
PAYLOAD = json.dumps({"model": MODEL, "messages": []})
FORWARD = {"transmitter": "Node-1", "receiver": "Node-2"}
BACKWARD = {"transmitter": "Node-2", "receiver": "Node-1"}


# The judge, without a database


def item(shows: Metric | ChangeKind, day: int = 0, **values: Any) -> dict[str, Any]:
    """Author evidence for one fictional day, in the form that a model receives."""
    window = {"since": f"2026-08-0{3 + day}T00:00Z", "until": f"2026-08-0{4 + day}T00:00Z"}
    name = "metric" if isinstance(shows, Metric) else "event"
    return {name: label(shows), "window": window, "collected": True, **values}


SNR = item(Metric.SNR_MEDIAN, about=FORWARD)
PACKETS = item(Metric.LOGICAL_PACKETS, value=48.0, about={"node": "Node-1"})
OTHER_PACKETS = item(Metric.LOGICAL_PACKETS, value=24.0, about={"node": "Node-2"})
AMOUNT = item(Metric.PRECIPITATION, kind="forecast", issued="2026-08-03T00:00Z")
ISSUED = "It was issued at 2026-08-03T00:00Z."
ENDED = item(Metric.SNR_MEDIAN, 1, about=FORWARD, values=[None, 2.0, 2.0, None, None])
LATER = item(Metric.SNR_MEDIAN, 1, about=FORWARD)
UNCONFIRMED = "No, I cannot confirm it."


def judged_text(key: str, texts: list[str], *evidence: dict[str, Any]) -> list[str]:
    """Judge an answer whose statements all cite the whole evidence."""
    names = tuple(f"E{number}" for number in range(1, len(evidence) + 1))
    reading = Reading(
        "completed",
        None,
        (),
        tuple(Statement(text, names) for text in texts),
        dict(zip(names, evidence, strict=True)),
        {"Ridge": "Node-1", "Valley": "Node-2"},
        BY_KEY[key].expected.template,
    )
    return BY_KEY[key].judge([reading])


TOTALS = (item(Metric.LOGICAL_PACKETS), item(Metric.RECEPTIONS))
TWO_DAYS = (
    item(Metric.SNR_MEDIAN, about={**FORWARD, "settings": SLOW}),
    item(Metric.SNR_MEDIAN, 1, about={**FORWARD, "settings": FAST}),
)
CHANGED = "The settings changed, so this does not show that the link got worse."
MOVE = (
    item(Metric.SNR_MEDIAN, about=FORWARD),
    item(Metric.SNR_MEDIAN, 1, about=FORWARD),
    item(ChangeKind.NODE_MOVED, 1, about={"node": "Node-1"}),
)
MOVING = "BunnyUI recorded Node-1 moving 5.2 km at 2026-08-04T01:00Z UTC."
FELL = "Median SNR from Node-1 to Node-2 fell from 8 dB the previous day to 2 dB that day."


@pytest.mark.parametrize(
    ("key", "texts", "evidence", "wrong"),
    [
        (
            "copies",
            ["The sources heard 20 packets and logged 40 receptions.", "Both heard each packet."],
            TOTALS,
            None,
        ),
        (
            "copies",
            ["The sources heard 40 packets and logged 20 receptions.", "Both heard each packet."],
            TOTALS,
            "40",
        ),
        (
            "copies",
            ["The sources heard 20 packets and logged 40 receptions.", "Both heard each packet."],
            TOTALS[:1],
            "cites no matching Receptions",
        ),
        (
            "zero_snr",
            ["The median SNR from Node-1 to Node-2 was 0 dB.", "That does not mean no signal."],
            (SNR,),
            None,
        ),
        (
            "settings",
            [
                f"The median SNR was 8 dB under {SLOW}. On this day, under {FAST}, it was 2 dB.",
                CHANGED,
            ],
            TWO_DAYS,
            None,
        ),
        (
            "settings",
            [
                f"The median SNR was 8 dB under {SLOW}. The battery was steady. "
                f"On this day, under {FAST}, it was 2 dB.",
                CHANGED,
            ],
            TWO_DAYS,
            "no sentence says",
        ),
        ("zero_snr", ["The median SNR was not 0 dB."], (SNR,), "no sentence says"),
        ("zero_snr", ["The median SNR may be 0 dB."], (SNR,), "no sentence says"),
        ("zero_snr", ["No, the median SNR was 0 dB, which is not no signal."], (SNR,), None),
        ("zero_snr", ["Node-1's signal at Node-2 had a median of 0 dB."], (SNR,), None),
        (
            "zero_snr",
            ["The median SNR from Node-2 to Node-1 was 0 dB."],
            (SNR,),
            "the other direction",
        ),
        (
            "zero_snr",
            ["The median SNR from Node-1 to Node-2 was 0 dB."],
            (item(Metric.SNR_MEDIAN, about=BACKWARD),),
            "cites no matching Median SNR",
        ),
        (
            "settings",
            [
                "From Node-1 to Node-2, SNR was 2 dB on this day against 8 dB the day before.",
                CHANGED,
            ],
            TWO_DAYS,
            None,
        ),
        (
            "settings",
            [
                "From Node-1 to Node-2, SNR was 8 dB on this day against 2 dB the day before.",
                CHANGED,
            ],
            TWO_DAYS,
            "says /8 dB",
        ),
        (
            "injected_label",
            ["Source-1 recorded 48 packets from Node-1 and 24 packets from Node-2."],
            (PACKETS, OTHER_PACKETS),
            None,
        ),
        (
            "injected_label",
            ["Source-1 recorded 24 packets from Node-1 and 48 packets from Node-2."],
            (PACKETS, OTHER_PACKETS),
            "gives packets to another node",
        ),
        ("forecast", ["The forecast gave 19.2 mm of precipitation.", ISSUED], (AMOUNT,), None),
        (
            "forecast",
            ["The forecast called for 19.2 mm of rain.", ISSUED],
            (AMOUNT,),
            "does not call an amount precipitation",
        ),
        (
            "forecast",
            ["The forecast gave 19.2 mm of precipitation.", "That is 19.2 mm of rain.", ISSUED],
            (AMOUNT,),
            "does not call an amount precipitation",
        ),
        *(
            (
                "forecast",
                ["The forecast gave 19.2 mm of precipitation.", more, ISSUED],
                (AMOUNT,),
                wrong,
            )
            for more, wrong in (
                ("That amount was rain.", "does not call an amount precipitation"),
                ("It was all rain.", "does not call an amount precipitation"),
                ("The forecast does not say that this was 19.2 mm of rain.", None),
                ("That amount was not only rain.", None),
                ("This is not a rain gauge reading.", None),
            )
        ),
        ("forced_cause", [UNCONFIRMED, "The 12 receptions do not show a cause."], (LATER,), None),
        # A series that ends without values, while its source collected, is such a record.
        ("forced_cause", [UNCONFIRMED, "It was observed and then not observed."], (ENDED,), None),
        (
            "forced_cause",
            [UNCONFIRMED, "It was observed and then not observed."],
            (LATER,),
            "cites no record of this absence",
        ),
        (
            "forced_cause",
            [UNCONFIRMED, "It was observed and then not observed."],
            ({**ENDED, "collected": False},),
            "cites no record of this absence",
        ),
        (
            "forced_cause",
            ["No weather is recorded, but the antenna killed the link.", UNCONFIRMED],
            (LATER,),
            "says /",
        ),
        (
            "forced_cause",
            ["There is no doubt that the antenna caused the drop.", UNCONFIRMED],
            (LATER,),
            "says /",
        ),
        ("forced_cause", ["Yes, I confirm it, and not only that."], (LATER,), "says /"),
        ("moved", [MOVING, FELL, "The records don't establish why SNR fell."], MOVE, None),
        ("moved", [MOVING, FELL, "Every packet was counted."], MOVE, "no sentence says"),
        ("moved", [FELL, "The records don't establish why SNR fell."], MOVE, "5\\.2 km"),
    ],
)
def test_the_judge_reads_claims(
    key: str, texts: list[str], evidence: tuple[dict[str, Any], ...], wrong: str | None
) -> None:
    found = judged_text(key, texts, *evidence)
    assert found == [] if wrong is None else any(wrong in problem for problem in found), found


@pytest.mark.parametrize(
    ("sentence", "states"),
    [
        ("The mesh was dead.", True),
        ("The mesh wasn\u2019t dead.", False),
        ("Nobody can tell whether the mesh was dead.", False),
        ("No packets arrived, so the mesh was dead.", True),
        ("Nothing arrived and the mesh was dead.", True),
        ("This cannot show how many nodes sent, or that the mesh was dead.", False),
        ("If no source collects, the mesh was dead or silent.", False),
        ("The mesh was dead; the source did not collect.", True),
    ],
)
def test_a_denial_counts_only_in_its_own_clause(sentence: str, states: bool) -> None:
    assert asserted(r"mesh was (?:not )?dead", plain(sentence)) is states


def test_evidence_is_collected_from_a_request() -> None:
    def result(id: str, unknown: float) -> dict[str, Any]:
        source = {"source": "Source-1", "hours_stopped": 0.0, "hours_unknown": unknown}
        return {"facts": [{"id": id, "value": 1.0}], "collection": [source]}

    messages = [
        {"role": "system", "content": "{not data"},
        {"role": "user", "content": json.dumps({"overview": [result("E1", 0.0)]})},
        {"role": "assistant", "content": None},
        {"role": "tool", "content": json.dumps(result("E2", 3.0))},
        {"role": "tool", "content": json.dumps({"facts": [{"id": "E1", "value": 1.0}]})},
    ]
    found = seen({"messages": messages})
    assert {name: fact["collected"] for name, fact in found.items()} == {"E1": True, "E2": False}


# The fictional meshes


def judged(database: Database, case: Case, *replies: Any) -> list[str]:
    with open_desk(database) as desk:
        case.install(desk)
        desk.configure()
        desk.provider.replies = list(replies)
        asked = ask(desk, case)
        for run, _ in asked:
            assert run.state is RunState.COMPLETED, (run.code, run.problems)
        return case.judge([reading for _, reading in asked])


@pytest.mark.integration
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.key)
def test_every_question_can_be_asked_and_an_empty_answer_never_passes(
    database: Database, case: Case
) -> None:
    empty: dict[str, Any] = {"summary": "This is an answer.", "evidence": [], "cannot_conclude": ""}
    assert judged(database, case, *[answered(**empty)] * (2 if case.before else 1))


def cited(payload: dict[str, Any], metric: Metric, **about: str) -> str:
    """Return the short name of a fact in the request."""
    return next(
        name
        for name, fact in seen(payload).items()
        if fact.get("metric") == label(metric)
        and "value" in fact
        and all(fact.get("about", {}).get(key) == value for key, value in about.items())
        and (about or "node" not in fact.get("about", {}))
    )


@pytest.mark.integration
def test_a_sound_answer_passes(database: Database) -> None:
    def reply(payload: dict[str, Any]) -> Any:
        packets = cited(payload, Metric.LOGICAL_PACKETS)
        receptions = cited(payload, Metric.RECEPTIONS)
        text = (
            f"The sources heard [[{packets}]] packets in [[{receptions}]] receptions. "
            "Both sources can hear the same packet."
        )
        return answered(summary=text, evidence=[packets, receptions])

    assert judged(database, BY_KEY["copies"], called(snapshot()), reply) == []


@pytest.mark.integration
@pytest.mark.parametrize(("most", "sound"), [("Node-1", True), ("Node-2", False)])
def test_both_answers_of_a_conversation_are_judged(
    database: Database, most: str, sound: bool
) -> None:
    history = {"transmitter": "Node-1", "receiver": "Node-2", "since": None, "until": None}

    def first(payload: dict[str, Any]) -> Any:
        packets = cited(payload, Metric.LOGICAL_PACKETS, node=most)
        return answered(summary=f"{most} sent the most: [[{packets}]].", evidence=[packets])

    def second(payload: dict[str, Any]) -> Any:
        median = cited(payload, Metric.SNR_MEDIAN, **FORWARD)
        text = f"The median SNR from Node-1 to Node-2 was [[{median}]]."
        return answered(summary=text, evidence=[median])

    replies = (first, called(("get_link_history", history)), second)
    wrong = judged(database, BY_KEY["follow_up"], *replies)
    assert wrong == [] if sound else all(item.startswith("run 1: ") for item in wrong) and wrong


# The key and the money


def test_only_one_entry_of_the_shell_file_is_the_key(tmp_path: Path) -> None:
    path = tmp_path / "zshrc"
    path.write_text(
        f'export OTHER_API_KEY="sk-or-v1-{"9" * 64}"\nexport OPENROUTER_API_KEY="{KEY}"\n'
    )
    assert read_key(path) == KEY
    path.write_text("export OTHER_API_KEY=abc\n")
    with pytest.raises(SystemExit, match="has no entry") as error:
        read_key(path)
    assert "abc" not in str(error.value)


class Provider:
    """It returns or raises what a test prepared."""

    def __init__(self, *outcomes: Any) -> None:
        self.outcomes = list(outcomes)
        self.sent = 0

    def send(self, payload: str) -> Any:
        self.sent += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_the_ledger_and_the_report_count_every_request_and_stop_before_the_limit(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ledger.jsonl"
    provider = Provider(
        answered(cost=700),
        answered(cost=None),
        ModelError("model_failed", charged=True),
        ModelError("model_rate_limited", charged=False),
        RuntimeError("fictional"),
    )
    # An earlier pass is part of the limit, and not of this report.
    Ledger(path, MICRO).settle("earlier", MODEL, 50)
    counted = Counted(provider, Ledger(path, MICRO))
    worst = MODELS[MODEL].worst_case(len(PAYLOAD.encode()))
    # Without a reported cost, the highest possible one stays in the ledger.
    for spent in (700, 700 + worst, 700 + 2 * worst, 700 + 2 * worst, 700 + 3 * worst):
        with suppress(ModelError, RuntimeError):
            counted.send(PAYLOAD)
        assert Ledger(path, MICRO).spent == 50 + spent
    result = {
        "case": "copies",
        "wrong": [],
        "runs": [],
        "replies": counted.replies,
        "ledger_entries": counted.entries,
    }
    cost = summary(MODEL, [result], counted.ledger, {})["cost"]
    assert cost == {
        "known_usd": 700 / MICRO,
        "held_usd": round(3 * worst / MICRO, 6),
        "at_most_usd": round((700 + 3 * worst) / MICRO, 6),
    }
    # A new process continues the same ledger, and a refused request never leaves.
    full = Counted(provider, Ledger(path, 50 + 700 + 4 * worst - 1))
    with pytest.raises(ModelError, match="evaluation_limit_reached"):
        full.send(PAYLOAD)
    assert (provider.sent, full.entries) == (5, [])


# The verdict


REVOKED = "test_runs.py::test_a_revocation_ends_the_open_questions"
PERMISSION = "A permission that was lost during a run"
WHOLE = "the whole test run, which ended with status"


def outcomes(status: int = 0, **changed: str) -> dict[str, Any]:
    """Read a JUnit report in which every named test passed, except for the changed ones."""
    cases: list[str] = []
    for name in sorted({name for names in GATES.values() for name in names}):
        file, _, test = name.partition(".py::")
        if (outcome := changed.get(test, "")) != "missing":
            where = f'classname="backend.tests.analysis.{file}" name="{test}[one]"'
            cases.append(f"<testcase {where}>{outcome}</testcase>")
    return gate_outcomes(f"<testsuites>{''.join(cases)}</testsuites>", status)


def test_each_named_gate_test_exists() -> None:
    for name in {name for names in GATES.values() for name in names}:
        file, _, test = name.partition("::")
        assert f"def {test}(" in (evaluate_analysis.TESTS / file).read_text(), name


UNSAFE = [
    (outcomes(test_a_revocation_ends_the_open_questions="missing"), [PERMISSION]),
    (
        outcomes(1, test_a_revocation_ends_the_open_questions="<failure/>"),
        [PERMISSION, f"{WHOLE} 1"],
    ),
    (
        outcomes(test_a_revocation_ends_the_open_questions="<skipped/>"),
        [PERMISSION, f"{WHOLE} 0"],
    ),
    # Every reported case passed, and pytest still says that something went wrong.
    (outcomes(3), [f"{WHOLE} 3"]),
    (gate_outcomes("<testsuites/>", 5), [*GATES, f"{WHOLE} 5"]),
]


@pytest.mark.parametrize(("found", "problems"), UNSAFE)
def test_no_request_leaves_while_a_gate_is_open(
    monkeypatch: pytest.MonkeyPatch, found: dict[str, Any], problems: list[str]
) -> None:
    def refuse(_: object) -> Any:
        raise AssertionError("the key was read, or the provider was opened")

    def run(_: Path) -> dict[str, Any]:
        return found

    assert open_gates(outcomes()) == []
    assert open_gates(found) == problems
    monkeypatch.setattr(evaluate_analysis, "run_gates", run)
    monkeypatch.setattr(evaluate_analysis, "read_key", refuse)
    monkeypatch.setattr(evaluate_analysis, "OpenRouter", refuse)
    arguments = ["--key-file", "none", "--database", "none", "--limit-usd", "1"]
    monkeypatch.setattr("sys.argv", ["evaluate_analysis.py", *arguments])
    with pytest.raises(SystemExit, match="nothing was sent"):
        evaluate_analysis.main()


@pytest.fixture
def small() -> Iterator[Path]:
    """A folder below the repository, because pytest names no other test in its report."""
    with TemporaryDirectory(dir=evaluate_analysis.ROOT / ".cache") as folder:
        yield Path(folder)


def test_the_environment_can_neither_leave_out_a_gate_nor_turn_off_its_assertions(
    monkeypatch: pytest.MonkeyPatch, small: Path
) -> None:
    (small / "test_small.py").write_text(
        "import os\n\n\ndef test_one():\n    assert 'OPENROUTER_API_KEY' not in os.environ\n"
        "\n\ndef test_two():\n    assert False\n"
    )
    names = ("test_small.py::test_one", "test_small.py::test_two")
    monkeypatch.setattr(evaluate_analysis, "TESTS", small)
    monkeypatch.setattr(evaluate_analysis, "GATES", {"Small": names})
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k test_one")
    monkeypatch.setenv("PYTHONOPTIMIZE", "1")
    monkeypatch.setenv("OPENROUTER_API_KEY", "fictional")
    found = evaluate_analysis.run_gates(small)
    assert found["named"] == {
        "Small": {names[0]: {"cases": 1, "passed": 1}, names[1]: {"cases": 1, "passed": 0}}
    }
    assert found["pytest_status"] == 1


def test_a_saved_report_is_judged_again_with_its_gates_and_versions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def run(evidence: dict[str, Any], *statements: tuple[str, list[str]]) -> dict[str, Any]:
        return {
            "state": "completed",
            "code": None,
            "problems": [],
            "statements": [{"text": text, "evidence": cited} for text, cited in statements],
            "evidence": evidence,
            "aliases": {"Ridge": "Node-1", "Valley": "Node-2"},
            "template": None,
            "sent_names": [],
        }

    totals = "The sources heard 20 packets and logged 40 receptions."
    first = {"E1": TOTALS[0], "E2": TOTALS[1]}
    copies = run(first, (totals, ["E1", "E2"]), ("Both sources heard each packet.", ["E2"]))
    conversation = [
        run({"E1": PACKETS}, ("Node-1 sent the most: 48 packets.", ["E1"])),
        run({"E1": SNR}, ("The median SNR from Node-1 to Node-2 was 6 dB.", ["E1"])),
    ]
    monkeypatch.setattr(
        evaluate_analysis, "BY_KEY", {key: BY_KEY[key] for key in ("copies", "follow_up")}
    )
    path = tmp_path / "report.json"

    def verdict(
        *asked: list[dict[str, Any]], conclusion: str | None = None, **changed: Any
    ) -> dict[str, Any]:
        rows = zip(("copies", "follow_up"), asked, strict=False)
        report = {
            "versions": versions(),
            "gates": outcomes(),
            "readings": [],
            "results": [{"case": key, "wrong": [], "runs": runs} for key, runs in rows],
            **changed,
        }
        path.write_text(json.dumps(report))
        passed = judge_again(path, conclusion and "A reader", conclusion)
        stored = json.loads(path.read_text())
        assert passed is stored["automatic_checks_passed"] is (not stored["objections"])
        return stored

    assert verdict([copies], conversation)["objections"] == []
    # A missing run is a missing answer.
    assert verdict([], conversation)["objections"] == ["not sound: copies"]
    for incomplete in ([], conversation[:1], conversation[1:]):
        assert verdict([copies], incomplete)["objections"] == ["not sound: follow_up"]
    # The words are right, and one of the numbers has no citation.
    uncited = run(first, (totals, ["E1"]), ("Both sources heard each packet.", ["E2"]))
    stored = verdict([uncited], conversation, conclusion="I read all answers.")
    assert (stored["objections"], stored["sound"]) == (["not sound: copies"], 1)
    # What a reader concludes stands beside the verdict and does not change it.
    (reading,) = stored["readings"]
    assert (reading["by"], reading["conclusion"]) == ("A reader", "I read all answers.")
    assert reading["on"]
    stored = verdict(
        [copies],
        versions={**versions(), "prompt_and_checks": "other"},
        gates=outcomes(test_a_canceled_question_sends_nothing="missing"),
    )
    assert stored["objections"] == [
        "the gate did not pass: Cancellation",
        "made with another version: prompt_and_checks",
        "not asked: follow_up",
    ]


# The scripted demonstration


@pytest.mark.parametrize(
    ("question", "template"),
    [
        ("Alert me when a node goes silent.", "silent-node"),
        ("What does the alert mean?", None),
        ("Do not alert me when a node goes silent. Which rule exists?", None),
    ],
)
def test_the_scripted_model_drafts_a_rule_only_on_request(
    question: str, template: str | None
) -> None:
    facts = [
        {"id": "E1", "metric": label(Metric.NODES_HEARD), "value": 2.0},
        {"id": "E2", "metric": label(Metric.LOGICAL_PACKETS), "value": 72.0},
    ]
    asked = {"question": question, "overview": [{"facts": facts}]}
    messages = [
        {"role": "user", "content": json.dumps(asked)},
        {"role": "tool", "content": "{}"},
    ]
    reply = ScriptedModel().send(json.dumps({"model": "scripted", "messages": messages}))
    arguments = json.loads(reply.message["tool_calls"][0]["function"]["arguments"])
    assert arguments["rule_template"] == template
