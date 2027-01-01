"""Problem responses and safe log lines share a request ID, and logs share nothing else."""

import asyncio
import json
import logging
from collections.abc import Iterator
from uuid import UUID

import pytest
from bunnyui.api.errors import DETAILS, install_handlers
from bunnyui.api.middleware import MAX_BODY, RequestBoundary
from bunnyui.domain.auth import AuthError
from bunnyui.domain.sources import SourceError
from bunnyui.runtime.logging import SafeServerFormatter
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from starlette.types import Message

ORIGIN = "https://fixture.invalid"
SECRET = "fictional-secret-4f1c"


class Capture(logging.Handler):
    """Keep the raw records and the lines that the server formatter writes."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.setFormatter(SafeServerFormatter())
        self.records: list[logging.LogRecord] = []
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)
        self.lines.append(self.format(record))


class Body(BaseModel):
    count: int


@pytest.fixture
def capture() -> Iterator[Capture]:
    handler = Capture()
    logger = logging.getLogger("bunnyui.api")
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = FastAPI()
    app.add_middleware(RequestBoundary, origin=ORIGIN)
    install_handlers(app)

    @app.get("/ok")
    def ok() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/denied/{value}")
    def denied(value: str) -> None:
        raise AuthError("permission_denied", 403)

    @app.get("/unlisted/{value}")
    def unlisted(value: str) -> None:
        raise SourceError(value, 409)

    @app.get("/crash/{value}")
    def crash(value: str) -> None:
        raise RuntimeError(f"password={value}")

    @app.post("/body")
    def body(value: Body) -> Body:
        return value

    with TestClient(app, base_url=ORIGIN, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.mark.parametrize(
    "method,path,status,code,level",
    [
        ("GET", f"/denied/{SECRET}", 403, "permission_denied", "warning"),
        ("GET", f"/missing/{SECRET}", 404, "not_found", "warning"),
        ("POST", "/body", 422, "invalid_request", "warning"),
        ("GET", f"/crash/{SECRET}", 503, "service_unavailable", "error"),
    ],
)
def test_each_problem_has_one_matching_line_without_request_data(
    client: TestClient,
    capture: Capture,
    method: str,
    path: str,
    status: int,
    code: str,
    level: str,
) -> None:
    response = client.request(
        method,
        path,
        params={"token": SECRET},
        headers={
            "Authorization": f"Bearer {SECRET}",
            "Cookie": f"ht_session={SECRET}",
            "X-Request-ID": SECRET,
        },
        json={"count": SECRET} if method == "POST" else None,
    )
    assert response.status_code == status
    request_id = response.json()["request_id"]
    # The application generates the ID. A client cannot choose what appears in the log.
    assert response.headers["x-request-id"] == request_id
    assert response.headers.get_list("cache-control") == ["no-store"]
    assert str(UUID(request_id)) == request_id
    assert [json.loads(line) for line in capture.lines] == [
        {
            "event": "request_failed",
            "level": level,
            "request_id": request_id,
            "status": status,
            "code": code,
        }
    ]
    # Another handler could format the raw record, so it must be clean as well.
    (record,) = capture.records
    assert SECRET not in repr(vars(record))
    assert record.exc_info is None and record.args == ()


def test_unlisted_code_is_replaced_because_it_could_carry_input(
    client: TestClient, capture: Capture
) -> None:
    hostile = "hunter2_password"
    response = client.get(f"/unlisted/{hostile}")
    assert response.status_code == 409
    (line,) = capture.lines
    entry = json.loads(line)
    assert entry["request_id"] == response.json()["request_id"]
    assert entry["code"] == "unrecognized_code" and "unrecognized_code" not in DETAILS
    assert hostile not in repr(vars(capture.records[0]))


def test_boundary_rejections_are_correlated_too(client: TestClient, capture: Capture) -> None:
    host = client.get("/ok", headers={"Host": f"{SECRET}.invalid"})
    large = client.post("/body", content=SECRET * (MAX_BODY // len(SECRET) + 1))
    assert (host.status_code, large.status_code) == (400, 413)
    for response in (host, large):
        assert response.headers["x-request-id"] == response.json()["request_id"]
        assert response.headers.get_list("cache-control") == ["no-store"]
    entries = [json.loads(line) for line in capture.lines]
    assert [entry["code"] for entry in entries] == ["host_denied", "request_too_large"]
    assert [entry["request_id"] for entry in entries] == [
        host.json()["request_id"],
        large.json()["request_id"],
    ]
    assert SECRET not in "".join(capture.lines)


def test_a_body_that_never_ends_is_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bunnyui.api.middleware.BODY_SECONDS", 0.05)
    sent: list[Message] = []

    async def receive() -> Message:
        if not sent:
            await asyncio.sleep(0.02)
        return {"type": "http.request", "body": b"x", "more_body": True}

    async def send(message: Message) -> None:
        sent.append(message)

    headers = [(b"host", b"fixture.invalid")]
    scope = {"type": "http", "method": "POST", "path": "/body", "headers": headers}
    scope |= {"server": ("127.0.0.1", 4180)}
    asyncio.run(RequestBoundary(client.app, origin=ORIGIN)(scope, receive, send))
    assert sent[0]["status"] == 408


def test_successful_requests_write_no_line(client: TestClient, capture: Capture) -> None:
    assert client.get("/ok", params={"token": SECRET}).status_code == 200
    assert capture.lines == []
