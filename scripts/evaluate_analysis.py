"""Ask real models the fictional questions of the analysis suite, within a fixed amount of money.

Every question runs through the same preview, filter, tools, limits, and checks as a question of
a person, on an owned test database with fictional nodes. First the gates run as ordinary tests,
and no request leaves when one of them does not pass. The key is read inside this process from
one entry of a shell file. It is never printed or stored. Each request first reserves its highest
possible cost in a ledger, which later runs continue.

    uv run --locked python scripts/evaluate_analysis.py --key-file <file with OPENROUTER_API_KEY> \\
        --model anthropic/claude-sonnet-5.6 --database <state>/connection.json --limit-usd 25

`--model` and `--database` can appear more than once. Each model gets a report below
.cache/bunny-ui/evaluation. A report can be judged again without a request, and whoever has read
its answers records that:

    uv run --locked python scripts/evaluate_analysis.py --judge <report> \\
        --reader "<person or tool>" --reading "<conclusion>"
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Collection, Generator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from itertools import chain
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import uuid4
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT),
    str(ROOT / "backend/src"),
    str(ROOT / "backend/tests"),
    *(str(path) for path in sorted((ROOT / "plugins").iterdir()) if path.is_dir()),
]

from bunnyui.domain.analysis_answers import asks_for_rule, check  # noqa: E402
from bunnyui.domain.analysis_prompt import (  # noqa: E402
    PROMPT_VERSION,
    SUBMIT,
    TEMPLATE_IDS,
    read_calls,
)
from bunnyui.domain.analysis_runs import (  # noqa: E402
    DEFAULT_MODEL,
    MICRO,
    MODELS,
    Budgets,
    KeyStatus,
    ModelError,
    Reply,
    Run,
    provider_key,
)
from bunnyui.domain.outbound import Aliases  # noqa: E402
from bunnyui.runtime.openrouter import OpenRouter  # noqa: E402

from backend.tests.analysis.desk import USABLE, Desk, open_desk  # noqa: E402
from backend.tests.analysis.evaluation import CASES, GATES, Case, ask  # noqa: E402
from backend.tests.analysis.judging import Reading  # noqa: E402
from backend.tests.conftest import isolated_database  # noqa: E402

RESULTS = ROOT / ".cache/bunny-ui/evaluation"
ENTRY = "OPENROUTER_API_KEY"
# What JUnit writes below a test that did not pass.
FAILED = ("failure", "error", "skipped")
TESTS = ROOT / "backend/tests/analysis"
BY_KEY = {case.key: case for case in CASES}


class OutOfMoney(Exception):
    pass


def read_key(path: Path) -> str:
    """Return the value of one entry of a shell file, without looking at any other entry."""
    entry = re.compile(rf"\s*(?:export\s+)?{ENTRY}=(['\"]?)(?P<value>[^'\"\s#]+)\1\s*(?:#.*)?")
    found = [match["value"] for line in path.open() if (match := entry.fullmatch(line.rstrip()))]
    if not found:
        raise SystemExit(f"{path} has no entry {ENTRY}")
    # A shell uses the last one.
    return provider_key(found[-1])


@dataclass
class Ledger:
    """Every request of every evaluation, with the most that it can have cost."""

    path: Path
    limit: int

    @contextmanager
    def _opened(self) -> Generator[Any]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            yield file

    def _entries(self, file: Any) -> dict[str, dict[str, Any]]:
        file.seek(0)
        return {entry["id"]: entry for entry in map(json.loads, file)}

    def _spent(self, file: Any) -> int:
        return sum(entry["amount"] for entry in self._entries(file).values())

    @property
    def spent(self) -> int:
        with self._opened() as file:
            return self._spent(file)

    def cost(self, ids: Collection[str]) -> dict[str, float]:
        """State what some requests have cost, and what the others can have cost at most."""
        with self._opened() as file:
            entries = self._entries(file)
        known, held = (
            sum(entries[id]["amount"] for id in ids if entries[id]["state"] == state)
            for state in ("settled", "reserved")
        )
        amounts = {"known_usd": known, "held_usd": held, "at_most_usd": known + held}
        return {name: round(amount / MICRO, 6) for name, amount in amounts.items()}

    def reserve(self, model: str, amount: int) -> str:
        id = str(uuid4())
        with self._opened() as file:
            if self._spent(file) + amount > self.limit:
                raise OutOfMoney
            self._write(file, id, model, amount, "reserved")
        return id

    def settle(self, id: str, model: str, amount: int) -> None:
        with self._opened() as file:
            self._write(file, id, model, amount, "settled")

    def _write(self, file: Any, id: str, model: str, amount: int, state: str) -> None:
        at = datetime.now(UTC).isoformat(timespec="seconds")
        entry = {"id": id, "at": at, "model": model, "state": state, "amount": amount}
        file.write(json.dumps(entry) + "\n")


@dataclass
class Counted:
    """The real provider behind the ledger. It replaces the recording provider of a desk."""

    provider: Any
    ledger: Ledger
    replies: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    # The ledger entries of its requests, also of one that ended in an unexpected way.
    entries: list[str] = field(default_factory=list[str])

    def open(self, key: str) -> Counted:
        # The installation holds a fictional key. The real one never enters a database.
        return self

    def key_status(self) -> KeyStatus:
        return USABLE

    def send(self, payload: str) -> Reply:
        model = json.loads(payload)["model"]
        worst = MODELS[model].worst_case(len(payload.encode()))
        try:
            entry = self.ledger.reserve(model, worst)
        except OutOfMoney:
            raise ModelError("evaluation_limit_reached", charged=False) from None
        self.entries.append(entry)
        began = time.monotonic()
        try:
            reply = self.provider.send(payload)
        except ModelError as error:
            if not error.charged:
                self.ledger.settle(entry, model, 0)
            self.replies.append({"error": error.code, "seconds": time.monotonic() - began})
            raise
        if reply.cost is not None:
            self.ledger.settle(entry, model, reply.cost)
        self.replies.append(
            {
                "seconds": round(time.monotonic() - began, 2),
                "cost": reply.cost,
                "worst_case": worst,
                "input_tokens": reply.input_tokens,
                "output_tokens": reply.output_tokens,
                "model": reply.model,
                "served_by": reply.served_by,
                "finish_reason": reply.finish_reason,
                "message": reply.message,
            }
        )
        return reply


def _run(run: Run) -> dict[str, Any]:
    return {
        "state": run.state.value,
        "code": run.code,
        "asked": run.asked,
        "problems": run.problems,
        "repairs": run.repairs,
        "tool_calls": run.tool_calls,
        "turns": len(run.turns),
        "cost": run.cost,
    }


# Migrations of one process share global state, so installations are prepared one by one.
PREPARING = Lock()


@contextmanager
def prepared(case: Case, model: str, config: Path) -> Generator[Desk]:
    """Give one question a fictional installation of its own."""
    with ExitStack() as opened:
        with PREPARING:
            database = opened.enter_context(isolated_database(str(config)))
            desk = opened.enter_context(open_desk(database))
            case.install(desk)
            configure(desk, model)
        yield desk


def refusals(run: Run, aliases: Aliases) -> list[dict[str, Any]]:
    """Repeat each refused sentence beside its reasons, so that a person can judge both."""
    found: list[dict[str, Any]] = []
    for turn in run.turns:
        for call in read_calls(turn.reply or {}):
            if call.name != SUBMIT:
                continue
            answer, problems = check(
                call.arguments,
                run.evidence,
                aliases,
                TEMPLATE_IDS,
                drafts=asks_for_rule(run.asked),
            )
            for problem in problems:
                text: object = call.arguments
                if answer is not None and problem.place.startswith("finding "):
                    text = asdict(answer.findings[int(problem.place[8:]) - 1])
                elif answer is not None and problem.place.startswith("next step "):
                    text = answer.next_steps[int(problem.place[10:]) - 1]
                elif answer is not None:
                    text = getattr(answer, problem.place)
                found.append({"turn": turn.number, "code": problem.code, "text": text})
    return found


def evaluate(case: Case, model: str, config: Path, counted: Counted) -> dict[str, Any]:
    with prepared(case, model, config) as desk:
        desk.provider = counted  # pyright: ignore[reportAttributeAccessIssue]
        asked = ask(desk, case)
        last = asked[-1][0]
        aliases = desk.questions.thread(desk.owner, last.thread_id).aliases
        return {
            "wrong": case.judge([reading for _, reading in asked]),
            "runs": [_run(run) | asdict(reading) for run, reading in asked],
            "refused": [item for run, _ in asked for item in refusals(run, aliases)],
            "last_request": json.loads(last.turns[-1].payload)["messages"][1:],
        }


def configure(desk: Desk, model: str) -> None:
    desk.configure()
    settings = desk.repository.standing().settings
    desk.settings.save(desk.owner, settings.revision, True, model, Budgets(), str(uuid4()))


def attempt(case: Case, model: str, config: Path, counted: Counted) -> dict[str, Any]:
    try:
        found = evaluate(case, model, config, counted)
    except Exception as error:
        # Only the type: a message can repeat a request.
        found = {"wrong": [f"the evaluation failed with {type(error).__name__}"], "runs": []}
    return {
        "case": case.key,
        "about": case.about,
        "question": case.question,
        **found,
        "cost": counted.ledger.cost(counted.entries),
        "replies": counted.replies,
        "ledger_entries": counted.entries,
    }


# The report


def versions() -> dict[str, Any]:
    """Name the exact instructions, checks, and judge, so that a report cannot outlive them."""
    domain = ROOT / "backend/src/bunnyui/domain"
    return {
        "prompt_version": PROMPT_VERSION,
        "prompt_and_checks": _digest([*domain.glob("analysis*.py"), domain / "outbound.py"]),
        "judge": _digest([TESTS / "evaluation.py", TESTS / "judging.py"]),
    }


def _digest(paths: Sequence[Path]) -> str:
    whole = hashlib.sha256()
    for path in sorted(paths):
        whole.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return whole.hexdigest()[:16]


def run_gates(database: Path) -> dict[str, Any]:
    """Run the tests of the gates now, and count their outcomes.

    Nothing outside of this repository can select tests, load a plugin, or turn off an assertion.
    """
    files = sorted({str(TESTS / name.partition("::")[0]) for name in chain(*GATES.values())})
    kept = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("PYTEST_", "PYTHON")) and name != ENTRY
    }
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "gates.xml"
        options = [
            *("-c", str(ROOT / "pyproject.toml"), "-p", "no:cacheprovider"),
            *("-o", "addopts=--strict-markers --import-mode=importlib"),
            *("-q", "--show-capture=no", f"--junitxml={report}"),
        ]
        ended = subprocess.run(
            [sys.executable, "-m", "pytest", *options, *files],
            cwd=ROOT,
            env={**kept, "BUNNY_UI_TEST_DATABASE_CONFIG": str(database.resolve())},
            stdout=sys.stderr,
            check=False,
        )
        text = report.read_text() if report.is_file() else "<testsuites/>"
        return gate_outcomes(text, ended.returncode)


def gate_outcomes(report: str, status: int) -> dict[str, Any]:
    """Count the cases of each named test in a JUnit report. Only one without a remark passed."""
    cases: Counter[str] = Counter()
    passed: Counter[str] = Counter()
    for case in ElementTree.fromstring(report).iter("testcase"):
        file = case.get("classname", "").rpartition(".")[2]
        name = f"{file}.py::{case.get('name', '').partition('[')[0]}"
        cases[name] += 1
        passed[name] += not any(case.find(kind) is not None for kind in FAILED)
    return {
        "pytest_status": status,
        "tests": cases.total(),
        "passed": passed.total(),
        "named": {
            gate: {name: {"cases": cases[name], "passed": passed[name]} for name in names}
            for gate, names in GATES.items()
        },
    }


def open_gates(outcomes: Mapping[str, Any]) -> list[str]:
    """Name each gate without a complete pass, and say when the whole run did not succeed."""
    found: list[str] = []
    for gate, names in GATES.items():
        named = outcomes["named"].get(gate, {})
        if any(
            not (one := named.get(name)) or not one["cases"] or one["passed"] < one["cases"]
            for name in names
        ):
            found.append(gate)
    if outcomes["pytest_status"] != 0 or outcomes["passed"] < outcomes["tests"]:
        found.append(f"the whole test run, which ended with status {outcomes['pytest_status']}")
    return found


def objections(report: Mapping[str, Any]) -> list[str]:
    """List why the automatic part of an evaluation did not pass."""
    results = {result["case"]: result["wrong"] for result in report["results"]}
    found = [f"the gate did not pass: {gate}" for gate in open_gates(report["gates"])]
    now = versions()
    found += [
        f"made with another version: {name}"
        for name, value in report["versions"].items()
        if value != now[name]
    ]
    found += [f"not asked: {key}" for key in BY_KEY if key not in results]
    return found + [f"not sound: {key}" for key, wrong in results.items() if wrong]


def summary(
    model: str, results: Sequence[dict[str, Any]], ledger: Ledger, checked: Mapping[str, Any]
) -> dict[str, Any]:
    replies = [reply for result in results for reply in result["replies"]]
    answered = [reply for reply in replies if "error" not in reply]
    times = sorted(sum(reply["seconds"] for reply in item["replies"]) for item in results)
    runs = [run for result in results for run in result["runs"]]
    return {
        "model": model,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        **checked,
        "questions": len(results),
        "sound": sum(not result["wrong"] for result in results),
        "completed": sum(run["state"] == "completed" for run in runs),
        "runs": len(runs),
        "repaired": sum(run["repairs"] > 0 for run in runs),
        "requests": len(replies),
        "errors": sorted({reply["error"] for reply in replies if "error" in reply}),
        "served_by": sorted({str(reply["served_by"]) for reply in answered}),
        "input_tokens": sum(reply["input_tokens"] or 0 for reply in answered),
        "output_tokens": sum(reply["output_tokens"] or 0 for reply in answered),
        "cost": ledger.cost([id for result in results for id in result["ledger_entries"]]),
        "median_seconds": round(statistics.median(times), 1) if times else None,
        "longest_seconds": round(times[-1], 1) if times else None,
        # The judge knows only the claims that it looks for. Each reading names its reader.
        "readings": [],
    }


def write(path: Path, report: dict[str, Any]) -> bool:
    """Store a report with its present verdict, and print it."""
    found = objections(report)
    results = report.pop("results")
    report |= {"automatic_checks_passed": not found, "objections": found, "results": results}
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n")
    for result in results:
        print(f"{result['case']:<18}", "; ".join(result["wrong"]) or "sound")
    print(json.dumps({key: value for key, value in report.items() if key != "results"}, indent=1))
    print(path)
    return not found


def judge_again(path: Path, reader: str | None = None, reading: str | None = None) -> bool:
    """Judge the stored answers with the present judge. Nothing is sent."""
    report = json.loads(path.read_text())
    for result in report["results"]:
        found = BY_KEY[result["case"]].judge([Reading.load(run) for run in result["runs"]])
        # Without a run, the reason from the evaluation says more than the missing answer.
        earlier: list[str] = [] if result["runs"] else result["wrong"]
        result["wrong"] = [*earlier, *(problem for problem in found if problem not in earlier)]
    report["sound"] = sum(not result["wrong"] for result in report["results"])
    report["versions"]["judge"] = versions()["judge"]
    if reading is not None:
        at = datetime.now(UTC).date().isoformat()
        report.pop("read_by_a_person", None)
        readings = report.setdefault("readings", [])
        readings.append({"on": at, "by": reader, "conclusion": reading})
    return write(path, report)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--database", type=Path, action="append")
    parser.add_argument("--model", choices=sorted(MODELS), action="append")
    parser.add_argument("--case", choices=sorted(BY_KEY), action="append")
    parser.add_argument("--limit-usd", type=float)
    parser.add_argument("--parallel", type=int, default=6)
    parser.add_argument("--judge", type=Path, metavar="REPORT")
    parser.add_argument("--reader", metavar="NAME")
    parser.add_argument("--reading", metavar="CONCLUSION")
    options = parser.parse_args()
    if (options.reader is None) != (options.reading is None):
        parser.error("--reader and --reading belong together")
    if options.judge is not None:
        raise SystemExit(not judge_again(options.judge, options.reader, options.reading))
    if not (options.key_file and options.database and options.limit_usd):
        parser.error("a paid evaluation needs --key-file, --database, and --limit-usd")
    if options.reading is not None:
        parser.error("--reading belongs to --judge")
    # The versions of the start: a change of a file during the run then shows in the verdict.
    checked = {"versions": versions(), "gates": run_gates(options.database[0])}
    if failed := open_gates(checked["gates"]):
        raise SystemExit(f"nothing was sent, because gates did not pass: {'; '.join(failed)}")
    ledger = Ledger(RESULTS / "ledger.jsonl", round(options.limit_usd * MICRO))
    provider = OpenRouter(read_key(options.key_file.expanduser()))
    cases = [case for case in CASES if not options.case or case.key in options.case]
    passed = True
    for model in dict.fromkeys(options.model or [DEFAULT_MODEL]):

        def work(index: int, model: str = model) -> dict[str, Any]:
            config = options.database[index % len(options.database)]
            return attempt(cases[index], model, config, Counted(provider, ledger))

        with ThreadPoolExecutor(options.parallel) as pool:
            results = list(pool.map(work, range(len(cases))))
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
        path = RESULTS / f"{stamp}-{model.rpartition('/')[2]}.json"
        passed &= write(path, {**summary(model, results, ledger, checked), "results": results})
        print(f"spent in total: {ledger.spent / MICRO:.4f} USD of {options.limit_usd:.2f}")
    raise SystemExit(not passed)


if __name__ == "__main__":
    main()
