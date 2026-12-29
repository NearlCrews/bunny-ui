"""Bounded, read-only tool inputs and immutable, locally cited evidence."""

from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat, model_validator

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,95}$")]
BoundedText = Annotated[str, Field(min_length=1, max_length=1000)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReadTool(StrEnum):
    SNAPSHOT = "get_mesh_snapshot"
    LINK_HISTORY = "get_link_history"
    COMPARE = "compare_periods"
    CHANGES = "get_change_events"
    PATTERNS = "get_activity_patterns"
    WEATHER = "get_weather_context"
    EVIDENCE = "get_evidence"


class TimeWindow(Contract):
    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def bounded(self) -> Self:
        seconds = (self.end - self.start).total_seconds()
        if not 0 < seconds <= 90 * 24 * 3600:
            raise ValueError("Window must be positive and at most 90 days")
        return self


class QueryScope(Contract):
    network_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=32)
    source_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=64)
    cutoff: AwareDatetime
    window: TimeWindow

    @model_validator(mode="after")
    def fixed_cutoff(self) -> Self:
        if self.window.end > self.cutoff:
            raise ValueError("Evidence cannot include observations beyond the pinned cutoff")
        return self


class ToolRequest(Contract):
    tool: ReadTool
    scope: QueryScope
    limit: int = Field(default=100, ge=1, le=500)
    deadline_ms: int = Field(default=2000, ge=1, le=5000)


class Direction(Contract):
    transmitter: Identifier
    receiver: Identifier
    reporter: Identifier


class Fact(Contract):
    id: Identifier
    network_id: Identifier
    source_id: Identifier
    metric: Literal["reported_snr", "reception_count", "response_rate"]
    unit: Literal["dB", "count", "ratio"]
    value: FiniteFloat
    sample_count: int = Field(ge=0)
    denominator: int | None = Field(default=None, ge=1)
    direction: Direction | None = None
    window: TimeWindow
    provenance: Literal["neighbor_report", "local_reception", "eligible_command_attempts"]
    derivation: str = Field(min_length=1, max_length=160)

    @model_validator(mode="after")
    def metric_semantics(self) -> Self:
        expected = {
            "reported_snr": ("dB", "neighbor_report"),
            "reception_count": ("count", "local_reception"),
            "response_rate": ("ratio", "eligible_command_attempts"),
        }
        if (self.unit, self.provenance) != expected[self.metric]:
            raise ValueError("Metric unit or provenance mismatch")
        if self.metric == "reported_snr" and self.direction is None:
            raise ValueError("Reported SNR requires directional evidence")
        if self.metric == "reported_snr":
            if self.sample_count == 0:
                raise ValueError("Reported SNR requires at least one sample")
            if self.direction is not None and self.direction.reporter != self.direction.receiver:
                raise ValueError("Neighbor report receiver must be the reporter")
        if self.metric == "reception_count" and (self.value < 0 or not self.value.is_integer()):
            raise ValueError("Reception count must be a nonnegative integer")
        if self.metric == "response_rate":
            if self.denominator is None or not 0 <= self.value <= 1:
                raise ValueError("A response rate requires eligible attempts and a bounded ratio")
            if self.sample_count > self.denominator:
                raise ValueError("Responses cannot exceed eligible attempts")
            if abs(self.value - self.sample_count / self.denominator) > 1e-9:
                raise ValueError("Response rate does not match its numerator and denominator")
        return self


class EvidenceBundle(Contract):
    schema_version: Literal["0.1"] = "0.1"
    run_id: Identifier
    scope: QueryScope
    method_version: Literal["synthetic-contract-v1"] = "synthetic-contract-v1"
    facts: tuple[Fact, ...] = Field(max_length=500)
    coverage_gaps: tuple[BoundedText, ...] = Field(max_length=32)

    @model_validator(mode="after")
    def scoped_facts(self) -> Self:
        seen: set[str] = set()
        for fact in self.facts:
            if fact.id in seen:
                raise ValueError("Evidence IDs must be unique")
            seen.add(fact.id)
            if (
                fact.network_id not in self.scope.network_ids
                or fact.source_id not in self.scope.source_ids
                or fact.window.start < self.scope.window.start
                or fact.window.end > self.scope.window.end
            ):
                raise ValueError("Fact is outside the pinned scope")
        return self


class Finding(Contract):
    kind: Literal["observed", "association", "hypothesis", "forecast_context"]
    statement: str = Field(min_length=1, max_length=1000)
    evidence_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=16)
    limitations: tuple[BoundedText, ...] = Field(min_length=1, max_length=16)


class Answer(Contract):
    findings: tuple[Finding, ...] = Field(min_length=1, max_length=16)

    def validate_references(self, evidence: EvidenceBundle) -> None:
        available = {fact.id for fact in evidence.facts}
        if any(set(finding.evidence_ids) - available for finding in self.findings):
            raise ValueError("Answer cites evidence outside this authorized bundle")


# Prose groundedness and causality still need evaluation. Schema validation is not a truth test.
