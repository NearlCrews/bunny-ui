"""Synthetic console framing interoperates with the actual passive session."""

import asyncio
from datetime import UTC, datetime

import pytest
from bunnyui.domain.ingestion import MeshObservation
from bunnyui_meshcore.repeater import QUERIES, RepeaterSession
from bunnyui_meshcore.transport import console_line

from deploy.meshcore_fixture import console_response, public_key, read_console_query


def test_cr_only_commands_and_firmware_replies_complete_the_repeater_session() -> None:
    async def scenario() -> None:
        reader = asyncio.StreamReader(limit=160)
        session = RepeaterSession(public_key(1), "repeater_log", "tcp")
        commands = session.start()
        # Two complete commands in one chunk must still produce two queries.
        reader.feed_data(b"".join(console_line(command) for command in commands))
        results: list[MeshObservation] = []
        for expected in QUERIES:
            actual = await asyncio.wait_for(read_console_query(reader), 1)
            assert actual == expected
            reply = console_response(actual, 1)
            assert reply.startswith(b"  -> ") and reply.endswith(b"\r\n")
            results.extend(await session.consume(reply, datetime(2026, 12, 23, tzinfo=UTC)))
        assert session.ready and session.public_key == public_key(1)
        assert session.firmware == "v1.18.0" and session.repeat_enabled
        assert sum(record.packet_type == "local_status" for record in results) == 3
        assert all(record.ingest_class == "local_report" for record in results)
        assert all(record.rssi_dbm is None and record.snr_db is None for record in results)

    asyncio.run(scenario())


@pytest.mark.parametrize("command", [b"get private.key\r", b"ver\nget role\r", b"ver \r"])
def test_fixture_rejects_any_command_outside_its_exact_allowlist(command: bytes) -> None:
    async def scenario() -> None:
        reader = asyncio.StreamReader(limit=160)
        reader.feed_data(command)
        with pytest.raises(ValueError, match="Unexpected synthetic console command"):
            await read_console_query(reader)

    asyncio.run(scenario())
