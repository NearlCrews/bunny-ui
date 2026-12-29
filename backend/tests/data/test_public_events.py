"""Clients see protocol-neutral event names, while durable work keeps its original kinds."""

import asyncio
from dataclasses import asdict, replace
from datetime import timedelta
from typing import Any, cast, get_args

import pytest
from bunnyui.api.context import Context
from bunnyui.api.events import stream
from bunnyui.api.schemas import EventEnvelope
from bunnyui.domain.auth import Principal
from bunnyui.domain.event_kinds import PublicEventKind, public_event_kind
from bunnyui.domain.observations import Cursor, Event, utc_now
from bunnyui.domain.sources import SourceHealth
from bunnyui.services.auth import AuthService
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.storage.database import Database
from bunnyui.storage.models import CommittedWork, RuntimeState, UIEvent
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui.storage.source_tables import SourceCheckRow
from bunnyui.storage.sources import queue_work
from sqlalchemy import select
from starlette.requests import Request
from starlette.types import Message

from backend.tests.meshcore.test_projection import COMPANION, MESHTASTIC, NETWORK, RADIO, heard
from backend.tests.meshcore.test_projection import delivery as radio_delivery
from backend.tests.meshcore.test_projection import seed as seed_radios
from backend.tests.mqtt.test_ingestion import delivery, observation, seed

SOURCE = "fictional-source"
OBSERVE = frozenset({"observe:read"})
RENAMED = {
    "mqtt.observation": "source.observation",
    "mqtt.source.changed": "source.changed",
    "mqtt.source.health": "source.health",
    "mqtt.source.gap": "source.gap",
    "mqtt.node.enrolled": "node.enrolled",
    "mqtt.source.check.finished": "source.check.finished",
    "mqtt.source.check.expired": "source.check.expired",
}
UNCHANGED = {
    "fixture.loaded",
    "node.watched",
    "node.position.overridden",
    "projection.health",
    "rules.changed",
    "messages.changed",
    "storage.health",
    "storage.policy.changed",
}


def start_cursor(database: Database) -> str:
    return PostgresObservationRepository(database).read_snapshot().cursor


def events_after(database: Database, cursor: str) -> tuple[Event, ...]:
    batch = PostgresObservationRepository(database).read_events(cursor, OBSERVE)
    assert not batch.resync
    return batch.events


def stored_kinds(database: Database) -> list[str]:
    with database.session() as session:
        return list(session.scalars(select(UIEvent.kind).order_by(UIEvent.sequence)))


def queue(database: Database, *items: tuple[str, dict[str, Any]]) -> None:
    with database.session() as session:
        for index, (kind, payload) in enumerate(items):
            queue_work(session, kind, payload, f"fixture-work-{index}")


def retain(database: Database, *kinds: str) -> None:
    """Store events as an earlier release did, with the names that it used."""
    with database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        for kind in kinds:
            state.sequence += 1
            session.add(
                UIEvent(
                    epoch=state.epoch,
                    sequence=state.sequence,
                    kind=kind,
                    permission_scope="observe:read",
                    occurred_at=utc_now(),
                    payload={"position": state.sequence},
                )
            )


def project(database: Database) -> None:
    with Projector(database) as projector:
        while projector.run_once():
            pass


def test_every_public_name_is_neutral_and_translation_is_stable() -> None:
    public = set(get_args(PublicEventKind))
    assert public == set(RENAMED.values()) | UNCHANGED
    assert not any(kind.startswith("mqtt.") for kind in public)
    assert {kind: public_event_kind(kind) for kind in RENAMED} == RENAMED
    # A new event is translated when it is stored and again when it is read.
    assert {public_event_kind(kind) for kind in public} == public
    # An unknown name is not mistaken for another event.
    assert public_event_kind("fictional.future") == "fictional.future"


@pytest.mark.integration
def test_mqtt_observation_has_a_neutral_event_and_its_original_durable_work(
    database: Database,
) -> None:
    repository = seed(database)
    before = start_cursor(database)
    receipt = repository.append(delivery("first", observation()))
    project(database)
    # The observed packet is a text message, which has an event of its own.
    assert [(event.kind, event.payload) for event in events_after(database, before)] == [
        ("source.observation", {"observations": 1, "dropped": 0}),
        ("messages.changed", {}),
    ]
    assert stored_kinds(database) == ["source.observation", "messages.changed"]
    with database.session() as session:
        work = session.scalars(select(CommittedWork)).one()
        assert (str(work.id), work.kind) == (receipt.work_id, "mqtt.observation")
        assert work.idempotency_key == f"mqtt.observation:{receipt.work_id}"
    assert repository.append(delivery("first", observation())).duplicate


@pytest.mark.integration
def test_direct_and_meshcore_observations_share_one_neutral_event(database: Database) -> None:
    repository = seed_radios(database)
    before = start_cursor(database)
    direct = replace(
        observation(),
        connection="tcp",
        decode_state="decoded_by_radio",
        authenticity="radio_reported",
        notes=(),
    )
    repository.append(radio_delivery("direct", direct, RADIO, MESHTASTIC))
    repository.append(radio_delivery("meshcore", heard(), COMPANION, NETWORK))
    project(database)
    # One batch announces both observations once, under one name.
    assert [(event.kind, event.payload) for event in events_after(database, before)] == [
        ("source.observation", {"observations": 2, "dropped": 0}),
        ("messages.changed", {}),
    ]
    with database.session() as session:
        assert set(session.scalars(select(CommittedWork.kind))) == {"mqtt.observation"}


@pytest.mark.integration
def test_source_changes_checks_and_enrollment_publish_neutral_names(database: Database) -> None:
    seed(database)
    before = start_cursor(database)
    now = utc_now()
    with database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        epoch = str(state.epoch)
        for id, expires_at in (
            ("check-finished", now + timedelta(minutes=5)),
            ("check-expired", now - timedelta(seconds=1)),
        ):
            session.add(
                SourceCheckRow(
                    id=id,
                    source_id=SOURCE,
                    revision=1,
                    created_at=now - timedelta(minutes=1),
                    expires_at=expires_at,
                    result={"state": "queued", "code": None},
                )
            )
    work: tuple[tuple[str, dict[str, Any]], ...] = (
        ("mqtt.source.changed", {"source_id": SOURCE}),
        (
            "mqtt.source.health",
            {
                "source_id": SOURCE,
                "generation": 7,
                "revision": 1,
                "occurred_at": (now + timedelta(seconds=30)).isoformat(),
                "health": asdict(SourceHealth(state="subscribed")),
            },
        ),
        (
            "mqtt.source.gap",
            {
                "gap_id": "fictional-gap",
                "source_id": SOURCE,
                "restore_epoch": epoch,
                "since": (now - timedelta(seconds=30)).isoformat(),
                "until": (now - timedelta(seconds=20)).isoformat(),
                "count": 7,
                "reason": "spool_expired",
            },
        ),
        (
            "mqtt.node.enroll",
            {"source_id": SOURCE, "network_id": "fictional-network", "native_id": 0x11223344},
        ),
        (
            "mqtt.source.check.finished",
            {"check_id": "check-finished", "revision": 1, "state": "succeeded", "code": None},
        ),
        # Work that is set aside also announces itself under a public name.
        ("mqtt.source.health", {"source_id": SOURCE}),
        ("fictional.unknown", {}),
    )
    queue(database, *work)
    project(database)

    events = events_after(database, before)
    expected = [
        "source.changed",
        "source.health",
        "source.gap",
        "node.enrolled",
        "source.check.finished",
        "source.health",
        "projection.health",
        "source.check.expired",
    ]
    assert [event.kind for event in events] == stored_kinds(database) == expected
    assert events[1].payload == {"source_id": SOURCE, "state": "subscribed"}
    assert events[2].payload == {"source_id": SOURCE, "dropped": 7}
    assert events[4].payload["state"] == "succeeded"
    assert events[5].payload == {"source_id": SOURCE, "status": "quarantined"}
    assert events[7].payload["check_id"] == "check-expired"
    start = Cursor.parse(before)
    assert [event.cursor for event in events] == [
        str(Cursor(start.epoch, start.sequence + offset)) for offset in range(1, len(expected) + 1)
    ]
    with database.session() as session:
        rows = session.scalars(select(CommittedWork).order_by(CommittedWork.created_at)).all()
        assert [row.kind for row in rows] == [kind for kind, _ in work]
        assert [row.idempotency_key for row in rows] == [
            f"fixture-work-{index}" for index in range(len(work))
        ]


@pytest.mark.integration
def test_retained_events_resume_under_public_names_with_the_same_cursors(
    database: Database,
) -> None:
    repository = seed(database)
    before = start_cursor(database)
    legacy = [*RENAMED, "node.watched"]
    retain(database, *legacy)
    reader = PostgresObservationRepository(database)
    start = Cursor.parse(before)

    cursor, resumed = before, list[Event]()
    while (batch := reader.read_events(cursor, OBSERVE, limit=3)).events:
        assert not batch.resync and batch.cursor == batch.events[-1].cursor
        resumed.extend(batch.events)
        cursor = batch.cursor
    assert [event.kind for event in resumed] == [*RENAMED.values(), "node.watched"]
    # Each event keeps its place and its data, so any saved cursor still works.
    for offset, event in enumerate(resumed, start=1):
        assert event.cursor == str(Cursor(start.epoch, start.sequence + offset))
        assert event.payload == {"position": start.sequence + offset}
        assert events_after(database, event.cursor) == tuple(resumed[offset:])
    assert stored_kinds(database) == legacy

    repository.append(delivery("after-upgrade", observation()))
    project(database)
    added, message = events_after(database, cursor)
    assert message.kind == "messages.changed"
    assert added.kind == "source.observation"
    assert added.cursor == str(Cursor(start.epoch, start.sequence + len(legacy) + 1))
    assert message.cursor == start_cursor(database)
    # Reading and projecting never rewrite a retained event.
    assert stored_kinds(database) == [*legacy, "source.observation", "messages.changed"]


class OpenSession:
    def revalidate(self, _principal: Principal) -> None:
        """Keep the session valid for the whole stream."""


@pytest.mark.integration
def test_stream_frames_match_the_public_envelope_for_old_and_new_events(
    database: Database,
) -> None:
    repository = seed(database)
    before = start_cursor(database)
    retain(database, *RENAMED)
    repository.append(delivery("live", observation()))
    queue(database, ("fictional.unknown", {}))
    project(database)
    context = Context(
        cast(AuthService, OpenSession()),
        ObservationService(PostgresObservationRepository(database)),
        PluginLoader({}),
        "https://fixture.invalid",
        database.schema_ready,
        True,
    )
    principal = Principal("fictional-session", "session", "owner", OBSERVE)
    receives = 0

    async def receive() -> Message:
        nonlocal receives
        receives += 1
        if receives == 1:
            await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def collect() -> list[str]:
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": []}, receive)
        return [frame async for frame in stream(context, principal, before, request)]

    frames = asyncio.run(collect())
    start = Cursor.parse(before)
    names: list[str] = []
    for offset, frame in enumerate(frames, start=1):
        fields = dict(line.split(": ", 1) for line in frame.strip().splitlines())
        # The envelope rejects any name that the published contract does not list.
        envelope = EventEnvelope.model_validate_json(fields["data"])
        assert fields["event"] == envelope.type
        assert fields["id"] == envelope.id == str(Cursor(start.epoch, start.sequence + offset))
        assert envelope.schema_version == 1
        names.append(envelope.type)
    assert names == [
        *RENAMED.values(),
        "projection.health",
        "source.observation",
        "messages.changed",
    ]
