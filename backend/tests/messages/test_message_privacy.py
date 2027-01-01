"""No permission but `messages:read` ever shows a text, and deleted text never returns."""

import asyncio
import logging
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.analysis_runs import Budgets
from bunnyui.domain.auth import ALL_PERMISSIONS
from bunnyui.domain.messages import ConversationKey, TextState
from bunnyui.domain.observations import utc_now
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import MqttSettings, mesh_node_id
from bunnyui.runtime.analysis_worker import AnalysisWorker
from bunnyui.runtime.composition import Services, compose
from bunnyui.runtime.config import Config
from bunnyui.runtime.model_sender import ModelSender
from bunnyui.runtime.observation_collector import ObservationCollector
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.security.secret_fingerprints import HmacSecretFingerprinter
from bunnyui.security.secrets import (
    HpkeSecretOpener,
    HpkeSecretSealer,
    MappingPrivateKeys,
    generate_key_pair,
)
from bunnyui.services.analysis_settings import AnalysisSettingsService
from bunnyui.storage import message_ingestion
from bunnyui.storage.analysis_runs import PostgresAnalysisRepository
from bunnyui.storage.message_ingestion import conversation_id, lock_policy
from bunnyui.storage.message_maintenance import sweep_messages
from bunnyui.storage.message_tables import ConversationRow, MessageInputRow, MessagePolicyRow
from bunnyui.storage.model_requests import PostgresModelRequests
from bunnyui.storage.source_tables import NetworkRow
from bunnyui_fixture.model import ScriptedModel
from sqlalchemy import select

from backend.tests.analysis.desk import KEY, USABLE, Recorder, answered, called, snapshot
from backend.tests.api.owner import owner_client
from backend.tests.messages.support import (
    CHANNEL_ID,
    DIRECT_ID,
    SENTINEL,
    Api,
    beside_a_batch,
    direct_key,
    hear,
    inputs,
    messages,
    store_channel,
    tables_with,
    texts,
)
from backend.tests.messages.support import api as api
from backend.tests.mqtt.test_observation_collector import BODY, Status, from_mqtt, packet
from backend.tests.rules.bench import (
    BROKER,
    NETWORK,
    RADIO_A,
    RADIO_B,
    RADIO_NODES,
    SENDER,
    SENDER_ID,
    RuleBench,
)
from backend.tests.rules.bench import bench as bench
from backend.tests.rules.support import message_rule

pytestmark = pytest.mark.integration
SCOPES = ["conversation", "everything"]
# The routes that return text: a conversation, and the list with the newest message of each one.
# Every other route is searched for it.
SHOWS_TEXT = {"/api/v1/conversations", "/api/v1/conversations/{conversation_id}/messages"}


def deletion(scope: str, conversation: str = CHANNEL_ID, message: str = "") -> str:
    return {
        "message": f"/messages/{message}/text",
        "conversation": f"/conversations/{conversation}/text",
        "everything": "/message-text",
    }[scope]


@dataclass
class Complete(Api):
    services: Services
    opener: HpkeSecretOpener = field(repr=False)
    provider: Recorder = field(default_factory=Recorder)

    def turn_questions_on(self) -> None:
        path, limits = "/analysis/provider", Budgets()
        settings = self.get(path)["settings"]
        key = {"key": KEY, "revision": settings["revision"]}
        stored = self.call("PUT", path + "/key", key)
        assert stored.status_code == 200, stored.text
        requests = PostgresModelRequests(self.bench.database)
        requests.report_key(requests.sealed_key().revision, USABLE)
        value = {
            "enabled": True,
            "model": settings["model"],
            "run_limit": limits.run,
            "day_limit": limits.day,
            "month_limit": limits.month,
            "revision": self.get(path)["settings"]["revision"],
        }
        saved = self.call("PUT", path, value)
        assert saved.status_code == 200, saved.text

    def ask(self, headers: dict[str, str] | None = None) -> dict[str, Any]:
        """Ask a question that reads every kind of fact, and return its completed run."""
        question = {"question": "What did the sender of the last packet say?"}
        preview = self.call("POST", "/analysis/preview", question, headers)
        assert preview.status_code == 201, preview.text
        started = {"preview_id": preview.json()["run_id"]}
        run = self.call("POST", "/analysis/runs", started, headers)
        assert run.status_code == 202, run.text
        period = {"since": None, "until": None}
        self.provider.replies = [
            called(
                snapshot(),
                ("get_change_events", {**period, "node": None}),
                ("get_activity_patterns", {"cycle": "day", "node": None}),
                ("get_weather_context", {**period, "place": None}),
                ("get_evidence", {"ids": ["E1"]}),
            ),
            answered(),
        ]
        sender = ModelSender(
            PostgresModelRequests(self.bench.database),
            lambda: self.opener,
            self.provider.open,
            ScriptedModel(),
        )
        worker = AnalysisWorker(self.services.questions)
        while sender.send_once(Event()) or worker.run_once():
            pass
        ended = self.get(f"/analysis/runs/{run.json()['id']}", headers)
        assert ended["state"] == "completed", ended
        return ended


@pytest.fixture
def complete(bench: RuleBench) -> Iterator[Complete]:
    """The whole application, composed as the app role composes it."""
    database = bench.database
    found = compose(Config(database.engine.url, "unused", fixture_mode=False), database)
    public, private = generate_key_pair()
    with owner_client(
        database,
        source_service=found.sources,
        history_service=found.history,
        workspace_page_service=found.workspace_pages,
        fleet_service=found.fleet,
        owner_management_service=found.owner_management,
        identity_service=found.identities,
        command_service=found.commands,
        rule_service=found.rules,
        virtual_node_service=found.virtual_nodes,
        message_service=found.messages,
        decoding_service=found.decoding,
        publication_service=found.publications,
        analytics_service=found.analytics,
        question_service=found.questions,
        # The composed service has no keys, because no key files are configured here.
        analysis_settings_service=AnalysisSettingsService(
            PostgresAnalysisRepository(database),
            HpkeSecretSealer("fictional", public),
            HmacSecretFingerprinter(b"f" * 32),
        ),
        weather_service=found.weather,
        radio_setup_service=found.radio_setup,
    ) as client:
        opener = HpkeSecretOpener(MappingPrivateKeys({"fictional": private}))
        yield Complete(client, bench, found, opener)


# Nothing in this test works on the check, so no address is opened.
CHECK = {"transport": "tcp", "endpoint": "radio.example.invalid"}


def readable(
    api: Api, command: str, message_key: str, rule: str, runs: list[dict[str, Any]]
) -> Iterator[tuple[str, str]]:
    """Name every readable route of the contract, and a path that finds something."""
    now = api.bench.clock.now
    since, until = (now - timedelta(days=1)).date(), (now + timedelta(days=1)).date()
    values = {
        "{conversation_id}": [CHANNEL_ID, DIRECT_ID],
        "{command_id}": [command],
        "{key}": [message_key],
        "{rule_id}": [rule],
        "{version}": ["1"],
        "{node_id}": [SENDER_ID],
        "{packet}": ["9001"],
        "{family}": ["packets"],
        "{run_id}": [run["id"] for run in runs],
        "{thread_id}": [run["thread_id"] for run in runs],
        "{check_id}": [
            api.call("POST", "/radio-setup/checks", CHECK).json()["id"],
        ],
    }
    required = {
        "since": f"since={since}T00:00:00Z&until={until}T00:00:00Z",
        "transmitter": f"transmitter={SENDER_ID}",
        "receiver": f"receiver={mesh_node_id(NETWORK, RADIO_NODES[RADIO_A])}",
    }
    document = api.get("/openapi.json")
    for route, operations in document["paths"].items():
        # An event stream has no end. The search of all tables covers its events.
        if "x-permission" not in operations.get("get", {}) or route == "/api/v1/events":
            continue
        paths: list[str] = [route.removeprefix("/api/v1")]
        query = ""
        for parameter in operations["get"].get("parameters", []):
            name = "{" + parameter["name"] + "}"
            choices: list[str] | None = values.get(name) or parameter["schema"].get("enum")
            if name == "{id}":
                if "/nodes/" in route or "/fleet/" in route:
                    choices = [SENDER_ID]
                elif "/management/operations/" in route:
                    choices = [command]
                else:
                    choices = [NETWORK]
            if parameter["in"] == "path":
                assert choices, f"Add a value for {name} of {route}"
                paths = [path.replace(name, value) for path in paths for value in choices]
            elif parameter["required"] and parameter["name"] != "until":
                query += ("&" if query else "?") + required[parameter["name"]]
        yield from ((route, path + query) for path in paths)


def test_no_route_table_or_log_shows_text_without_its_permission(
    complete: Complete, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    api, bench = complete, complete.bench
    bench.introduce(SENDER)
    store_channel(bench)
    # A rule reads this text and answers it, so its run history says something about it.
    rule = bench.enable(message_rule())
    hear(bench, body=f"ping {SENTINEL}")
    bench.settle()
    assert len(bench.runs(rule)) == 1
    hear(bench, direct_to=RADIO_NODES[RADIO_A], packet_id=9002, verified=True)
    message_key = str(uuid4())
    sent = api.call(
        "POST",
        f"/conversations/{CHANNEL_ID}/messages",
        {"source_id": RADIO_A, "text": f"{SENTINEL} of a person", "epoch": bench.epoch},
        key=message_key,
    )
    assert sent.status_code == 202, sent.text
    assert len(texts(bench)) == 3 and texts(bench, direct_key()) == [SENTINEL]
    others = api.credential(*sorted(ALL_PERMISSIONS - {"messages:read"}))
    api.turn_questions_on()
    # A run belongs to its caller, so the owner and the credential each ask a question.
    runs = [api.ask(), api.ask(others)]
    assert len(api.provider.seen) == 4 and all(run["evidence"] for run in runs)
    assert SENTINEL not in "".join(api.provider.seen)
    # Text rests in its table, and until it leaves in the one of the queue.
    assert tables_with(bench, SENTINEL) == {"message_text", "radio_command_text"}

    single = {scope: api.credential(scope) for scope in sorted(ALL_PERMISSIONS)}
    command = bench.queued()[-1].id
    shown = 0
    found: set[str] = set()
    for route, path in readable(api, command, message_key, rule.summary.id, runs):
        response = api.call("GET", path, headers=others)
        assert SENTINEL not in response.text, path
        if response.status_code == 200:
            found.add(route)
        for scope, headers in single.items():
            response = api.call("GET", path, headers=headers)
            allowed = scope == "messages:read" and route in SHOWS_TEXT
            assert (SENTINEL in response.text) == allowed, (scope, path)
            shown += allowed
        # The owner sees text in the list and in the conversation, and nowhere else.
        assert (SENTINEL in api.call("GET", path).text) == (route in SHOWS_TEXT), path
    # These two answer a change with the conversation, and so with its newest text.
    storage = f"/conversations/{CHANNEL_ID}/storage"
    for method, path, value in (
        ("POST", "/conversations", {"source_id": RADIO_A, "node_id": SENDER_ID}),
        ("PUT", storage, {"revision": 0, "stores_text": True}),
    ):
        assert SENTINEL in api.call(method, path, value).text, path
        refused = api.call(method, path, value, others)
        assert refused.status_code == 403 and SENTINEL not in refused.text, path
    # The search has something to find, and most routes had something to say.
    assert shown == 3 and len(found) >= 30
    assert {"/api/v1/fleet", "/api/v1/fleet/{id}", "/api/v1/nodes/{id}/management"} <= found
    assert {route for route in found if "/analysis/" in route} == {
        f"/api/v1/analysis/{name}"
        for name in (
            *("availability", "changes", "comparison", "links", "patterns", "provider"),
            *("runs/{run_id}", "runs/{run_id}/payloads", "snapshot"),
            *("threads", "threads/{thread_id}", "weather"),
        )
    }
    assert SENTINEL not in caplog.text


@pytest.mark.parametrize("kept", ["live", "retained", "retained without a time"])
@pytest.mark.parametrize("scope", ["message", *SCOPES, "expired"])
def test_text_does_not_return_with_a_copy_that_arrives_much_later(
    api: Api, scope: str, kept: str
) -> None:
    bench = api.bench
    store_channel(bench)
    at = bench.clock.now
    retained: dict[str, Any] = {}
    if kept != "live":
        retained |= {"ingest_class": "retained", "source": BROKER}
    if kept == "retained":
        retained |= {"reported_at": at, "reported_time_state": "plausible"}
    hear(bench)
    (message,) = messages(bench)
    bench.clock.advance(1)
    if scope == "expired":
        bench.clock.advance(31 * 86_400)
        with bench.session() as session:
            sweep_messages(session, bench.clock.now)
    else:
        assert api.call("DELETE", deletion(scope, message=message.id)).status_code == 204
        # Beyond the time within which a repeated packet counts as a replay.
        bench.clock.advance(25 * 3600)
    state = TextState.EXPIRED if scope == "expired" else TextState.DELETED
    for _ in range(2):
        hear(bench, **retained)
        assert [(item.id, item.text_state) for item in messages(bench)] == [(message.id, state)]
        assert tables_with(bench, SENTINEL) == set()
        bench.clock.advance(25 * 3600)


@pytest.mark.parametrize("scope", [*SCOPES, "expired"])
def test_a_delayed_earlier_copy_removes_text_that_was_stored_too_late(api: Api, scope: str) -> None:
    """The radio heard the message before the deletion. A broker delivered it afterward."""
    bench = api.bench
    store_channel(bench)
    heard = bench.clock.now
    bench.clock.advance(1)
    if scope == "expired":
        bench.clock.advance(31 * 86_400)
    else:
        assert api.call("DELETE", deletion(scope)).status_code == 204
        bench.clock.advance(1)
    hear(bench, BROKER, body=None)
    hear(bench, RADIO_B)
    assert texts(bench) == [SENTINEL]
    hear(bench, delayed=True, received_at=heard)
    (message,) = messages(bench)
    assert message.at == heard and len(message.receptions) == 3
    assert message.text_state == (TextState.EXPIRED if scope == "expired" else TextState.DELETED)
    assert tables_with(bench, SENTINEL) == set()


def test_a_conversation_moves_back_with_its_latest_message(api: Api) -> None:
    bench = api.bench
    store_channel(bench)
    heard = bench.clock.now
    bench.clock.advance(60)
    between = bench.clock.now
    hear(bench, packet_id=801, payload="between")
    bench.clock.advance(60)
    hear(bench, packet_id=802, payload="latest")
    hear(bench, RADIO_B, packet_id=802, payload="latest", delayed=True, received_at=heard)
    assert {item.at for item in messages(bench)} == {heard, between}
    assert bench.scalar(select(ConversationRow.latest_at)) == between


def test_a_later_copy_with_another_text_never_removes_the_stored_one(api: Api) -> None:
    bench = api.bench
    store_channel(bench)
    before = bench.clock.now
    bench.clock.advance(1)
    assert api.call("DELETE", deletion("conversation")).status_code == 204
    bench.clock.advance(1)
    hear(bench)
    bench.clock.advance(1)
    # Its gateway reports an earlier time, but this is not a copy of the stored text.
    hear(
        bench,
        BROKER,
        body="Another text",
        payload="another",
        ingest_class="retained",
        reported_at=before,
        reported_time_state="plausible",
    )
    (message,) = messages(bench)
    assert message.conflicting and texts(bench) == [SENTINEL]


@pytest.mark.parametrize("retained_first", [True, False])
def test_an_old_retained_packet_never_removes_a_new_message_with_its_number(
    api: Api, retained_first: bool
) -> None:
    bench = api.bench
    store_channel(bench)
    written = bench.clock.now
    bench.clock.advance(3600)
    assert api.call("DELETE", deletion("conversation")).status_code == 204
    bench.clock.advance(3600)
    received = bench.clock.now
    bench.clock.advance(1)

    def retained() -> None:
        hear(
            bench,
            BROKER,
            body="An old text",
            payload="old",
            received_at=received,
            ingest_class="retained",
            reported_at=written,
            reported_time_state="plausible",
        )

    for deliver in (retained, lambda: hear(bench))[:: 1 if retained_first else -1]:
        deliver()
    assert [(item.at, item.conflicting) for item in messages(bench)] == [
        (written, False),
        (bench.clock.now, False),
    ]
    assert texts(bench) == [None, SENTINEL]


def test_a_later_matching_gateway_report_shortens_remaining_text_retention(api: Api) -> None:
    bench = api.bench
    store_channel(bench)
    heard = bench.clock.now
    written = heard - timedelta(days=29)
    hear(bench)
    bench.clock.advance(1)
    hear(
        bench,
        BROKER,
        ingest_class="retained",
        reported_at=written,
        reported_time_state="plausible",
    )
    (message,) = messages(bench)
    assert message.at == written and texts(bench) == [SENTINEL]
    with bench.session() as session:
        sweep_messages(session, written + timedelta(days=30))
    assert texts(bench) == [None]


def test_a_retained_message_counts_from_the_time_of_its_gateway(api: Api) -> None:
    bench = api.bench
    store_channel(bench)
    now = bench.clock.now

    def deliver(packet_id: int, days: int | None) -> None:
        reported: dict[str, Any] = {}
        if days is not None:
            at = now - timedelta(days=days)
            reported = {"reported_at": at, "reported_time_state": "plausible"}
        body = f"Retained {packet_id}"
        hear(bench, BROKER, packet_id=packet_id, body=body, ingest_class="retained", **reported)

    deliver(9101, 2)
    deliver(9102, 40)
    deliver(9103, 100)
    deliver(9104, None)
    # Text of 40 days ago is too old, and a message of 100 days ago is gone entirely.
    assert [(row.packet_id, row.at) for row in messages(bench)] == [
        (9102, now - timedelta(days=40)),
        (9101, now - timedelta(days=2)),
        (9104, now),
    ]
    assert texts(bench) == [None, "Retained 9101", None]
    assert api.call("DELETE", "/message-text").status_code == 204
    # A packet that BunnyUI sees for the first time can still be older than the deletion.
    deliver(9105, 1)
    assert set(texts(bench)) == {None}


def outage_collector(bench: RuleBench, directory: Path, source: str) -> ObservationCollector:
    settings = MqttSettings("Fictional broker", NETWORK, "broker.invalid", ("fictional/#",))
    return ObservationCollector(
        RuntimeSource(source, 1, 1, f"client-{source}", settings, None, (), bench.epoch),
        ObservationSpool(directory / source, epoch=bench.epoch),
        bench.ingestion,
        Status(),
        lambda: True,
        fingerprinter=HmacObservationFingerprinter(bytes(range(32)), "fictional-v1"),
    )


@pytest.mark.parametrize("scope", ["message", *SCOPES])
def test_a_deletion_during_an_outage_holds_after_the_recovery(
    api: Api, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    """One source stored the message. Another one kept its copy while admission was closed."""
    bench, words = api.bench, BODY.decode()
    key = ConversationKey.for_channel(NETWORK, "Synthetic")
    store_channel(bench, key=key)
    bench.add_broker("broker-two")
    first = outage_collector(bench, tmp_path, BROKER)
    second = outage_collector(bench, tmp_path, "broker-two")
    closed = [True]
    monkeypatch.setattr(second, "admission_allowed", lambda: not closed[0])

    async def receive(worker: ObservationCollector, packet_id: int) -> None:
        await worker.on_decoded(from_mqtt(packet(packet_id=packet_id)), utc_now())
        await worker.drain_once()

    asyncio.run(receive(first, 42))
    asyncio.run(receive(second, 42))
    bench.project()
    (message,) = messages(bench, key)
    assert texts(bench, key) == [words] and len(second.texts) == 1
    bench.clock.now = utc_now() + timedelta(seconds=1)
    path = deletion(scope, conversation_id(key), message.id)
    assert api.call("DELETE", path).status_code == 204
    closed[0] = False
    bench.clock.advance(60)
    asyncio.run(second.replay_once())
    bench.project()
    (message,) = messages(bench, key)
    # The copy arrived, and brought no text back.
    assert not second.texts and len(message.receptions) == 2
    assert message.text_state == TextState.DELETED
    assert tables_with(bench, words) == set()


@pytest.mark.parametrize("scope", SCOPES)
def test_a_deletion_waits_for_a_running_projection(
    api: Api, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    bench = api.bench
    store_channel(bench)
    hear(bench, project=False)
    storing, proceed = Event(), Event()
    store = message_ingestion.store_text

    def slowly(*values: Any) -> None:
        store(*values)
        storing.set()
        assert proceed.wait(10)

    monkeypatch.setattr(message_ingestion, "store_text", slowly)
    with ThreadPoolExecutor(2) as pool:
        projecting = pool.submit(bench.projector.run_once)
        assert storing.wait(10)
        bench.clock.advance(1)
        deleting = pool.submit(api.call, "DELETE", deletion(scope))
        with pytest.raises(TimeoutError):
            deleting.result(timeout=1)
        proceed.set()
        assert projecting.result(timeout=10) and deleting.result(timeout=10).status_code == 204
    bench.project()
    assert [item.text_state for item in messages(bench)] == [TextState.DELETED]
    assert tables_with(bench, SENTINEL) == set() and inputs(bench) == []


@pytest.mark.parametrize("scope", SCOPES)
def test_a_deletion_waits_for_text_admission(
    api: Api, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    bench = api.bench
    store_channel(bench)
    waiting, proceed = Event(), Event()
    policy = message_ingestion.text_policy

    def pause(*args: Any, **kwargs: Any) -> TextState:
        waiting.set()
        assert proceed.wait(10)
        return policy(*args, **kwargs)

    monkeypatch.setattr(message_ingestion, "text_policy", pause)
    with ThreadPoolExecutor(2) as pool:
        admitting = pool.submit(hear, bench, project=False)
        try:
            assert waiting.wait(10)
            bench.clock.advance(1)
            deleting = pool.submit(api.call, "DELETE", deletion(scope))
            with pytest.raises(TimeoutError):
                deleting.result(timeout=1)
        finally:
            proceed.set()
        admitting.result(timeout=10)
        assert deleting.result(timeout=10).status_code == 204
    assert inputs(bench) == [None]
    bench.project()
    assert tables_with(bench, SENTINEL) == set() and inputs(bench) == []


def test_deleting_everything_never_deadlocks_with_the_projector(api: Api) -> None:
    bench = api.bench
    early, late = "a-fictional-network", "z-fictional-network"

    def add(session: Any) -> None:
        for id in (early, late):
            session.add(NetworkRow(id=id, name=id, protocol="meshtastic"))

    bench.edit(add)
    response = beside_a_batch(
        bench,
        lambda session: lock_policy(session, late),
        lambda session: lock_policy(session, early),
        lambda: api.call("DELETE", "/message-text", key=str(uuid4())),
    )
    assert response.status_code == 204
    with bench.session() as session:
        markers = session.scalars(select(MessagePolicyRow.purged_before)).all()
    assert len(markers) >= 2 and None not in markers


def test_projection_does_not_lock_the_input_ahead_of_a_conversation_purge(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = api.bench
    store_channel(bench)
    hear(bench, project=False)
    waiting, proceed = Event(), Event()
    lock = message_ingestion.lock_conversation

    def pause(*values: Any) -> Any:
        waiting.set()
        assert proceed.wait(10)
        return lock(*values)

    monkeypatch.setattr(message_ingestion, "lock_conversation", pause)
    with ThreadPoolExecutor(2) as pool:
        projecting = pool.submit(bench.projector.run_once)
        try:
            assert waiting.wait(10)
            # A deletion that already owns the conversation must be able to clear the input.
            with bench.session() as session:
                held = session.scalars(select(MessageInputRow).with_for_update(nowait=True)).one()
                assert held.body == SENTINEL
            deleting = pool.submit(api.call, "DELETE", deletion("conversation"))
            with pytest.raises(TimeoutError):
                deleting.result(timeout=1)
        finally:
            proceed.set()
        assert projecting.result(timeout=10)
        assert deleting.result(timeout=10).status_code == 204
    assert inputs(bench) == [] and texts(bench) == [None]
    assert messages(bench)[0].text_state == TextState.DELETED


@pytest.mark.parametrize("scope", SCOPES)
def test_a_second_purge_after_a_clock_step_never_lowers_the_marker(api: Api, scope: str) -> None:
    bench = api.bench
    store_channel(bench)
    at = bench.clock.now
    bench.clock.advance(2)
    assert api.call("DELETE", deletion(scope)).status_code == 204
    bench.clock.advance(-4)
    assert api.call("DELETE", deletion(scope)).status_code == 204
    bench.clock.advance(6)
    hear(bench, received_at=at, delayed=True)
    hear(bench, BROKER)
    (message,) = messages(bench)
    assert message.text_state == TextState.DELETED and len(message.receptions) == 2
    assert tables_with(bench, SENTINEL) == set()


def test_a_send_during_a_clock_rollback_keeps_a_deletion_marker(api: Api) -> None:
    bench = api.bench
    store_channel(bench)
    bench.clock.advance(2)
    assert api.call("DELETE", deletion("conversation")).status_code == 204
    bench.clock.advance(-2)
    result = api.call(
        "POST",
        f"/conversations/{CHANNEL_ID}/messages",
        {"source_id": RADIO_A, "text": SENTINEL, "epoch": bench.epoch},
    )
    assert result.status_code == 202
    assert result.json()["text_state"] == "deleted"
    assert tables_with(bench, SENTINEL) == {"radio_command_text"}


def test_reply_preview_never_leaks_deleted_expired_or_unsaved_parent_text(api: Api) -> None:
    bench = api.bench
    # 1. Expired parent text (stored first, then aged past 30 days and swept).
    store_channel(bench, enabled=True)
    hear(bench, packet_id=9404, body="Expired secret")
    bench.clock.advance(31 * 86_400)
    with bench.session() as session:
        sweep_messages(session, bench.clock.now)
    hear(bench, packet_id=9405, body="Reply to expired", reply_to=9404)

    # 2. Unsaved parent text (channel storage off).
    store_channel(bench, enabled=False)
    bench.clock.advance(5)
    hear(bench, packet_id=9400, body="Unsaved secret")
    store_channel(bench, enabled=True)
    bench.clock.advance(5)
    hear(bench, packet_id=9401, body="Reply to unsaved", reply_to=9400)

    # 3. Deleted parent text.
    bench.clock.advance(5)
    hear(bench, packet_id=9402, body="Deleted secret")
    bench.clock.advance(5)
    hear(bench, packet_id=9403, body="Reply to deleted", reply_to=9402)
    deleted_parent = next(m for m in messages(bench) if m.packet_id == 9402)
    assert api.call("DELETE", f"/messages/{deleted_parent.id}/text").status_code == 204

    page = api.get(f"/conversations/{CHANNEL_ID}/messages?limit=10")
    by_packet = {item["packet_id"]: item for item in page["messages"]}
    for reply_pkt, expected_state in (
        (9401, "not_stored"),
        (9403, "deleted"),
        (9405, "expired"),
    ):
        preview = by_packet[reply_pkt]["reply_preview"]
        assert preview is not None
        assert preview["text"] is None
        assert preview["text_state"] == expected_state
    raw = str(page)
    for secret in ("Unsaved secret", "Deleted secret", "Expired secret"):
        assert secret not in raw


def test_search_requires_messages_read_and_never_logs_or_audits_query_words(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    bench = api.bench
    store_channel(bench)
    hear(bench, body=f"meeting about {SENTINEL}")
    secret_term = "topsecret-search-needle-941"

    others = api.credential(*sorted(ALL_PERMISSIONS - {"messages:read"}))
    denied = api.call("POST", "/messages/search", {"query": secret_term}, headers=others)
    assert denied.status_code == 403
    assert SENTINEL not in denied.text and secret_term not in denied.text

    # Browser session POST and PUT without valid Origin are refused.
    bad_origin = api.client.post(
        "/api/v1/messages/search",
        headers={"Origin": "https://evil.invalid"},
        json={"query": secret_term},
    )
    assert bad_origin.status_code == 403 and bad_origin.json()["code"] == "origin_denied"
    assert secret_term not in bad_origin.text

    bad_read_origin = api.client.put(
        "/api/v1/conversations/read",
        headers={"Origin": "https://evil.invalid"},
        json={},
    )
    assert bad_read_origin.status_code == 403 and bad_read_origin.json()["code"] == "origin_denied"

    read_denied = api.call("PUT", "/conversations/read", {}, headers=others)
    assert read_denied.status_code == 403 and SENTINEL not in read_denied.text

    # Valid search, invalid-query 422, and unknown-conversation 404 never leak query words.
    ok = api.call("POST", "/messages/search", {"query": f"{secret_term} {SENTINEL}"})
    assert ok.status_code == 200 and ok.json()["hits"] == []

    bad_ctrl = api.call("POST", "/messages/search", {"query": f"{secret_term}\x07"})
    assert bad_ctrl.status_code == 422 and bad_ctrl.json()["code"] == "invalid_search_query"
    assert secret_term not in bad_ctrl.text

    missing = api.call(
        "POST",
        "/messages/search",
        {"query": secret_term, "conversation_id": "missing-conversation"},
    )
    assert missing.status_code == 404 and missing.json()["code"] == "conversation_not_found"
    assert secret_term not in missing.text

    # Search words never enter logs, audit records, UI events, or any database table.
    assert secret_term not in caplog.text
    assert tables_with(bench, secret_term) == set()
