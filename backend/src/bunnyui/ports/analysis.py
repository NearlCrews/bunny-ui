"""What questions to a model need from storage, and from the process that holds the key."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from bunnyui.domain.analysis_evidence import Evidence
from bunnyui.domain.analysis_runs import (
    Budgets,
    KeyStatus,
    ModelError,
    NextStep,
    ProviderSettings,
    Reply,
    Run,
    RunScope,
    Spending,
    Thread,
    ThreadSummary,
    blocked,
)
from bunnyui.domain.auth import Principal
from bunnyui.domain.outbound import Aliases, AliasKind, KnownName
from bunnyui.domain.secrets import SealedSecret


@dataclass(frozen=True)
class Standing:
    """The settings and the use of the budgets at one moment."""

    settings: ProviderSettings
    spending: Spending
    fixture_mode: bool
    at: datetime
    # The disk limit stops optional history, and new evidence is a part of it.
    storage_limited: bool = False
    # A question may ask for weather.
    weather: bool = False

    @property
    def blocked(self) -> str | None:
        """Return why no question can start now."""
        if self.storage_limited:
            return "analysis_storage_limited"
        return blocked(self.settings, self.spending, self.at, fixture_mode=self.fixture_mode)


@dataclass(frozen=True)
class Draft:
    """A question that is ready to leave, with the exact text of its first request."""

    actor_id: str
    question: str
    asked: str
    removed: int
    scope: RunScope
    model: str
    evidence: Evidence
    aliases: Aliases
    # How many aliases the thread had when this draft read it.
    known_aliases: int
    # The position of the last question of the thread that this draft knows, or zero.
    follows: int
    payload: str
    worst_case: int


class AnalysisRepository(Protocol):
    def standing(self) -> Standing: ...

    def names(self) -> tuple[KnownName, ...]: ...

    def labels(self, aliases: Aliases) -> dict[tuple[AliasKind, str], str]: ...

    def threads(self, owner: str) -> tuple[ThreadSummary, ...]: ...

    def thread(self, owner: str, thread_id: str) -> Thread: ...

    def run(self, owner: str, run_id: str) -> tuple[Thread, Run]: ...

    def delete_thread(self, owner: str, thread_id: str, actor: str) -> None: ...

    def draft(self, owner: str, thread_id: str | None, draft: Draft) -> Run: ...

    def start(self, owner: str, run_id: str, actor: str) -> Run: ...

    def cancel(self, owner: str, run_id: str, actor: str) -> Run: ...

    def claim(self) -> tuple[Thread, Run] | None: ...

    def advance(self, run: Run, step: NextStep) -> bool: ...

    def expire(self) -> int: ...

    def restore(self) -> None: ...

    def save_settings(
        self,
        revision: int,
        enabled: bool,
        model: str,
        budgets: Budgets,
        actor: str,
        request_key: str,
    ) -> ProviderSettings: ...

    def store_key(
        self, secret: SealedSecret | None, fingerprint: str, revision: int, actor: str, key: str
    ) -> ProviderSettings: ...


class Access(Protocol):
    def standing(self, actor: str) -> Principal: ...


# The process that holds the key


@dataclass(frozen=True)
class ModelRequest:
    run_id: str
    number: int
    payload: str
    fixture_mode: bool


@dataclass(frozen=True)
class SealedProviderKey:
    revision: int
    state: str
    secret: SealedSecret | None = None
    checked_at: datetime | None = None


class ModelRequests(Protocol):
    def next_request(self) -> ModelRequest | None: ...

    def permit(self, request: ModelRequest) -> SealedProviderKey:
        """Return the key for one attempt, or raise a ModelError when it must not leave."""
        ...

    def record(self, request: ModelRequest, result: Reply | ModelError) -> None: ...

    def recover(self) -> int: ...

    def sealed_key(self) -> SealedProviderKey: ...

    def report_key(self, revision: int, status: KeyStatus) -> None: ...


class ModelProvider(Protocol):
    """One configured model host. It sends the text that it receives, and nothing else."""

    def send(self, payload: str) -> Reply: ...

    def key_status(self) -> KeyStatus: ...


type OpenProvider = Callable[[str], ModelProvider]
