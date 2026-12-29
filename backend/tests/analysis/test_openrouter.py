"""The adapter against an owned HTTP server, with answers in the documented form."""

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import monotonic, sleep
from typing import Any

import pytest
from bunnyui.domain.analysis_runs import MICRO, KeyState, ModelError
from bunnyui.runtime import openrouter
from bunnyui.runtime.openrouter import OpenRouter

KEY = "sk-or-v1-" + "ab12" * 16
NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
PAYLOAD = '{"model":"fictional","messages":[{"role":"user","content":"Grüße 🐰"}]}'


@dataclass
class Host:
    status: int = 200
    body: bytes = b"{}"
    headers: dict[str, str] = field(default_factory=dict[str, str])
    # Seconds between the single bytes of a slow answer.
    pause: float = 0.0
    seen: list[tuple[str, str, dict[str, str], bytes]] = field(
        default_factory=list[tuple[str, str, dict[str, str], bytes]]
    )

    def answer(self, value: object, status: int = 200, **headers: str) -> None:
        self.body, self.status, self.headers = json.dumps(value).encode(), status, headers


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> Iterator[Host]:
    found = Host()

    class Handler(BaseHTTPRequestHandler):
        def _reply(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            found.seen.append((self.command, self.path, dict(self.headers), body))
            self.send_response(found.status)
            for name, value in found.headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            try:
                if not found.pause:
                    self.wfile.write(found.body)
                    return
                for index in range(len(found.body)):
                    self.wfile.write(found.body[index : index + 1])
                    self.wfile.flush()
                    sleep(found.pause)
            except OSError:
                return

        do_GET = do_POST = _reply

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    monkeypatch.setattr(openrouter, "API", f"http://127.0.0.1:{server.server_port}/api/v1")
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    try:
        yield found
    finally:
        server.shutdown()
        server.server_close()


def completion(**changes: Any) -> dict[str, Any]:
    call = {"id": "toolu_1", "type": "function", "function": {"name": "x", "arguments": "{}"}}
    return {
        "id": "gen-1",
        "model": "anthropic/claude-sonnet-5.6",
        "provider": "Amazon Bedrock",
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "reasoning": "hidden",
                    "reasoning_details": [{"text": "hidden"}],
                    "tool_calls": [call],
                },
            }
        ],
        "usage": {"prompt_tokens": 1200, "completion_tokens": 80, "cost": 0.0031234567},
        **changes,
    }


def failure(call: Any) -> ModelError:
    with pytest.raises(ModelError) as caught:
        call()
    return caught.value


def test_the_exact_text_leaves_once_with_the_key_in_its_header(host: Host) -> None:
    host.answer(completion())
    reply = OpenRouter(KEY).send(PAYLOAD)
    [(method, path, headers, body)] = host.seen
    assert (method, path) == ("POST", "/api/v1/chat/completions")
    assert body == PAYLOAD.encode()
    assert headers["Authorization"] == f"Bearer {KEY}"
    # Nothing names this installation, its version, or its owner.
    assert set(headers) == {
        "Accept-Encoding",
        "Authorization",
        "Connection",
        "Content-Length",
        "Content-Type",
        "Host",
        "User-Agent",
    }
    assert headers["User-Agent"] == "bunny-ui"
    assert reply.cost == 3_124
    assert (reply.input_tokens, reply.output_tokens) == (1200, 80)
    assert (reply.served_by, reply.generation_id) == ("Amazon Bedrock", "gen-1")
    assert set(reply.message) == {"tool_calls"}
    assert "hidden" not in repr(reply)


@pytest.mark.parametrize(
    ("status", "code", "charged"),
    [
        (400, "model_request_invalid", False),
        (401, "provider_key_refused", False),
        (402, "provider_credit_exhausted", False),
        (403, "model_request_refused", False),
        (404, "model_unavailable", False),
        (408, "model_timed_out", True),
        (429, "model_rate_limited", False),
        (500, "model_failed", True),
        (502, "model_failed", True),
        (503, "model_unavailable", False),
        (524, "model_failed", True),
    ],
)
def test_each_error_has_a_code_and_a_cost(
    host: Host, status: int, code: str, charged: bool
) -> None:
    host.answer({"error": {"code": status, "message": f"about {KEY} and {PAYLOAD}"}}, status)
    error = failure(lambda: OpenRouter(KEY).send(PAYLOAD))
    assert (error.code, error.charged) == (code, charged)
    assert error.retry is (status == 429)
    assert KEY not in repr(error) and "Gr" not in repr(error)


@pytest.mark.parametrize(
    ("usage", "cost"),
    [
        # With the owner's own provider key, the provider charges the owner directly.
        ({"cost": 0, "is_byok": True, "cost_details": {"upstream_inference_cost": 0.004}}, 4_000),
        (
            {"cost": 0.0002, "is_byok": True, "cost_details": {"upstream_inference_cost": 0.004}},
            4_200,
        ),
        ({"cost": 0, "cost_details": {"upstream_inference_cost": 0.004}}, 4_000),
        # The other amount is already a part of the cost here.
        ({"cost": 0.004, "cost_details": {"upstream_inference_cost": 0.004}}, 4_000),
        ({"cost": 0, "is_byok": True}, None),
        ({"cost": 0.0002, "is_byok": True, "cost_details": None}, None),
        ({"cost": 0}, None),
    ],
)
def test_the_cost_includes_what_the_provider_charges_directly(
    host: Host, usage: dict[str, Any], cost: int | None
) -> None:
    host.answer(completion(usage={"prompt_tokens": 1200, "completion_tokens": 80, **usage}))
    assert OpenRouter(KEY).send(PAYLOAD).cost == cost


def test_an_error_inside_a_successful_answer_can_cost_money(host: Host) -> None:
    host.answer({"error": {"code": 429, "message": "late"}})
    error = failure(lambda: OpenRouter(KEY).send(PAYLOAD))
    assert (error.code, error.charged, error.retry) == ("model_rate_limited", True, False)
    host.answer(completion(choices=[{"error": {"code": 502}, "message": {}}]))
    assert failure(lambda: OpenRouter(KEY).send(PAYLOAD)).charged


@pytest.mark.parametrize(
    ("wait", "retry", "after"),
    [("3", True, 3.0), ("60", False, 60.0), ("soon", True, 1.0), ("-5", True, 1.0)],
)
def test_only_a_short_wait_is_worth_a_second_attempt(
    host: Host, wait: str, retry: bool, after: float
) -> None:
    host.answer({"error": {"code": 429}}, 429, Retry_After=wait)
    error = failure(lambda: OpenRouter(KEY).send(PAYLOAD))
    assert (error.retry, error.after) == (retry, after)


def test_a_503_repeats_only_for_an_overloaded_provider(host: Host) -> None:
    for kind, retry in (("provider_overloaded", True), ("no_eligible_provider", False)):
        host.answer({"error": {"code": 503, "metadata": {"error_type": kind}}}, 503)
        assert failure(lambda: OpenRouter(KEY).send(PAYLOAD)).retry is retry


def test_a_redirect_is_never_followed(host: Host) -> None:
    host.answer({}, 307, Location="/api/v1/elsewhere")
    error = failure(lambda: OpenRouter(KEY).send(PAYLOAD))
    assert (error.code, error.charged) == ("model_failed", True)
    assert [path for _, path, _, _ in host.seen] == ["/api/v1/chat/completions"]


def test_a_slow_answer_meets_the_deadline_of_the_whole_request(host: Host) -> None:
    host.answer(completion())
    host.pause = 0.05
    started = monotonic()
    error = failure(lambda: openrouter.send(KEY, "/chat/completions", b"{}", 0.5))
    assert (error.code, error.charged) == ("model_timed_out", True)
    assert monotonic() - started < 2


def test_a_host_that_is_away_can_still_have_received_the_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(openrouter, "API", "http://127.0.0.1:9/api/v1")
    error = failure(lambda: OpenRouter(KEY).send(PAYLOAD))
    assert (error.code, error.charged) == ("model_unreachable", True)


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"[]",
        b"not JSON",
        b"[" * 100_000,
        json.dumps({"choices": []}).encode(),
        json.dumps({"choices": [7]}).encode(),
        json.dumps({"choices": [{"message": "text"}], "usage": {"cost": "free"}}).encode(),
        json.dumps({"choices": [{"message": {}}], "usage": {"cost": -1}}).encode(),
        b'{"choices": [{"message": {}}], "usage": {"cost": NaN, "prompt_tokens": 1e99}}',
    ],
)
def test_an_odd_answer_has_an_unknown_cost(host: Host, body: bytes) -> None:
    host.body = body
    reply = OpenRouter(KEY).send(PAYLOAD)
    assert (reply.cost, reply.message) == (None, {})
    assert reply.input_tokens is None


def test_an_answer_without_an_end_is_refused(host: Host) -> None:
    host.body = b" " * (openrouter.MAX_ANSWER + 1)
    assert failure(lambda: OpenRouter(KEY).send(PAYLOAD)).code == "model_unreachable"


def allowance(**changes: Any) -> dict[str, Any]:
    return {
        "label": "sk-or-v1-abc...123",
        "limit": 25,
        "limit_remaining": 20.5,
        "limit_reset": "monthly",
        "expires_at": None,
        "is_management_key": False,
        **changes,
    }


@pytest.mark.parametrize(
    ("changes", "state"),
    [
        ({}, KeyState.USABLE),
        ({"limit": None, "limit_remaining": None}, KeyState.NO_LIMIT),
        (
            {
                "limit": None,
                "limit_remaining": None,
                "effective_budget": {"limit_usd": 10, "remaining_usd": 4},
            },
            KeyState.USABLE,
        ),
        ({"limit_remaining": 0}, KeyState.EXHAUSTED),
        ({"is_management_key": True}, KeyState.REFUSED),
        ({"expires_at": "2026-12-01T00:00:00Z"}, KeyState.REFUSED),
        ({"expires_at": "2027-12-01T00:00:00Z"}, KeyState.USABLE),
    ],
)
def test_a_key_needs_a_limit_and_a_remaining_amount(
    host: Host, changes: dict[str, Any], state: KeyState
) -> None:
    host.answer({"data": allowance(**changes)})
    status = OpenRouter(KEY, clock=lambda: NOW).key_status()
    assert status.state is state
    assert host.seen[0][:2] == ("GET", "/api/v1/key")
    # The label contains a part of the key.
    assert "sk-or" not in repr(status)


def test_a_key_check_reads_its_amounts_and_the_account_policy(host: Host) -> None:
    policy = {"zdr_required": {"anthropic": True, "openai": True}}
    host.answer({"data": allowance(data_policy=policy)})
    status = OpenRouter(KEY, clock=lambda: NOW).key_status()
    assert (status.limit, status.remaining) == (25 * MICRO, 20_500_000)
    assert (status.resets, status.retention_enforced) == ("monthly", True)
    policy["zdr_required"]["openai"] = False
    host.answer({"data": allowance(data_policy=policy)})
    assert OpenRouter(KEY).key_status().retention_enforced is False


def test_a_refused_key_and_an_outage_are_different(host: Host) -> None:
    for status, state in (
        (401, KeyState.REFUSED),
        (403, KeyState.REFUSED),
        (500, KeyState.UNREACHABLE),
        (200, KeyState.UNREACHABLE),
    ):
        host.answer({}, status)
        assert OpenRouter(KEY).key_status().state is state


def test_the_adapter_never_shows_its_key() -> None:
    assert KEY not in repr(OpenRouter(KEY)) and KEY not in str(vars(OpenRouter)).casefold()
