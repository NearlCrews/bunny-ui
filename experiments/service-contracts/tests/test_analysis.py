from datetime import UTC, datetime, timedelta

import pytest
from bunnyui_contract_spike.analysis import (
    Answer,
    Direction,
    EvidenceBundle,
    Fact,
    Finding,
    QueryScope,
    TimeWindow,
    ToolRequest,
)
from pydantic import ValidationError

NOW = datetime(2026, 12, 23, tzinfo=UTC)
WINDOW = TimeWindow(start=NOW - timedelta(hours=1), end=NOW)
SCOPE = QueryScope(network_ids=("network-a",), source_ids=("source-a",), cutoff=NOW, window=WINDOW)


def fact(**overrides: object) -> Fact:
    fields: dict[str, object] = {
        "id": "E1",
        "network_id": "network-a",
        "source_id": "source-a",
        "metric": "reported_snr",
        "unit": "dB",
        "value": 0.0,
        "sample_count": 1,
        "direction": Direction(transmitter="node-a", receiver="node-b", reporter="node-b"),
        "window": WINDOW,
        "provenance": "neighbor_report",
        "derivation": "Latest received neighbor report; synthetic fixture",
    }
    return Fact.model_validate(fields | overrides)


def bundle(*facts: Fact) -> EvidenceBundle:
    return EvidenceBundle(run_id="run-1", scope=SCOPE, facts=facts, coverage_gaps=("Fixture only",))


def test_zero_snr_is_evidence_and_citations_are_local() -> None:
    evidence = bundle(fact())
    assert evidence.facts[0].value == 0
    answer = Answer(
        findings=(
            Finding(
                kind="observed",
                statement="The receiver reported zero dB SNR.",
                evidence_ids=("E1",),
                limitations=("One report does not establish packet loss.",),
            ),
        )
    )
    answer.validate_references(evidence)
    with pytest.raises(ValueError, match="outside"):
        answer.validate_references(bundle())


@pytest.mark.parametrize(
    "overrides",
    [
        {"source_id": "unauthorized"},
        {"network_id": "unauthorized"},
        {"window": TimeWindow(start=NOW, end=NOW + timedelta(minutes=1))},
    ],
)
def test_out_of_scope_evidence_is_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="outside"):
        bundle(fact(**overrides))


def test_duplicate_citation_ids_are_ambiguous() -> None:
    with pytest.raises(ValidationError, match="unique"):
        bundle(fact(), fact(value=3.5))


def test_evidence_and_answer_text_have_payload_limits() -> None:
    with pytest.raises(ValidationError):
        EvidenceBundle(run_id="run-1", scope=SCOPE, facts=(), coverage_gaps=("x" * 1001,))
    with pytest.raises(ValidationError):
        Finding(
            kind="observed",
            statement="A synthetic observation.",
            evidence_ids=("E1",),
            limitations=("x" * 1001,),
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"value": float("nan")},
        {"value": float("inf")},
        {"direction": None},
        {"direction": Direction(transmitter="node-a", receiver="node-b", reporter="node-c")},
        {"sample_count": 0},
        {"unit": "ratio"},
        {"metric": "response_rate", "unit": "ratio", "provenance": "eligible_command_attempts"},
    ],
)
def test_unusable_or_misleading_metrics_are_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        fact(**overrides)


def test_response_rate_requires_matching_attempt_denominator() -> None:
    rate = fact(
        metric="response_rate",
        unit="ratio",
        provenance="eligible_command_attempts",
        value=0.5,
        sample_count=2,
        denominator=4,
    )
    assert rate.value == 0.5
    with pytest.raises(ValidationError, match="numerator"):
        fact(**(rate.model_dump() | {"value": 0.9}))
    assert fact(**(rate.model_dump() | {"value": 0, "sample_count": 0})).value == 0


def test_tools_do_not_accept_actions_or_arbitrary_queries() -> None:
    with pytest.raises(ValidationError):
        ToolRequest.model_validate({"tool": "send_message", "scope": SCOPE})
    with pytest.raises(ValidationError):
        ToolRequest.model_validate({"tool": "get_mesh_snapshot", "scope": SCOPE, "sql": "SELECT 1"})
    with pytest.raises(ValidationError):
        ToolRequest(tool="get_mesh_snapshot", scope=SCOPE, limit=501)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("days", [0, -1, 91])
def test_query_windows_are_finite(days: int) -> None:
    with pytest.raises(ValidationError):
        TimeWindow(start=NOW, end=NOW + timedelta(days=days))


def test_naive_time_and_future_evidence_are_rejected() -> None:
    with pytest.raises(ValidationError):
        TimeWindow(start=NOW.replace(tzinfo=None), end=NOW)
    with pytest.raises(ValidationError, match="cutoff"):
        QueryScope(
            network_ids=("network-a",),
            source_ids=("source-a",),
            cutoff=NOW - timedelta(minutes=1),
            window=WINDOW,
        )
