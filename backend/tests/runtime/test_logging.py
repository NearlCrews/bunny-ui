"""The server formatter writes only well-formed correlation fields."""

import json
import logging
from typing import Any, cast

import pytest
from bunnyui.api import errors
from bunnyui.runtime.logging import SafeServerFormatter, server_log_config

SECRET = "Fictional secret: hunter2"
REQUEST_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
VALID: dict[str, object] = {"request_id": REQUEST_ID, "status": 503, "code": "service_unavailable"}


def formatted(extra: dict[str, object], *, level: int = logging.ERROR) -> dict[str, object]:
    record = logging.LogRecord(
        "bunnyui.api.errors",
        level,
        __file__,
        1,
        SECRET,
        (),
        (ValueError, ValueError(SECRET), None),
    )
    vars(record).update(extra)
    output = SafeServerFormatter().format(record)
    assert "hunter2" not in output and "\n" not in output
    return json.loads(output)


def test_problem_fields_are_kept_without_message_exception_or_other_extras() -> None:
    assert formatted({**VALID, "url": SECRET, "body": SECRET}) == {
        "event": "request_failed",
        "level": "error",
        **VALID,
    }
    unavailable = {**VALID, "request_id": "unavailable", "status": 400}
    assert formatted(unavailable, level=logging.WARNING)["request_id"] == "unavailable"


@pytest.mark.parametrize(
    "changed",
    [
        {"request_id": SECRET},
        {"request_id": REQUEST_ID + "\n" + SECRET},
        {"request_id": None},
        {"status": SECRET},
        {"status": True},
        {"status": 200},
        {"code": SECRET},
        {"code": "service_unavailable\n"},
        {"code": ["hunter2"]},
    ],
)
def test_any_malformed_field_falls_back_to_the_status_only_line(
    changed: dict[str, object],
) -> None:
    assert formatted({**VALID, **changed}) == {"event": "http_error", "level": "error"}


def test_server_configuration_routes_api_records_through_the_safe_formatter() -> None:
    config = cast(dict[str, Any], server_log_config())
    assert errors.logger.name.startswith("bunnyui.api.")
    api = config["loggers"]["bunnyui.api"]
    # Without this, a root handler could format the record in another way.
    assert api["handlers"] == ["server"] and api["propagate"] is False
    assert config["handlers"]["server"]["formatter"] == "safe"
    assert config["formatters"]["safe"]["()"] is SafeServerFormatter
