"""Send fictional text through the real ingestion and projector, and read what is stored."""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import pytest
from bunnyui.domain.ingestion import ReceivedMessage
from bunnyui.domain.messages import ConversationKey, ConversationKind
from bunnyui.services.commands import CommandService
from bunnyui.services.messages import MessageService
from bunnyui.storage.command_routes import PostgresCommandRoutes
from bunnyui.storage.message_ingestion import conversation_id, lock_conversation
from bunnyui.storage.message_tables import (
    ConversationRow,
    MessageInputRow,
    MessageRow,
    MessageTextRow,
)
from bunnyui.storage.messages import PostgresMessageRepository
from bunnyui.storage.models import RuntimeState
from sqlalchemy import select, text

from backend.tests.api.owner import OwnerApi, owner_client
from backend.tests.rules.bench import BROKER, NETWORK, RADIO_A, RADIO_NODES, SENDER, RuleBench

CHANNEL = "Fictional"
SENTINEL = "fictional private sentinel"
KEY = ConversationKey.for_channel(NETWORK, CHANNEL)
CHANNEL_ID = conversation_id(KEY)


def node(value: int) -> str:
    return f"!{value:08x}"


def direct_key(peer: int = SENDER, radio: str = RADIO_A) -> ConversationKey:
    return ConversationKey.for_nodes(NETWORK, node(peer), node(RADIO_NODES[radio]))


def store_channel(bench: RuleBench, *, enabled: bool = True, key: ConversationKey = KEY) -> None:
    """Turn the storage of a channel on or off, as an administrator does."""

    def change(session: Any) -> None:
        lock_conversation(session, key, bench.clock.now).store_text = enabled

    bench.edit(change)


def hear(
    bench: RuleBench,
    source: str = RADIO_A,
    *,
    body: str | None = SENTINEL,
    direct_to: int | None = None,
    packet_id: int = 9001,
    reply_to: int | None = None,
    tapback: bool = False,
    verified: bool = False,
    project: bool = True,
    **changes: Any,
) -> None:
    """Receive one text packet. The body is absent when a restart lost it."""
    message = (
        ReceivedMessage(
            0 if source != BROKER else None,
            body,
            direct=direct_to is not None,
            reply_to=reply_to,
            tapback=tapback,
            verified=verified,
        )
        if body is not None
        else None
    )
    if direct_to is not None:
        changes["native_destination"] = direct_to
    changes.setdefault("payload", f"payload:{packet_id}")
    bench.observe(source, packet_id=packet_id, message=message, **changes)
    if project:
        bench.project()


def messages(bench: RuleBench, key: ConversationKey = KEY) -> list[MessageRow]:
    with bench.session() as session:
        return list(
            session.scalars(
                select(MessageRow)
                .where(MessageRow.conversation_id == conversation_id(key))
                .order_by(MessageRow.at, MessageRow.id)
            )
        )


def texts(bench: RuleBench, key: ConversationKey = KEY) -> list[str | None]:
    """Return the stored text of each message, from oldest to newest."""
    with bench.session() as session:
        return [
            row.body if (row := session.get(MessageTextRow, item.id)) is not None else None
            for item in messages(bench, key)
        ]


def conversations(bench: RuleBench, kind: ConversationKind | None = None) -> list[ConversationRow]:
    with bench.session() as session:
        rows = session.scalars(select(ConversationRow).order_by(ConversationRow.id)).all()
    return [row for row in rows if kind is None or row.kind == kind]


def inputs(bench: RuleBench) -> list[str | None]:
    with bench.session() as session:
        return list(session.scalars(select(MessageInputRow.body)))


def tables_with(bench: RuleBench, value: str) -> set[str]:
    """Name every table with a row that contains the value in any column."""
    with bench.session() as session:
        names = session.scalars(
            text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
        ).all()
        return {
            name
            for name in names
            if session.scalar(
                text(
                    f'SELECT EXISTS (SELECT 1 FROM "{name}" AS item '
                    "WHERE strpos(item::text, :value) > 0)"
                ),
                {"value": value},
            )
        }


def beside_a_batch(
    bench: RuleBench, first: Callable[[Any], object], then: Callable[[Any], object], work: Any
) -> Any:
    """Run work while a batch of the projector takes two locks in an unlucky order."""
    with ThreadPoolExecutor(1) as pool, bench.session() as session:
        session.execute(select(RuntimeState).where(RuntimeState.id == 1).with_for_update())
        first(session)
        running = pool.submit(work)
        with pytest.raises(TimeoutError):
            running.result(timeout=1)
        then(session)
        session.commit()
        return running.result(timeout=10)


DIRECT_ID = conversation_id(direct_key())


@dataclass
class Api(OwnerApi):
    bench: RuleBench

    def get(self, path: str, headers: dict[str, str] | None = None) -> Any:
        response = self.call("GET", path, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()

    def conversation(self, id: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
        found = self.get("/conversations", headers)["conversations"]
        return next(item for item in found if item["id"] == id)

    def texts(self, id: str) -> list[str | None]:
        """Return the shown text of each message, from newest to oldest."""
        return [item["text"] for item in self.get(f"/conversations/{id}/messages")["messages"]]


@pytest.fixture
def api(bench: RuleBench) -> Iterator[Api]:
    repository = PostgresMessageRepository(bench.database, bench.clock)
    service = MessageService(repository, bench.commands, bench.clock)
    commands = CommandService(bench.commands, PostgresCommandRoutes(bench.database))
    with owner_client(bench.database, message_service=service, command_service=commands) as client:
        yield Api(client, bench)
