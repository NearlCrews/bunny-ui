"""One installation with a question service, its processes, and a provider that records."""

import json
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from threading import Event, Lock
from typing import Any
from uuid import uuid4

from bunnyui.domain.analysis_runs import (
    MICRO,
    Budgets,
    KeyState,
    KeyStatus,
    ModelError,
    Reply,
    Run,
)
from bunnyui.domain.auth import Principal, digest
from bunnyui.domain.observations import utc_now
from bunnyui.domain.workspace import TimeRange
from bunnyui.runtime.analysis_worker import AnalysisWorker
from bunnyui.runtime.model_sender import ModelSender
from bunnyui.security.passwords import Argon2Passwords
from bunnyui.security.secret_fingerprints import HmacSecretFingerprinter
from bunnyui.security.secrets import (
    HpkeSecretOpener,
    HpkeSecretSealer,
    MappingPrivateKeys,
    generate_key_pair,
)
from bunnyui.services.analysis_runs import Question, QuestionService
from bunnyui.services.analysis_settings import AnalysisSettingsService
from bunnyui.services.analytics import AnalyticsService
from bunnyui.services.auth import AuthService
from bunnyui.storage.analysis_runs import PostgresAnalysisRepository
from bunnyui.storage.analysis_tables import AnalysisSpendRow
from bunnyui.storage.analytics import PostgresAnalyticsRepository
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.auth_tables import SessionRow
from bunnyui.storage.database import Database
from bunnyui.storage.model_requests import PostgresModelRequests
from bunnyui_fixture.model import ScriptedModel
from sqlalchemy import select

from backend.tests.history_api.support import SETUP, Harness, open_harness

KEY = "sk-or-v1-" + "f1c7" * 16
USABLE = KeyStatus(KeyState.USABLE, 25 * MICRO, 25 * MICRO, "monthly", None, False)


class Clock:
    def __init__(self) -> None:
        self.now = utc_now()

    def __call__(self) -> datetime:
        return self.now

    def forward(self, **values: float) -> None:
        self.now += timedelta(**values)


def past_october(now: datetime, *, day: int, hour: int, minute: int) -> datetime:
    """Return an October UTC time before `now`, keeping sessions created at `now` valid."""
    candidate = now.replace(month=10, day=day, hour=hour, minute=minute, second=0, microsecond=0)
    if candidate > now - timedelta(days=5):
        candidate = candidate.replace(year=candidate.year - 1)
    return candidate


type Answering = Callable[[dict[str, Any]], Reply | ModelError]


class Recorder:
    """A provider that keeps every text it received, and answers from a list."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        self.keys: list[str] = []
        self.replies: list[Reply | ModelError | Exception | Answering] = []
        self.status = USABLE
        # A test clears this to hold back an answer.
        self.answers = Event()
        self.answers.set()
        # The requests that wait for an answer at this moment. Each one ends after 30 seconds.
        self.silent = 0
        self._lock = Lock()

    def open(self, key: str) -> Recorder:
        self.keys.append(key)
        return self

    def send(self, payload: str) -> Reply:
        with self._lock:
            self.seen.append(payload)
            reply = self.replies.pop(0) if self.replies else answered()
            self.silent += 1
        self.answers.wait(30)
        with self._lock:
            self.silent -= 1
        found = reply(json.loads(payload)) if callable(reply) else reply
        if isinstance(found, Exception):
            raise found
        return found

    def key_status(self) -> KeyStatus:
        return self.status


def called(*calls: tuple[str, object], cost: int | None = 1_000, **message: Any) -> Reply:
    """Return a reply with these tool calls, as a provider sends them."""
    listed = [
        {
            "id": f"toolu_{index}",
            "type": "function",
            "function": {
                "name": name,
                "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments),
            },
        }
        for index, (name, arguments) in enumerate(calls)
    ]
    return Reply({"tool_calls": listed, **message}, cost, 2_000, 100, None, "Fictional host", "gen")


def answer(**changes: Any) -> dict[str, Any]:
    return {
        "summary": "The sources heard [[E1]] nodes.",
        "evidence": ["E1"],
        "findings": [],
        "cannot_conclude": "A node that was not heard can still work.",
        "next_steps": [],
        "rule_template": None,
        "rule_node": None,
        **changes,
    }


def answered(cost: int | None = 1_000, **changes: Any) -> Reply:
    return called(("submit_answer", answer(**changes)), cost=cost)


def snapshot(**changes: Any) -> tuple[str, dict[str, Any]]:
    return ("get_mesh_snapshot", {"since": None, "until": None, "node": None, **changes})


@dataclass
class Desk:
    harness: Harness
    database: Database
    clock: Clock
    auth: AuthService
    repository: PostgresAnalysisRepository
    questions: QuestionService
    settings: AnalysisSettingsService
    requests: PostgresModelRequests
    opener: HpkeSecretOpener = field(repr=False)
    provider: Recorder = field(default_factory=Recorder)
    window: TimeRange | None = None

    @property
    def owner(self) -> Principal:
        with self.database.session() as session:
            id = session.scalars(select(SessionRow.id)).one()
        return self.auth.standing(f"session:{id}")

    def caller(self, *scopes: str) -> Principal:
        return self.auth.authenticate(self.harness.credential(*scopes)["Authorization"], None)

    @property
    def sender(self) -> ModelSender:
        """A new process that sends, with its own memory."""
        return ModelSender(
            self.requests, lambda: self.opener, self.provider.open, ScriptedModel(), self.clock
        )

    def restart(self) -> Desk:
        """Return new instances of both processes, which know only what is stored."""
        return replace(
            self,
            repository=PostgresAnalysisRepository(self.database, self.clock),
            questions=_questions(self.database, self.auth, self.clock),
            requests=PostgresModelRequests(self.database, self.clock),
        )

    @property
    def worker(self) -> AnalysisWorker:
        return AnalysisWorker(self.questions)

    def configure(self, budgets: Budgets | None = None, *, enabled: bool = True) -> None:
        """Store a key that the provider accepted, and turn the questions on."""
        owner = self.owner
        revision = self.repository.standing().settings.revision
        self.settings.store_key(owner, KEY, revision, str(uuid4()))
        self.requests.report_key(self.requests.sealed_key().revision, USABLE)
        self.limit(budgets or Budgets(), enabled=enabled)

    def limit(self, budgets: Budgets, *, enabled: bool = True) -> None:
        settings = self.repository.standing().settings
        self.settings.save(
            self.owner, settings.revision, enabled, settings.model, budgets, str(uuid4())
        )

    def ask(self, text: str = "Is the mesh healthy?", **changes: Any) -> Question:
        return replace(Question(text, window=self.window), **changes)

    def preview(self, asked: Question | str = "Is the mesh healthy?", by: Any = None) -> Run:
        question = self.ask(asked) if isinstance(asked, str) else asked
        return self.questions.preview(by or self.owner, question)[1]

    def start(self, asked: Question | str = "Is the mesh healthy?", by: Any = None) -> Run:
        caller = by or self.owner
        return self.questions.start(caller, self.preview(asked, caller).id)[1]

    def run(self, id: str, by: Any = None) -> Run:
        return self.questions.run(by or self.owner, id)[1]

    def finish(self, run: Run, by: Any = None) -> Run:
        """Let both processes work until neither has anything to do."""
        sender, worker, stop = self.sender, self.worker, Event()
        for _ in range(20):
            if not sender.send_once(stop) and not worker.run_once():
                return self.run(run.id, by)
        raise AssertionError("the run does not end")

    def spent(self, id: str) -> int | None:
        with self.database.session() as session:
            return session.get_one(AnalysisSpendRow, id).cost


def _questions(database: Database, auth: AuthService, clock: Clock) -> QuestionService:
    return QuestionService(
        PostgresAnalysisRepository(database, clock),
        AnalyticsService(PostgresAnalyticsRepository(database)),
        auth,
        clock,
    )


@contextmanager
def open_desk(database: Database) -> Generator[Desk]:
    clock = Clock()
    public, private = generate_key_pair()
    auth = AuthService(PostgresAuthRepository(database), Argon2Passwords(), digest(SETUP))
    repository = PostgresAnalysisRepository(database, clock)
    questions = _questions(database, auth, clock)
    settings = AnalysisSettingsService(
        repository, HpkeSecretSealer("fictional", public), HmacSecretFingerprinter(b"f" * 32)
    )
    with open_harness(
        database, question_service=questions, analysis_settings_service=settings
    ) as harness:
        yield Desk(
            harness,
            database,
            clock,
            auth,
            repository,
            questions,
            settings,
            PostgresModelRequests(database, clock),
            HpkeSecretOpener(MappingPrivateKeys({"fictional": private})),
        )
