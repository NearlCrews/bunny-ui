"""Check an answer against the evidence of its run, before anyone reads it.

A model writes sentences and refers to evidence by name. BunnyUI puts the calculated values
into the sentences. This module reads the structure and lists every reason to refuse an answer.
The references are exact. The checks of the wording are not, so no answer is proven by them,
and an answer also keeps observations, associations, and possible explanations apart.
"""

import re
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any, cast

from bunnyui.domain.analysis import Fact, Series
from bunnyui.domain.analysis_claims import check_claims, has_markup, says_only_what_is_missing
from bunnyui.domain.analysis_evidence import Evidence, quantity, time_of
from bunnyui.domain.analysis_passages import (
    PLACEHOLDER,
    REFERENCE,
    TIME_PARTS,
    FindingKind,
    Passage,
    Problem,
    clauses,
)
from bunnyui.domain.analysis_quantities import check_quantities
from bunnyui.domain.outbound import Aliases

KINDS: tuple[FindingKind, ...] = ("observed", "association", "hypothesis", "forecast_context")
MAX_TEXT, MAX_FINDINGS, MAX_STEPS, MAX_CITED = 600, 8, 4, 24
# A shorter one answers nothing. Models sometimes send a single word to satisfy the schema.
MIN_SUMMARY = 12


@dataclass(frozen=True)
class Finding:
    kind: FindingKind
    text: str
    evidence: tuple[str, ...]
    # What limits this finding, or what else could explain it.
    limits: str
    # The observation that would tell competing explanations apart.
    would_help: str


@dataclass(frozen=True)
class Answer:
    summary: str
    evidence: tuple[str, ...]
    findings: tuple[Finding, ...]
    cannot_conclude: str
    next_steps: tuple[str, ...]
    # A template of the rule builder. It opens there as an inactive draft.
    rule_template: str | None = None
    rule_node: str | None = None


PROBLEM_TEXT: Mapping[str, str] = {
    "invalid_structure": "Use exactly the fields of the schema, within their size limits.",
    "short_summary": "Answer the question in the summary with at least one complete sentence.",
    "unknown_evidence": "Cite only evidence IDs that appear in the tool results.",
    "missing_evidence": (
        "Cite at least one evidence ID. If something returned no values, say so in cannot_conclude "
        "and leave out the finding."
    ),
    "placeholder_without_value": "This evidence has no such value for a placeholder.",
    "unsupported_number": (
        "A number does not equal a cited value. Use a placeholder such as [[E3]] instead."
    ),
    "wrong_unit": "A number has a unit that its cited value does not have.",
    "wrong_metric": (
        "The words beside a value name another metric than its fact has. Use the metric of the "
        "fact."
    ),
    "wrong_time": (
        "A date or time does not belong to the value or evidence beside it. All times are in UTC."
    ),
    "wrong_change": "The words for a rise or a fall contradict the sign of the cited change.",
    "wrong_direction": "The direction of a link contradicts the cited transmitter and receiver.",
    "wrong_absence": (
        "The evidence does not show that a link was absent or disappeared. Say what was observed."
    ),
    "unknown_alias": "Use only names such as Node-1 that appear in the question or tool results.",
    "unrelated_subject": "The cited evidence is not about a node that the text names.",
    "causal_claim": (
        "Do not state a cause. Describe values at the same time, or use a hypothesis with "
        "words such as may or could."
    ),
    "absence_is_not_outage": (
        "Missing observations do not prove an outage or packet loss. Say what was not observed."
    ),
    "wrong_kind": (
        "An observed finding cites only observed values. Weather values belong in an "
        "association, a hypothesis, or a forecast context, which cites a forecast. If there are no "
        "weather values, say so in cannot_conclude and leave out the finding."
    ),
    "unknown_is_not_stopped": (
        "BunnyUI does not know whether that source collected. Say that its state is unknown, and "
        "not that it stopped or did not collect."
    ),
    "wrong_collection": (
        "That source did not collect for the whole period, or its state is unknown. Use "
        "hours_collecting."
    ),
    "precipitation_is_not_rain": "Say precipitation. The value does not say that it was rain.",
    "uncited_summary": (
        "The summary states something about the mesh. Cite its evidence, or say what cannot be "
        "known."
    ),
    "missing_alternative": (
        "A hypothesis states its limits and an observation that would help to decide."
    ),
    "claimed_action": "You did nothing in the system. Describe only what a person could do.",
    "markup": "Write plain sentences without links or markup.",
    "unknown_template": "Choose a rule template from the schema, or null.",
}


# A person asks for a rule with one of these. Anything else needs no draft.
_ASKS_FOR_RULE = re.compile(
    r"\b(?:rules?(?! out\b)|alerts?|alarms?|notif(?:y|ies|ications?)|remind(?:er)?s?|automat\w+"
    r"|(?:warn|message|ping|inform|text) (?:me|us)|(?:tell|let) (?:me|us) (?:know )?"
    r"(?:when|whenever|if|once|as soon as))\b",
    re.IGNORECASE,
)
# "Do not draft an alert", but not "Node-1 was not heard, so send an alert".
_FORBIDS = re.compile(
    r"(?:\b(?:do not|don['\u2019]?t|never|without|no need)\b[^,]*|\bnot (?:an? |the )?(?:\w+ )?"
    r"|^\s*(?:please )?no (?:\w+ )?)$",
    re.IGNORECASE,
)
# "What does the alert mean?" asks about an alert, and for none.
_ASKS_ABOUT_RULE = re.compile(
    r"^\s*(?:which|how many|what (?:do|does|did|is|are|was)|why|did|does|do|is|are|was|were|has"
    r"|have)\b"
    r"(?!.*\b(?:would|should|could|can|help)\b)",
    re.IGNORECASE,
)


def asks_for_rule(question: str) -> bool:
    """Whether a part of the question asks for a rule or an alert, and does not forbid it."""
    return any(
        _FORBIDS.search(clause[: match.start()]) is None
        for clause in clauses(question)
        if _ASKS_ABOUT_RULE.search(clause) is None
        for match in _ASKS_FOR_RULE.finditer(clause)
    )


def check(
    value: object,
    evidence: Evidence,
    aliases: Aliases,
    templates: Collection[str],
    *,
    drafts: bool = False,
) -> tuple[Answer | None, tuple[Problem, ...]]:
    """Read an answer and list every reason to refuse it. An answer is usable without any.

    Without `drafts`, nobody asked for a rule, and a proposed one is left out.
    """
    try:
        answer = _read(value)
    except KeyError, TypeError, ValueError:
        return None, (Problem("invalid_structure", "answer"),)
    if not drafts:
        answer = replace(answer, rule_template=None, rule_node=None)
    problems = [*_check_summary(answer)]
    for passage in _passages(answer, evidence):
        problems.extend(_check_references(passage, answer, evidence))
        problems.extend(check_quantities(passage, evidence))
        problems.extend(check_claims(passage, evidence, aliases))
        if has_markup(passage.text):
            problems.append(passage.problem("markup"))
    for index, finding in enumerate(answer.findings, 1):
        problems.extend(_check_kind(f"finding {index}", finding, evidence))
    if answer.rule_template is not None and answer.rule_template not in templates:
        problems.append(Problem("unknown_template", "rule_template"))
    if answer.rule_node is not None:
        subject = aliases.find(answer.rule_node)
        if subject is None or subject[0] != "node":
            problems.append(Problem("unknown_alias", "rule_node"))
    return answer, tuple(dict.fromkeys(problems))


def _passages(answer: Answer, evidence: Evidence) -> Iterator[Passage]:
    """List each text with its evidence. One without its own rests on all that is cited."""

    def of(names: Collection[str]) -> dict[str, Any]:
        return {name: evidence.items[name] for name in names if name in evidence.items}

    everything = of([*answer.evidence, *(id for item in answer.findings for id in item.evidence)])
    yield Passage("summary", answer.summary, of(answer.evidence))
    yield Passage("cannot_conclude", answer.cannot_conclude, everything, own=False)
    for index, finding in enumerate(answer.findings, 1):
        place = f"finding {index}"
        yield Passage(place, finding.text, of(finding.evidence), finding.kind)
        yield Passage(place, finding.limits, everything, own=False)
        yield Passage(place, finding.would_help, everything, own=False, advice=True)
    for index, step in enumerate(answer.next_steps, 1):
        yield Passage(f"next step {index}", step, everything, own=False, advice=True)


def _check_references(passage: Passage, answer: Answer, evidence: Evidence) -> Iterator[Problem]:
    names = set(_placeholders(passage.text))
    if passage.place == "summary":
        names |= set(answer.evidence)
    elif passage.own:
        names |= set(answer.findings[int(passage.place.split()[-1]) - 1].evidence)
    if any(name not in evidence.items for name in names):
        yield passage.problem("unknown_evidence")
    for name, part in PLACEHOLDER.findall(passage.text):
        item = evidence.items.get(name)
        if item is None or not part:
            continue
        found = (
            time_of(item, part)
            if part in TIME_PARTS
            else item.spread
            if part == "middle_half" and isinstance(item, Fact)
            else quantity(item, part)
        )
        if found is None:
            yield passage.problem("placeholder_without_value")
    if "[[" in PLACEHOLDER.sub("", passage.text):
        yield passage.problem("invalid_structure")


def _check_summary(answer: Answer) -> Iterator[Problem]:
    if len(answer.summary) < MIN_SUMMARY:
        yield Problem("short_summary", "summary")
    elif not answer.evidence and not says_only_what_is_missing(answer.summary):
        yield Problem("uncited_summary", "summary")


def _check_kind(place: str, finding: Finding, evidence: Evidence) -> Iterator[Problem]:
    if not finding.evidence:
        yield Problem("missing_evidence", place)
    bases = {
        item.basis
        for name in finding.evidence
        if isinstance(item := evidence.items.get(name), Fact | Series)
    }
    if (finding.kind == "observed" and bases - {"observed"}) or (
        finding.kind == "forecast_context" and "forecast" not in bases
    ):
        yield Problem("wrong_kind", place)
    if finding.kind == "hypothesis" and not (finding.limits and finding.would_help):
        yield Problem("missing_alternative", place)


# Structure


def _read(value: object) -> Answer:
    """Read the known fields. A model can add one, or leave out one that may be empty."""
    if not isinstance(value, dict):
        raise ValueError("no object")
    values = cast(dict[str, Any], value)
    findings: list[Finding] = []
    cited = list(_names(values.get("evidence", [])))
    for item in _list(values["findings"], MAX_FINDINGS):
        found = _finding(item)
        findings.append(found)
        cited += _placeholders(found.limits, found.would_help)
    summary = _text(values["summary"])
    cannot_conclude = _text(values.get("cannot_conclude", ""))
    steps = values.get("next_steps", [])
    next_steps = [_text(item) for item in _list([steps] if isinstance(steps, str) else steps)]
    next_steps = [step for step in next_steps if step]
    if len(next_steps) > MAX_STEPS:
        raise ValueError("too many steps")
    cited += _placeholders(summary, cannot_conclude, *next_steps)
    return Answer(
        summary,
        tuple(dict.fromkeys(cited)),
        tuple(findings),
        cannot_conclude,
        tuple(next_steps),
        _optional(values.get("rule_template")),
        _optional(values.get("rule_node")),
    )


def fields(answer: Answer) -> dict[str, Any]:
    """Write an answer with exactly the fields of the schema, whatever the model sent."""
    return {
        "summary": answer.summary,
        "evidence": list(answer.evidence),
        "findings": [
            {
                "kind": finding.kind,
                "text": finding.text,
                "evidence": list(finding.evidence),
                "limits": finding.limits,
                "would_help": finding.would_help,
            }
            for finding in answer.findings
        ],
        "cannot_conclude": answer.cannot_conclude,
        "next_steps": list(answer.next_steps),
        "rule_template": answer.rule_template,
        "rule_node": answer.rule_node,
    }


def _finding(value: object) -> Finding:
    if not isinstance(value, dict):
        raise ValueError("no object")
    values = cast(dict[str, Any], value)
    if values["kind"] not in KINDS:
        raise ValueError("unknown kind")
    text = _text(values["text"])
    if not text:
        raise ValueError("missing text")
    return Finding(
        values["kind"],
        text,
        tuple(dict.fromkeys([*_names(values.get("evidence", [])), *_placeholders(text)])),
        _text(values.get("limits", "")),
        _text(values.get("would_help", "")),
    )


def _placeholders(*texts: str) -> list[str]:
    """A placeholder cites its evidence by itself, whether or not the model also listed it."""
    return [
        name
        for text in texts
        for name in (
            *(match[1] for match in PLACEHOLDER.finditer(text)),
            *(match[1] for match in REFERENCE.finditer(text)),
        )
    ]


ANSWER_FIELDS = (
    "summary",
    "evidence",
    "findings",
    "cannot_conclude",
    "next_steps",
    "rule_template",
    "rule_node",
)


def _list(value: object, limit: int = MAX_CITED) -> list[Any]:
    if not isinstance(value, list) or len(cast(list[Any], value)) > limit:
        raise ValueError("unexpected list")
    return cast(list[Any], value)


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("unexpected text")
    # A line break changes nothing for a reader. Any other control character is refused.
    text = " ".join(value.split())
    if len(text) > MAX_TEXT or not text.isprintable():
        raise ValueError("unexpected text")
    return text


def _optional(value: object) -> str | None:
    return None if value is None else _text(value) or None


def _names(value: object) -> tuple[str, ...]:
    names = _list(value, MAX_CITED)
    if any(not isinstance(name, str) or not re.fullmatch(r"E[1-9]\d{0,3}", name) for name in names):
        raise ValueError("unexpected evidence")
    return tuple(dict.fromkeys(names))
