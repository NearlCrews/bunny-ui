"""Verify PostgreSQL client and server-side TCP session socket bounds."""

from __future__ import annotations

from typing import Any

import pytest
from bunnyui.storage import database as database_module
from bunnyui.storage.database import SCHEMA_REVISION, Database
from sqlalchemy import text


def _parse_seconds(raw: str) -> int:
    value = raw.strip()
    if value.endswith("s"):
        return int(value[:-1])
    return int(value)


def _parse_milliseconds(raw: str) -> int:
    value = raw.strip()
    if value.endswith("ms"):
        return int(value[:-2])
    if value.endswith("s"):
        return int(value[:-1]) * 1000
    return int(value)


def test_database_configures_server_and_client_tcp_socket_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, Any]] = []
    real_create_engine = database_module.create_engine

    def record_create_engine(url: Any, **kwargs: Any) -> Any:
        captured.append(dict(kwargs))
        return real_create_engine(url, **kwargs)

    monkeypatch.setattr(database_module, "create_engine", record_create_engine)
    plain = Database("postgresql+psycopg://bunnyui:fixture@127.0.0.1:5432/bunnyui")
    scoped = Database(
        "postgresql+psycopg://bunnyui:fixture@127.0.0.1:5432/bunnyui",
        schema="ht_test_bounds",
    )
    plain.dispose()
    scoped.dispose()

    assert len(captured) == 2
    for kwargs in captured:
        connect_args = kwargs["connect_args"]
        assert connect_args["connect_timeout"] == 5
        assert connect_args["tcp_user_timeout"] == 5000
        assert connect_args["keepalives_idle"] == 5
        assert connect_args["keepalives_interval"] == 2
        assert connect_args["keepalives_count"] == 2
        options = connect_args["options"]
        for expected_option in (
            "-c timezone=UTC",
            "-c statement_timeout=10000",
            "-c tcp_keepalives_idle=5",
            "-c tcp_keepalives_interval=2",
            "-c tcp_keepalives_count=2",
            "-c tcp_user_timeout=5000",
        ):
            assert expected_option in options
    assert "-c search_path=" not in captured[0]["connect_args"]["options"]
    assert "-c search_path=ht_test_bounds" in captured[1]["connect_args"]["options"]
    assert SCHEMA_REVISION


@pytest.mark.integration
def test_real_postgres_tcp_session_reports_effective_socket_bounds(database: Database) -> None:
    plain = Database(database.engine.url)
    try:
        for instance in (database, plain):
            with instance.engine.connect() as connection:
                client_address = connection.execute(text("SELECT inet_client_addr()")).scalar_one()
                assert client_address is not None, (
                    "TCP socket GUC assertions require a TCP connection; "
                    "Unix-domain sockets report zero."
                )
                idle = str(connection.execute(text("SHOW tcp_keepalives_idle")).scalar_one())
                interval = str(
                    connection.execute(text("SHOW tcp_keepalives_interval")).scalar_one()
                )
                count = str(connection.execute(text("SHOW tcp_keepalives_count")).scalar_one())
                user_timeout = str(connection.execute(text("SHOW tcp_user_timeout")).scalar_one())
                timezone = str(connection.execute(text("SHOW timezone")).scalar_one())
                statement_timeout = str(
                    connection.execute(text("SHOW statement_timeout")).scalar_one()
                )
            assert _parse_seconds(idle) == 5
            assert _parse_seconds(interval) == 2
            assert int(count.strip()) == 2
            assert _parse_milliseconds(user_timeout) == 5000
            assert timezone.strip() == "UTC"
            assert _parse_milliseconds(statement_timeout) == 10000
    finally:
        plain.dispose()
