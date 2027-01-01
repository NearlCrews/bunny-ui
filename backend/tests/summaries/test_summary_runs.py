"""Exercise the two database roles with a recording provider and a controlled clock."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from json import dumps, loads
from threading import Barrier, Event
from uuid import uuid4

import pytest
from bunnyui.domain.analysis_runs import (
    OWNER,
    KeyStatus,
    ModelError,
    Reply,
    Spending,
    SpendingPurpose,
)
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.command_routing import Operation
from bunnyui.domain.commands import CommandEvidence, CommandState, EvidenceKind
from bunnyui.domain.messages import ConversationKind
from bunnyui.domain.rule_definition import IntervalTrigger
from bunnyui.domain.summaries import (
    PreparedSummary,
    PreparedSummaryRequest,
    SummaryDefinition,
    SummaryKind,
    SummaryState,
    SummaryWork,
)
from bunnyui.ports.secrets import SecretOpener
from bunnyui.runtime.model_sender import ModelSender
from bunnyui.runtime.summary_worker import SummaryWorker
from bunnyui.storage.accounts import Account
from bunnyui.storage.analysis_endings import end_restored
from bunnyui.storage.analysis_spending import read_spending
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.auth_tables import CredentialRow, OwnerRow
from bunnyui.storage.command_codec import encode_evidence
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.database import Database
from bunnyui.storage.message_maintenance import sweep_messages
from bunnyui.storage.message_tables import ConversationRow, MessageRow, MessageTextRow
from bunnyui.storage.messages import PostgresMessageRepository
from bunnyui.storage.model_requests import LOST_AFTER
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.retention_tables import StoragePressureRow
from bunnyui.storage.rule_tables import RuleRuntimeRow
from bunnyui.storage.source_tables import NetworkRow
from bunnyui.storage.summaries import PostgresSummaries
from bunnyui.storage.summary_conversations import read_conversations
from bunnyui.storage.summary_endings import sweep_finalized_summaries
from bunnyui.storage.summary_requests import PostgresSummaryRequests
from bunnyui.storage.summary_sharing import PostgresSummarySharing, permitted_message_ids
from bunnyui.storage.summary_tables import SummaryRequestRow, SummaryRunRow, SummarySettingsRow
from bunnyui_fixture.summary_model import ScriptedSummaryModel
from sqlalchemy import select

from backend.tests.process_accounts import Accounts

pytestmark = pytest.mark.integration
START = datetime(2026, 12, 29, 8, tzinfo=UTC)
PAYLOAD = '{"message":"Fictional mesh traffic rose."}'
PREPARED = PreparedSummary((PreparedSummaryRequest(PAYLOAD, 100),))
ADMIN = Principal("fixture", "session", "fixture", frozenset({"admin", "messages:read"}))


class Clock:
    now = START

    def __call__(self) -> datetime:
        return self.now


class RecordingProvider:
    def __init__(self) -> None:
        self.payloads: list[str] = []

    def send(self, payload: str) -> Reply:
        self.payloads.append(payload)
        return Reply({"content": "Three fictional packets"}, cost=35)

    def key_status(self) -> KeyStatus:
        raise AssertionError("fictional runs do not use a provider key")


def no_key() -> SecretOpener:
    raise AssertionError("fictional runs do not open a key")


@pytest.fixture
def clock(database: Database) -> Clock:
    with database.session() as session:
        session.get_one(RuntimeState, 1).fixture_mode = True
        session.add(OwnerRow(id=1, username="fixture", password_hash="unused", created_at=START))
    return Clock()


def decks(
    database: Database, process_accounts: Accounts, clock: Clock
) -> tuple[PostgresSummaries, PostgresSummaryRequests]:
    app = process_accounts.database(database.engine, Account.APP)
    connectors = process_accounts.database(database.engine, Account.CONNECTORS)
    return PostgresSummaries(app, clock), PostgresSummaryRequests(connectors, clock)


def add_schedule(app: PostgresSummaries) -> str:
    schedule = app.create(
        OWNER, SummaryDefinition("Fixture", SummaryKind.HEALTH, IntervalTrigger(3600))
    )
    enabled = app.set_enabled(schedule.id, OWNER, schedule.revision, True)
    assert enabled.next_at == START + timedelta(hours=1)
    return schedule.id


def test_one_model_call_and_one_cost_for_concurrent_claims(
    database: Database, process_accounts: Accounts, clock: Clock
) -> None:
    app, requests = decks(database, process_accounts, clock)
    other, _ = decks(database, process_accounts, clock)
    id = add_schedule(app)
    clock.now += timedelta(hours=1)
    ready = Barrier(2)

    def claim(repo: PostgresSummaries) -> SummaryWork | None:
        ready.wait(timeout=10)
        return repo.claim_due()

    with ThreadPoolExecutor(max_workers=2) as pool:
        work = [item for item in pool.map(claim, (app, other)) if item is not None]
    assert len(work) == 1
    assert work[0].period.since == START and work[0].period.until == clock.now
    app.prepare(work[0], PREPARED)
    with database.session() as session:
        assert read_spending(session, clock.now, SpendingPurpose.SUMMARY) == Spending(100, 100)
        assert read_spending(session, clock.now) == Spending()
    provider = RecordingProvider()
    sender = ModelSender(requests, no_key, None, provider, clock)
    assert sender.send_once(Event())
    assert not sender.send_once(Event())
    assert provider.payloads == [PAYLOAD]
    app.finish(work[0].run_id, {"overview": "Three fictional packets"})
    assert app.history(id, OWNER)[0].state is SummaryState.COMPLETED
    with database.session() as session:
        assert read_spending(session, clock.now, SpendingPurpose.SUMMARY) == Spending(35, 35)


def test_a_restarted_schedule_waits_for_sources_and_combines_missed_periods(
    database: Database, process_accounts: Accounts, clock: Clock
) -> None:
    app, _ = decks(database, process_accounts, clock)
    id = add_schedule(app)
    clock.now += timedelta(hours=9, minutes=21)
    restarted, requests = decks(database, process_accounts, clock)
    assert restarted.claim_due() is None
    clock.now += timedelta(minutes=10)
    work = restarted.claim_due()
    assert work is not None
    assert work.period.since == START and work.period.until == clock.now
    assert work.schedule.next_at == START + timedelta(hours=10)
    restarted.prepare(work, PreparedSummary())
    assert restarted.claim_due() is None and requests.next_request() is None
    assert [run.state for run in restarted.history(id, OWNER)] == [SummaryState.EMPTY]


def test_budget_wait_keeps_the_whole_period_for_later(
    database: Database, process_accounts: Accounts, clock: Clock
) -> None:
    app, requests = decks(database, process_accounts, clock)
    id = add_schedule(app)
    with database.session() as session:
        session.get_one(SummarySettingsRow, 1).month_limit = 99
    clock.now += timedelta(hours=1)
    work = app.claim_due()
    assert work is not None
    app.prepare(work, PREPARED)
    assert requests.next_request() is None
    assert app.history(id, OWNER)[0].code == "summary_budget_exhausted"
    clock.now += timedelta(hours=1)
    retry = app.claim_due()
    assert retry is not None
    assert retry.period.since == START and retry.period.until == clock.now


def test_a_lost_request_is_never_sent_again_and_keeps_its_cost(
    database: Database, process_accounts: Accounts, clock: Clock
) -> None:
    app, requests = decks(database, process_accounts, clock)
    id = add_schedule(app)
    clock.now += timedelta(hours=1)
    work = app.claim_due()
    assert work is not None
    app.prepare(work, PREPARED)
    lost = requests.next_request()
    assert lost is not None
    clock.now += LOST_AFTER + timedelta(seconds=1)
    assert requests.recover() == 1
    assert requests.next_request() is None
    requests.record(lost, Reply({"content": "Late reply"}, cost=1))
    app.finish(work.run_id, None)
    run = app.history(id, OWNER)[0]
    assert run.state is SummaryState.FAILED and run.code == "model_outcome_unknown"
    with database.session() as session:
        assert read_spending(session, clock.now, SpendingPurpose.SUMMARY) == Spending(100, 100)


def test_expiring_a_stalled_claim_preserves_its_period(
    database: Database, process_accounts: Accounts, clock: Clock
) -> None:
    app, _ = decks(database, process_accounts, clock)
    id = add_schedule(app)
    clock.now += timedelta(hours=1)
    stalled = app.claim_due()
    assert stalled is not None
    clock.now += timedelta(hours=1)
    assert app.expire_interrupted_work() == 1
    reopened = app.claim_due()
    assert reopened is not None
    assert reopened.period.since == START and reopened.period.until == clock.now
    assert [run.state for run in app.history(id, OWNER)] == [
        SummaryState.PREPARING,
        SummaryState.WAITING,
    ]


def test_restore_disables_the_schedule_and_counts_an_unsent_reservation_in_full(
    database: Database, process_accounts: Accounts, clock: Clock
) -> None:
    app, requests = decks(database, process_accounts, clock)
    id = add_schedule(app)
    clock.now += timedelta(hours=1)
    work = app.claim_due()
    assert work is not None
    app.prepare(work, PREPARED)
    with database.session() as session:
        end_restored(session, clock.now)
        assert read_spending(session, clock.now, SpendingPurpose.SUMMARY) == Spending(100, 100)
    assert requests.next_request() is None
    assert app.history(id, OWNER)[0].code == "summary_restored"
    clock.now += timedelta(hours=1)
    assert app.claim_due() is None


@pytest.mark.parametrize("claimed", [False, True])
def test_credential_revocation_drops_the_prepared_request(
    database: Database, process_accounts: Accounts, clock: Clock, claimed: bool
) -> None:
    app, requests = decks(database, process_accounts, clock)
    with database.session() as session:
        session.add(
            CredentialRow(
                id="fictional",
                name="Fixture",
                token_hash="unused",
                created_at=START,
                scopes=["observe:read", "analysis:use", "analysis:cloud"],
            )
        )
    owner = "credential:fictional"
    schedule = app.create(
        owner, SummaryDefinition("Fixture", SummaryKind.HEALTH, IntervalTrigger(3600))
    )
    app.set_enabled(schedule.id, owner, schedule.revision, True)
    clock.now += timedelta(hours=1)
    work = app.claim_due()
    assert work is not None
    app.prepare(work, PREPARED)
    request = requests.next_request() if claimed else None
    auth = PostgresAuthRepository(process_accounts.database(database.engine, Account.APP))
    auth.revoke_credential("fictional", "fixture", clock.now)
    assert requests.next_request() is None
    if request is not None:
        with pytest.raises(ModelError, match="summary_request_stopped"):
            requests.permit(request)
    with database.session() as session:
        cost = 100 if claimed else 0
        assert read_spending(session, clock.now, SpendingPurpose.SUMMARY) == Spending(cost, cost)


@pytest.mark.parametrize("prepared", [False, True])
def test_credential_expiry_releases_a_claim_even_before_its_deadline(
    database: Database, process_accounts: Accounts, clock: Clock, prepared: bool
) -> None:
    app, requests = decks(database, process_accounts, clock)
    expires_at = START + timedelta(hours=1, seconds=30)
    with database.session() as session:
        session.add(
            CredentialRow(
                id="expires",
                name="Fixture",
                token_hash="unused",
                created_at=START,
                expires_at=expires_at,
                scopes=["observe:read", "analysis:use", "analysis:cloud"],
            )
        )
    owner = "credential:expires"
    schedule = app.create(
        owner, SummaryDefinition("Fixture", SummaryKind.HEALTH, IntervalTrigger(3600))
    )
    app.set_enabled(schedule.id, owner, schedule.revision, True)
    clock.now += timedelta(hours=1)
    work = app.claim_due()
    assert work is not None
    if prepared:
        app.prepare(work, PREPARED)
    clock.now = expires_at
    if prepared:
        assert app.expire_interrupted_work() == 1
    else:
        app.prepare(work, PREPARED)
    assert requests.next_request() is None and app.claim_due() is None
    with database.session() as session:
        run = session.get_one(SummaryRunRow, work.run_id)
        assert run.state == SummaryState.STOPPED and run.code == "summary_access_changed"
        assert read_spending(session, clock.now, SpendingPurpose.SUMMARY) == Spending()


def test_reading_owned_history_does_not_require_cloud_access(
    database: Database, process_accounts: Accounts, clock: Clock
) -> None:
    app, _ = decks(database, process_accounts, clock)
    with database.session() as session:
        session.add(
            CredentialRow(
                id="reader",
                name="Fixture reader",
                token_hash="unused",
                created_at=START,
                scopes=["observe:read", "analysis:use", "analysis:cloud"],
            )
        )
    owner = "credential:reader"
    schedule = app.create(
        owner, SummaryDefinition("Fixture", SummaryKind.HEALTH, IntervalTrigger(3600))
    )
    with database.session() as session:
        session.get_one(CredentialRow, "reader").scopes = ["observe:read", "analysis:use"]
    assert app.history(schedule.id, owner) == ()
    with pytest.raises(AuthError, match="permission_denied"):
        app.set_enabled(schedule.id, owner, schedule.revision, True)


def add_fixture_channel(database: Database, id: str = "fictional-channel") -> None:
    with database.session() as session:
        session.add(
            ConversationRow(
                id=id,
                network_id="fictional-net",
                kind="channel",
                channel=id,
                store_text=True,
                revision=1,
                latest_at=START,
            )
        )
    add_fixture_message(database, id, id.replace("channel", "message"), START)


def add_fixture_message(
    database: Database,
    conversation: str,
    id: str,
    at: datetime,
    *,
    network: str = "fictional-net",
    body: str | None = "Three fictional packets",
    ingest_class: str = "live",
    packet: int | None = None,
    reply_to: int | None = None,
    tapback: bool = False,
) -> None:
    with database.session() as session:
        session.add(
            MessageRow(
                id=id,
                conversation_id=conversation,
                network_id=network,
                sender_id="!1234abcd",
                at=at,
                origin="radio",
                outgoing=False,
                counts_as_unread=True,
                text_state="stored" if body is not None else "not_stored",
                conflicting=False,
                packet_id=packet,
                reply_to=reply_to,
                tapback=tapback,
                verified=False,
                receptions=[{"ingest_class": ingest_class}],
            )
        )
        if body is not None:
            session.flush()
            session.add(MessageTextRow(message_id=id, body=body))


@pytest.mark.parametrize(
    "when",
    ["queued", "asking", "completed", "expires", "shortened", "changed", "unshared", "unstored"],
)
def test_deleting_the_message_removes_the_payload_reply_and_summary_in_the_same_transaction(
    database: Database, process_accounts: Accounts, clock: Clock, when: str
) -> None:
    add_fixture_channel(database)
    app, requests = decks(database, process_accounts, clock)
    sharing = PostgresSummarySharing(process_accounts.database(database.engine, Account.APP), clock)
    sharing.save(ADMIN, ConversationKind.CHANNEL, "fictional-channel", 0, True)
    schedule = app.create(
        OWNER,
        SummaryDefinition(
            "Fixture", SummaryKind.CHANNELS, IntervalTrigger(3600), ("fictional-channel",)
        ),
    )
    app.set_enabled(schedule.id, OWNER, schedule.revision, True)
    clock.now += timedelta(hours=1)
    work = app.claim_due()
    assert work is not None
    prepared = read_conversations(
        process_accounts.database(database.engine, Account.APP), work, clock.now
    )
    assert len(prepared.requests) == 1
    assert prepared.requests[0].messages == ("fictional-message",)
    assert "Three fictional packets" in prepared.requests[0].payload
    if when == "changed":
        with database.session() as session:
            session.get_one(MessageTextRow, "fictional-message").body = "Two fictional packets"
        app.prepare(work, prepared)
        assert requests.next_request() is None
        assert app.history(schedule.id, OWNER)[0].code == "summary_text_changed"
        return
    app.prepare(work, prepared)
    if when in {"unshared", "unstored"}:
        if when == "unshared":
            sharing.save(ADMIN, ConversationKind.CHANNEL, "fictional-channel", 1, False)
        else:
            message_store = PostgresMessageRepository(
                process_accounts.database(database.engine, Account.APP), clock
            )
            message_store.store_channel(
                "fictional-channel", 1, False, OWNER, "fixture", "stop-storing-text"
            )
        assert requests.next_request() is None
        reason = "summary_sharing_off" if when == "unshared" else "summary_storage_off"
        run = app.history(schedule.id, OWNER)[0]
        assert run.state is SummaryState.STOPPED and run.code == reason
        return
    cost = {
        "queued": 0,
        "asking": prepared.requests[0].worst_case,
        "completed": 35,
        "expires": 35,
        "shortened": 35,
    }[when]
    sent = requests.next_request() if when != "queued" else None
    if when in {"completed", "expires", "shortened"}:
        assert sent is not None
        reply = dumps(
            {
                "points": [
                    {"kind": "overview", "text": "Three fictional packets", "messages": ["M1"]}
                ]
            }
        )
        requests.record(sent, Reply({"content": reply}, cost=35))
        app.finish_conversations(work.run_id)
        assert app.history(schedule.id, OWNER)[0].state is SummaryState.COMPLETED
    if when == "shortened":
        clock.now = START + timedelta(days=8)
        repository = PostgresMessageRepository(
            process_accounts.database(database.engine, Account.APP), clock
        )
        assert repository.store_retention(0, 7, "fixture", "shorten-text").days == 7
        assert app.history(schedule.id, OWNER)[0].state is SummaryState.EXPIRED
        with database.session() as session:
            run = session.get_one(SummaryRunRow, work.run_id)
            assert run.expires_at == START + timedelta(days=7)
            assert session.get(MessageTextRow, "fictional-message") is not None
        assert repository.store_retention(1, 60, "fixture", "lengthen-text").days == 60
        assert app.history(schedule.id, OWNER)[0].state is SummaryState.EXPIRED
        with process_accounts.database(database.engine, Account.WORKER).session() as session:
            sweep_messages(session, clock.now)
    elif when == "expires":
        with process_accounts.database(database.engine, Account.WORKER).session() as session:
            sweep_messages(session, START + timedelta(days=30))
    else:
        message_store = PostgresMessageRepository(
            process_accounts.database(database.engine, Account.APP), clock
        )
        message_store.delete_message("fictional-message", "fixture", "remove-covered-message")
    if when == "asking":
        assert sent is not None
        with pytest.raises(ModelError, match="summary_request_stopped"):
            requests.permit(sent)
        requests.record(sent, Reply({"content": "Late summary"}, cost=1))
    assert requests.next_request() is None
    expected = SummaryState.EXPIRED if when in {"expires", "shortened"} else SummaryState.DELETED
    assert app.history(schedule.id, OWNER)[0].state is expected
    with database.session() as session:
        assert session.get(MessageTextRow, "fictional-message") is None
        assert session.scalar(select(SummaryRequestRow)) is None
        assert session.get_one(SummaryRunRow, work.run_id).result is None
        cost_day = START + timedelta(hours=1) if when == "shortened" else clock.now
        assert read_spending(session, cost_day, SpendingPurpose.SUMMARY) == Spending(cost, cost)


def test_sharing_windows_exclude_the_gap_and_remain_off_until_explicitly_enabled(
    database: Database, process_accounts: Accounts, clock: Clock
) -> None:
    with database.session() as session:
        session.add(
            ConversationRow(
                id="camp",
                network_id="fixture-net",
                kind="channel",
                channel="Camp",
                store_text=True,
                revision=1,
                latest_at=START,
            )
        )
    app = process_accounts.database(database.engine, Account.APP)
    sharing = PostgresSummarySharing(app, clock)
    definition = SummaryDefinition(
        "Fixture", SummaryKind.CHANNELS, IntervalTrigger(3600), ("camp",)
    )

    def allowed(at: datetime, ingest_class: str = "live") -> bool:
        fixture = str(uuid4())
        add_fixture_message(database, "camp", fixture, at, ingest_class=ingest_class)
        with app.session() as session:
            return fixture in permitted_message_ids(session, definition, [fixture])

    assert not allowed(START)
    assert sharing.save(ADMIN, ConversationKind.CHANNEL, "camp", 0, True).revision == 1
    assert allowed(START) and not allowed(START - timedelta(seconds=1))
    assert not allowed(START, "retained")
    clock.now += timedelta(hours=1)
    assert sharing.save(ADMIN, ConversationKind.CHANNEL, "camp", 1, False).revision == 2
    assert not allowed(START)
    clock.now += timedelta(hours=1)
    assert sharing.save(ADMIN, ConversationKind.CHANNEL, "camp", 2, True).revision == 3
    assert allowed(START) and allowed(clock.now)
    assert not allowed(START + timedelta(minutes=90))


def test_direct_sharing_is_independent_for_each_network(
    database: Database, process_accounts: Accounts, clock: Clock
) -> None:
    with database.session() as session:
        for name in ("north", "south"):
            session.add(NetworkRow(id=name, name=name, protocol="meshtastic"))
            session.add(
                ConversationRow(
                    id=f"{name}-direct",
                    network_id=name,
                    kind="direct",
                    first_node_id="!1234abcd",
                    second_node_id="!2345abcd",
                    store_text=False,
                    revision=1,
                    latest_at=START,
                )
            )
    app = process_accounts.database(database.engine, Account.APP)
    sharing = PostgresSummarySharing(app, clock)
    sharing.save(ADMIN, ConversationKind.DIRECT, "south", 0, True)
    definition = SummaryDefinition("Fixture", SummaryKind.DIRECT, IntervalTrigger(3600))
    for name in ("north", "south"):
        fixture = f"{name}-delayed"
        add_fixture_message(database, f"{name}-direct", fixture, START, ingest_class="delayed")
        with app.session() as session:
            assert (fixture in permitted_message_ids(session, definition, [fixture])) == (
                name == "south"
            )


def test_runtime_workers_complete_a_scripted_conversation_and_leave_health_for_its_runner(
    database: Database, process_accounts: Accounts, clock: Clock
) -> None:
    app, requests = decks(database, process_accounts, clock)
    health = add_schedule(app)
    add_fixture_channel(database)
    app_db = process_accounts.database(database.engine, Account.APP)
    sharing = PostgresSummarySharing(app_db, clock)
    sharing.save(ADMIN, ConversationKind.CHANNEL, "fictional-channel", 0, True)
    channel = app.create(
        OWNER,
        SummaryDefinition(
            "Fixture", SummaryKind.CHANNELS, IntervalTrigger(3600), ("fictional-channel",)
        ),
    )
    app.set_enabled(channel.id, OWNER, channel.revision, True)
    worker = SummaryWorker(app_db, clock)
    sender = ModelSender(requests, no_key, None, ScriptedSummaryModel(), clock, slots=1)
    clock.now += timedelta(hours=1)
    assert worker.run_once()
    assert app.history(channel.id, OWNER)[0].state is SummaryState.QUEUED
    assert sender.send_once(Event())
    assert worker.run_once()
    run = app.history(channel.id, OWNER)[0]
    assert run.state is SummaryState.COMPLETED and run.covered == 1
    with app_db.session() as session:
        result = session.get_one(SummaryRunRow, run.id).result
        assert result == {
            "sections": [
                {
                    "messages": ["fictional-message"],
                    "points": [
                        {
                            "kind": "overview",
                            "text": "Messages in this section: 1.",
                            "messages": ["fictional-message"],
                        }
                    ],
                }
            ]
        }
        assert read_spending(session, clock.now, SpendingPurpose.SUMMARY) == Spending()
    assert app.history(health, OWNER) == ()
    assert not worker.run_once() and not sender.send_once(Event())


@pytest.mark.parametrize(
    "reason", ["summary_budget_exhausted", "storage_limited", "summary_clock_paused"]
)
def test_a_claimed_request_rechecks_its_conditions_at_send_time(
    database: Database, process_accounts: Accounts, clock: Clock, reason: str
) -> None:
    app, requests = decks(database, process_accounts, clock)
    id = add_schedule(app)
    clock.now += timedelta(hours=1)
    work = app.claim_due()
    assert work is not None
    app.prepare(work, PREPARED)
    request = requests.next_request()
    assert request is not None
    with database.session() as session:
        if reason == "summary_budget_exhausted":
            session.get_one(SummarySettingsRow, 1).month_limit = 99
        elif reason == "storage_limited":
            session.merge(
                StoragePressureRow(
                    id=1,
                    stage="detail_limited",
                    policy_revision=1,
                    checked_at=clock.now,
                    changed_at=clock.now,
                    unknown_probes=[],
                )
            )
        else:
            session.get_one(RuleRuntimeRow, 1).clock_paused_at = clock.now
    with pytest.raises(ModelError, match=reason) as refused:
        requests.permit(request)
    assert not refused.value.charged and not refused.value.sent
    requests.record(request, refused.value)
    app.finish(work.run_id, None)
    run = app.history(id, OWNER)[0]
    assert run.state is SummaryState.WAITING and run.code == reason
    with database.session() as session:
        assert read_spending(session, clock.now, SpendingPurpose.SUMMARY) == Spending()


def channel_schedule(
    database: Database, accounts: Accounts, clock: Clock, channels: tuple[str, ...]
) -> tuple[PostgresSummaries, PostgresSummaryRequests, Database, str]:
    app, requests = decks(database, accounts, clock)
    app_db = accounts.database(database.engine, Account.APP)
    sharing = PostgresSummarySharing(app_db, clock)
    for id in channels:
        sharing.save(ADMIN, ConversationKind.CHANNEL, id, 0, True)
    definition = SummaryDefinition("Fixture", SummaryKind.CHANNELS, IntervalTrigger(3600), channels)
    schedule = app.create(OWNER, definition)
    app.set_enabled(schedule.id, OWNER, schedule.revision, True)
    return app, requests, app_db, schedule.id


@pytest.mark.parametrize("outcome", ["waiting", "charged", "timed_out"])
def test_partial_coverage_keeps_validated_sections_and_retries_only_unsent_conversations(
    database: Database, process_accounts: Accounts, clock: Clock, outcome: str
) -> None:
    channels = ("fictional-channel", "other-channel", "third-channel")
    for channel in channels:
        add_fixture_channel(database, channel)
    app, requests, app_db, schedule = channel_schedule(database, process_accounts, clock, channels)
    clock.now += timedelta(hours=1)
    work = app.claim_due()
    assert work is not None
    prepared = read_conversations(app_db, work, clock.now)
    assert len(prepared.requests) == 3
    app.prepare(work, prepared)
    sent = requests.next_request()
    assert sent is not None
    requests.record(sent, ScriptedSummaryModel().send(sent.payload))
    attempt = requests.next_request()
    assert attempt is not None
    if outcome == "timed_out":
        clock.now += timedelta(minutes=50)
        assert app.expire_interrupted_work() == 1
    else:
        error = (
            ModelError("model_database_unavailable", sent=False, charged=False)
            if outcome == "waiting"
            else ModelError("test_provider_problem", sent=True, charged=True)
        )
        requests.record(attempt, error)
    app.finish_conversations(work.run_id)
    history = app.history(schedule, OWNER)[0]
    assert history.state is SummaryState.INCOMPLETE
    assert history.covered == (1 if outcome == "waiting" else 2)
    with database.session() as session:
        partial = session.get_one(SummaryRunRow, work.run_id)
        assert partial.result is not None
        assert [section["messages"] for section in partial.result["sections"]] == [
            list(prepared.requests[0].messages)
        ]
    clock.now = START + timedelta(hours=2)
    next_work = app.claim_due()
    assert next_work is not None
    pending = read_conversations(app_db, next_work, clock.now)
    left = 1 if outcome == "waiting" else 2
    assert [request.messages for request in pending.requests] == [
        request.messages for request in prepared.requests[left:]
    ]


def test_delayed_messages_survive_an_empty_run_and_a_future_lower_sequence(
    database: Database, process_accounts: Accounts, clock: Clock
) -> None:
    add_fixture_channel(database)
    with database.session() as session:
        session.delete(session.get_one(MessageRow, "fictional-message"))
    app, requests, app_db, schedule = channel_schedule(
        database, process_accounts, clock, ("fictional-channel",)
    )
    clock.now = START + timedelta(hours=1)
    first = app.claim_due()
    assert first is not None
    app.prepare(first, read_conversations(app_db, first, clock.now))
    assert app.history(schedule, OWNER)[0].state is SummaryState.EMPTY
    add_fixture_message(
        database,
        "fictional-channel",
        "delayed-first",
        START + timedelta(minutes=30),
        ingest_class="delayed",
    )
    add_fixture_message(database, "fictional-channel", "future-first", START + timedelta(hours=3))
    add_fixture_message(
        database,
        "fictional-channel",
        "delayed-second",
        START + timedelta(minutes=45),
        ingest_class="delayed",
    )
    clock.now += timedelta(hours=1)
    second = app.claim_due()
    assert second is not None
    prepared = read_conversations(app_db, second, clock.now)
    assert [request.messages for request in prepared.requests] == [("delayed-first",)]
    app.prepare(second, prepared)
    sent = requests.next_request()
    assert sent is not None
    requests.record(sent, ScriptedSummaryModel().send(sent.payload))
    app.finish_conversations(second.run_id)
    clock.now += timedelta(hours=1)
    third = app.claim_due()
    assert third is not None
    final = read_conversations(app_db, third, clock.now)
    assert [request.messages for request in final.requests] == [("delayed-second", "future-first")]


def test_shared_conversations_rank_before_caps_and_sample_without_losing_omission_count(
    database: Database,
    process_accounts: Accounts,
    clock: Clock,
) -> None:
    app, _ = decks(database, process_accounts, clock)
    app_db = process_accounts.database(database.engine, Account.APP)
    with database.session() as session:
        for network in ("shared", "unshared"):
            session.add(NetworkRow(id=network, name=network, protocol="meshtastic"))
            for index in range(21):
                minute = index if network == "shared" else index + 30
                session.add(
                    ConversationRow(
                        id=f"{network}-{index}",
                        network_id=network,
                        kind="direct",
                        first_node_id="!1234abcd",
                        second_node_id=f"!{index:08x}",
                        store_text=False,
                        latest_at=START + timedelta(minutes=minute),
                        revision=1,
                    )
                )
    sharing = PostgresSummarySharing(app_db, clock)
    sharing.save(ADMIN, ConversationKind.DIRECT, "shared", 0, True)
    definition = SummaryDefinition("Fixture", SummaryKind.DIRECT, IntervalTrigger(3600))
    schedule = app.create(OWNER, definition)
    app.set_enabled(schedule.id, OWNER, schedule.revision, True)
    for index in range(21):
        at = START + timedelta(minutes=index)
        add_fixture_message(
            database, f"shared-{index}", f"shared-msg-{index}", at, network="shared"
        )
        add_fixture_message(
            database, f"unshared-{index}", f"private-msg-{index}", at, network="unshared"
        )
    for index in range(100):
        add_fixture_message(
            database,
            "shared-0",
            f"flood-{index}",
            START + timedelta(seconds=index),
            network="shared",
        )
    clock.now += timedelta(hours=1)
    work = app.claim_due()
    assert work is not None
    prepared = read_conversations(app_db, work, clock.now)
    assert len(prepared.requests) == 6
    assert len(prepared.requests[0].messages) == 15
    assert all(
        not id.startswith("private-") for request in prepared.requests for id in request.messages
    )
    assert prepared.too_many == 121 - 20


def test_only_omissions_are_incomplete_and_expired_content_leaves_history(
    database: Database,
    process_accounts: Accounts,
    clock: Clock,
) -> None:
    add_fixture_channel(database)
    app, requests, app_db, schedule = channel_schedule(
        database, process_accounts, clock, ("fictional-channel",)
    )
    clock.now += timedelta(hours=1)
    work = app.claim_due()
    assert work is not None
    app.prepare(work, read_conversations(app_db, work, clock.now))
    sent = requests.next_request()
    assert sent is not None
    requests.record(sent, ScriptedSummaryModel().send(sent.payload))
    app.finish_conversations(work.run_id)
    with app_db.session() as session:
        run = session.get_one(SummaryRunRow, work.run_id)
        clock.now = run.expires_at
        sweep_finalized_summaries(session, clock.now)
        session.refresh(run)
        assert run.result is None and run.finished_at is not None
        assert run.state == SummaryState.EXPIRED and run.covered == 1
        assert session.get(SummaryRequestRow, (run.id, 1)) is None
    with database.session() as session:
        assert session.get(MessageTextRow, "fictional-message") is not None
    clock.now = START + timedelta(hours=2)
    add_fixture_message(database, "fictional-channel", "omitted-message", clock.now, body=None)
    skipped = app.claim_due()
    assert skipped is not None
    app.prepare(skipped, read_conversations(app_db, skipped, clock.now))
    recent = app.history(schedule, OWNER)[0]
    assert recent.state is SummaryState.INCOMPLETE and recent.not_stored == 1


def add_fixture_outgoing(
    database: Database,
    conversation: str,
    id: str,
    queued: datetime,
    *,
    dispatched: datetime | None = None,
    observed: datetime | None = None,
    state: CommandState = CommandState.TRANSMITTED,
    kind: EvidenceKind = EvidenceKind.TRANSMIT_REPORT,
) -> None:
    add_fixture_message(database, conversation, id, queued, body=id)
    with database.session() as session:
        epoch = session.get_one(RuntimeState, 1).epoch
        thread = session.get_one(ConversationRow, conversation)
        message = session.get_one(MessageRow, id)
        message.origin, message.command_id, message.outgoing = "web", id, True
        message.receptions = []
        physical, peer = message.sender_id, "!aaaa1234"
        packet_id = message.sequence if dispatched is not None else None
        message.packet_id = packet_id
        evidence = []
        if observed is not None:
            assert packet_id is not None
            sender, recipient = (
                (peer, physical) if kind is EvidenceKind.ROUTING_ACK else (physical, peer)
            )
            evidence = [
                encode_evidence(
                    CommandEvidence(
                        kind,
                        "fixture",
                        1,
                        message.network_id,
                        packet_id,
                        sender,
                        recipient,
                        observed,
                        "live",
                    )
                )
            ]
        session.add(
            CommandRow(
                id=id,
                epoch=epoch,
                request_key=id,
                fingerprint="0" * 64,
                actor_id="owner",
                source_id="fixture",
                network_id=message.network_id,
                physical_id=physical,
                target_id=peer,
                operation=Operation.DIRECT_TEXT
                if thread.kind == ConversationKind.DIRECT
                else Operation.CHANNEL_TEXT,
                request={},
                state=state,
                changed_at=observed or dispatched or queued,
                packet_id=packet_id,
                dispatch_generation=1 if dispatched is not None else None,
                dispatch_hop_limit=3 if dispatched is not None else None,
                dispatched_at=dispatched,
                evidence=evidence,
            )
        )


def test_only_transmitted_outgoing_text_is_eligible(
    database: Database,
    process_accounts: Accounts,
    clock: Clock,
) -> None:
    add_fixture_channel(database)
    channel = "fictional-channel"
    app, _, app_db, _ = channel_schedule(database, process_accounts, clock, (channel,))
    states = (
        CommandState.CANCELED,
        CommandState.NO_RESPONSE,
        CommandState.TRANSMITTED,
        CommandState.QUEUED,
    )
    for index, state in enumerate(states, start=1):
        at = START + timedelta(minutes=index)
        add_fixture_outgoing(
            database,
            channel,
            f"message-{state}",
            at,
            dispatched=at
            if state in {CommandState.NO_RESPONSE, CommandState.TRANSMITTED}
            else None,
            observed=at + timedelta(seconds=1) if state is CommandState.TRANSMITTED else None,
            state=state,
        )
    clock.now += timedelta(hours=1)
    work = app.claim_due()
    assert work is not None
    prepared = read_conversations(app_db, work, clock.now)
    assert [request.messages for request in prepared.requests] == [
        ("fictional-message", "message-transmitted")
    ]


def test_channel_consent_and_coverage_use_transmission_time(
    database: Database,
    process_accounts: Accounts,
    clock: Clock,
) -> None:
    add_fixture_channel(database)
    channel = "fictional-channel"
    app, requests = decks(database, process_accounts, clock)
    app_db = process_accounts.database(database.engine, Account.APP)
    sharing = PostgresSummarySharing(app_db, clock)
    clock.now = START - timedelta(minutes=20)
    sharing.save(ADMIN, ConversationKind.CHANNEL, channel, 0, True)
    clock.now = START - timedelta(minutes=10)
    sharing.save(ADMIN, ConversationKind.CHANNEL, channel, 1, False)
    clock.now = START
    sharing.save(ADMIN, ConversationKind.CHANNEL, channel, 2, True)
    definition = SummaryDefinition(
        "Fixture", SummaryKind.CHANNELS, IntervalTrigger(3600), (channel,)
    )
    schedule = app.create(OWNER, definition)
    app.set_enabled(schedule.id, OWNER, schedule.revision, True)
    queued_shared = START - timedelta(minutes=15)
    off_at = START - timedelta(minutes=10)
    add_fixture_outgoing(
        database, channel, "sent-in-gap", queued_shared, dispatched=off_at, observed=off_at
    )
    add_fixture_outgoing(
        database,
        channel,
        "queued-in-gap",
        off_at,
        dispatched=START,
        observed=START,
        state=CommandState.NO_RESPONSE,
    )
    future = START + timedelta(hours=1, seconds=1)
    add_fixture_outgoing(
        database, channel, "after-cutoff", START, dispatched=future, observed=future
    )
    add_fixture_message(database, channel, "late-after-cutoff", START + timedelta(minutes=30))
    with app_db.session() as session:
        assert permitted_message_ids(session, definition, {"sent-in-gap", "queued-in-gap"}) == {
            "queued-in-gap"
        }
    clock.now += timedelta(hours=1)
    work = app.claim_due()
    assert work is not None
    first = read_conversations(app_db, work, clock.now)
    [request] = first.requests
    assert request.messages == ("fictional-message", "queued-in-gap")
    wire = loads(request.payload)
    lines = loads(wire["messages"][-1]["content"])["messages"]
    assert {line["at"] for line in lines} == {"2026-12-29T08:00:00Z"}
    app.prepare(work, first)
    sent = requests.next_request()
    assert sent is not None
    requests.record(sent, ScriptedSummaryModel().send(sent.payload))
    app.finish_conversations(work.run_id)
    clock.now += timedelta(hours=1)
    follow = app.claim_due()
    assert follow is not None
    assert [item.messages for item in read_conversations(app_db, follow, clock.now).requests] == [
        ("late-after-cutoff", "after-cutoff")
    ]


def test_direct_acknowledgment_requires_continuous_consent_since_dispatch(
    database: Database,
    process_accounts: Accounts,
    clock: Clock,
) -> None:
    channel = "fictional-direct"
    network = "fictional-net"
    with database.session() as session:
        session.add(NetworkRow(id=network, name=network, protocol="meshtastic"))
        session.add(
            ConversationRow(
                id=channel,
                network_id=network,
                kind=ConversationKind.DIRECT,
                first_node_id="!1234abcd",
                second_node_id="!aaaa1234",
                store_text=False,
                revision=1,
                latest_at=START,
            )
        )
    app, _ = decks(database, process_accounts, clock)
    app_db = process_accounts.database(database.engine, Account.APP)
    sharing = PostgresSummarySharing(app_db, clock)
    sharing.save(ADMIN, ConversationKind.DIRECT, network, 0, True)
    definition = SummaryDefinition("Fixture", SummaryKind.DIRECT, IntervalTrigger(3600))
    schedule = app.create(OWNER, definition)
    app.set_enabled(schedule.id, OWNER, schedule.revision, True)
    before = START - timedelta(seconds=1)
    received = START + timedelta(seconds=1)
    for id, dispatched, kind in (
        ("ack-crosses-consent", before, EvidenceKind.ROUTING_ACK),
        ("ack-inside-consent", START, EvidenceKind.ROUTING_ACK),
        ("broker-ack-only", START, EvidenceKind.BROKER_ACK),
    ):
        add_fixture_outgoing(
            database,
            channel,
            id,
            before,
            dispatched=dispatched,
            observed=received,
            state=CommandState.COMPLETED
            if kind is EvidenceKind.ROUTING_ACK
            else CommandState.NO_RESPONSE,
            kind=kind,
        )
    with database.session() as session:
        packet = session.get_one(MessageRow, "ack-inside-consent").packet_id
    assert packet is not None
    add_fixture_message(
        database, channel, "reply-before-ack", START + timedelta(milliseconds=500), reply_to=packet
    )
    with database.session() as session:
        session.get_one(MessageRow, "reply-before-ack").sender_id = "!aaaa1234"
    clock.now += timedelta(hours=1)
    work = app.claim_due()
    assert work is not None
    [request] = read_conversations(app_db, work, clock.now).requests
    assert request.messages == ("reply-before-ack", "ack-inside-consent")
    wire = loads(request.payload)
    lines = loads(wire["messages"][-1]["content"])["messages"]
    assert lines[0]["reply_to"] == lines[1]["label"]


def test_replies_and_tapbacks_describe_only_covered_messages(
    database: Database,
    process_accounts: Accounts,
    clock: Clock,
) -> None:
    add_fixture_channel(database)
    app, requests, app_db, _ = channel_schedule(
        database, process_accounts, clock, ("fictional-channel",)
    )
    for index, (body, reply, tapback) in enumerate(
        (
            ("Is the trail clear?", None, False),
            ("Yes, until dusk.", 1, False),
            ("Reaction text", 1, True),
            ("When does the gate close?", None, False),
        ),
        start=1,
    ):
        add_fixture_message(
            database,
            "fictional-channel",
            f"event-{index}",
            START + timedelta(minutes=index),
            body=body,
            packet=index,
            reply_to=reply,
            tapback=tapback,
        )
    clock.now += timedelta(hours=1)
    work = app.claim_due()
    assert work is not None
    prepared = read_conversations(app_db, work, clock.now)
    [request] = prepared.requests
    wire = loads(request.payload)
    lines = loads(wire["messages"][-1]["content"])["messages"]
    assert lines[1]["tapbacks"] == 1
    assert lines[2]["reply_to"] == lines[1]["label"]
    assert "Reaction text" not in request.payload
    app.prepare(work, prepared)
    sent = requests.next_request()
    assert sent is not None
    requests.record(sent, ScriptedSummaryModel().send(sent.payload))
    app.finish_conversations(work.run_id)
    with app_db.session() as session:
        result = session.get_one(SummaryRunRow, work.run_id).result
        assert result is not None
        questions = [
            point["text"]
            for point in result["sections"][0]["points"]
            if point["kind"] == "question"
        ]
        assert questions == ["When does the gate close?"]
