"""The two calls to OpenRouter that BunnyUI makes, and no others.

One sends a request that another process prepared, exactly as it is. The other one asks what
the key may spend. Verified against the API reference on December 25, 2026:
https://openrouter.ai/docs/api_reference/overview
"""

import math
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.client import HTTPException
from typing import Any, cast

from bunnyui.domain.analysis_runs import (
    MICRO,
    REQUEST_TIME,
    KeyState,
    KeyStatus,
    ModelError,
    Reply,
)
from bunnyui.domain.observations import utc_now
from bunnyui.runtime.outbound_http import json_object, open_once

API = "https://openrouter.ai/api/v1"
KEY_SECONDS = 15.0
MAX_ANSWER = 1024 * 1024
# A larger wait is longer than a person's patience, so the run ends instead.
MAX_RETRY_SECONDS = 8.0
_REASONS: Mapping[int, str] = {
    400: "model_request_invalid",
    401: "provider_key_refused",
    402: "provider_credit_exhausted",
    403: "model_request_refused",
    404: "model_unavailable",
    408: "model_timed_out",
    413: "model_request_invalid",
    422: "model_request_invalid",
    429: "model_rate_limited",
    503: "model_unavailable",
}


@dataclass(frozen=True)
class Answer:
    status: int
    body: dict[str, Any] = field(repr=False)
    retry_after: float | None = None


type Send = Callable[[str, str, bytes | None, float], Answer]


def send(key: str, path: str, body: bytes | None, seconds: float) -> Answer:
    """Send one request. After any failure on the way, the request can still have arrived."""
    try:
        return _send(key, path, body, seconds)
    except TimeoutError:
        raise ModelError("model_timed_out", charged=True) from None
    except urllib.error.URLError as error:
        timed_out = isinstance(error.reason, TimeoutError)
        raise ModelError(
            "model_timed_out" if timed_out else "model_unreachable", charged=True
        ) from None
    except OSError, HTTPException, ValueError:
        raise ModelError("model_unreachable", charged=True) from None


def _send(key: str, path: str, body: bytes | None, seconds: float) -> Answer:
    request = urllib.request.Request(
        API + path,
        data=body,
        method="GET" if body is None else "POST",
        headers={"User-Agent": "bunny-ui", "Content-Type": "application/json"},
    )
    # An unredirected header also stays out of a proxy's or another host's request.
    request.add_unredirected_header("Authorization", f"Bearer {key}")
    answer = open_once(request, seconds, MAX_ANSWER)
    return Answer(answer.status, json_object(answer.body), _seconds(answer.retry_after))


def _mapping(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _seconds(value: str | None) -> float | None:
    try:
        return max(0.0, float(value)) if value is not None else None
    except ValueError:
        return None


class OpenRouter:
    def __init__(
        self,
        key: str,
        send: Send = send,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._key, self._send, self._clock = key, send, clock

    def __repr__(self) -> str:
        return "OpenRouter()"

    def send(self, payload: str) -> Reply:
        answer = self._send(
            self._key, "/chat/completions", payload.encode(), REQUEST_TIME.total_seconds()
        )
        error = _mapping(answer.body.get("error"))
        if answer.status != 200 or error:
            raise _failure(answer, error)
        choices = answer.body.get("choices")
        first = (
            _mapping(cast(list[Any], choices)[0]) if isinstance(choices, list) and choices else {}
        )
        if first.get("error"):
            raise ModelError("model_failed", charged=True)
        usage = _mapping(answer.body.get("usage"))
        message = _mapping(first.get("message"))
        return Reply(
            # Only what BunnyUI uses. Hidden reasoning is neither requested nor kept.
            {key: message[key] for key in ("content", "tool_calls") if message.get(key)},
            _cost(usage),
            _count(usage.get("prompt_tokens")),
            _count(usage.get("completion_tokens")),
            _short(answer.body.get("model")),
            _short(answer.body.get("provider")),
            _short(answer.body.get("id")),
            _short(first.get("finish_reason")),
        )

    def key_status(self) -> KeyStatus:
        now = self._clock()
        try:
            answer = self._send(self._key, "/key", None, KEY_SECONDS)
        except ModelError:
            return KeyStatus(KeyState.UNREACHABLE, checked_at=now)
        if answer.status in {401, 403}:
            return KeyStatus(KeyState.REFUSED, checked_at=now)
        data = _mapping(answer.body.get("data"))
        if answer.status != 200 or not data:
            return KeyStatus(KeyState.UNREACHABLE, checked_at=now)
        # A shared budget blocks a key as surely as its own limit does.
        budget = _mapping(data.get("effective_budget"))
        limit, remaining, resets = (
            data.get("limit"),
            data.get("limit_remaining"),
            data.get("limit_reset"),
        )
        if limit is None:
            limit, remaining, resets = (
                budget.get("limit_usd"),
                budget.get("remaining_usd"),
                budget.get("reset_interval"),
            )
        policy = _mapping(_mapping(data.get("data_policy")).get("zdr_required"))
        amount, left = _micro(limit), _micro(remaining, up=False)
        expires = _moment(data.get("expires_at"))
        if data.get("is_management_key") is True or (expires is not None and expires <= now):
            state = KeyState.REFUSED
        elif amount is None:
            state = KeyState.NO_LIMIT
        elif left is not None and left <= 0:
            state = KeyState.EXHAUSTED
        else:
            state = KeyState.USABLE
        return KeyStatus(
            state,
            amount,
            left,
            _short(resets),
            expires,
            bool(policy) and all(value is True for value in policy.values()),
            now,
        )


def _failure(answer: Answer, error: Mapping[str, Any]) -> ModelError:
    code = error.get("code")
    status = code if answer.status == 200 and type(code) is int else answer.status
    kind = _mapping(error.get("metadata")).get("error_type")
    # A refusal before the model starts costs nothing. After an error inside of it, nobody knows.
    before = status in _REASONS and status != 408 and answer.status != 200
    waits = status == 429 or (status == 503 and kind == "provider_overloaded")
    return ModelError(
        _REASONS.get(status, "model_failed"),
        charged=not before,
        retry=before and waits and (answer.retry_after or 0) <= MAX_RETRY_SECONDS,
        after=answer.retry_after or 1.0,
    )


def _cost(usage: Mapping[str, Any]) -> int | None:
    """Return what the request cost the owner, wherever it is charged.

    With a provider key of the owner's own account, `cost` is only the fee of OpenRouter, and
    often zero, while the provider charges the rest directly. An amount that is missing stays
    unknown, and an unknown one counts as the highest possible cost.
    """
    fee = _micro(usage.get("cost"))
    upstream = _micro(_mapping(usage.get("cost_details")).get("upstream_inference_cost"))
    if fee is None or not (
        usage.get("is_byok") is True or (fee == 0 and usage.get("completion_tokens"))
    ):
        return fee
    return fee + upstream if upstream else None


def _micro(value: object, *, up: bool = True) -> int | None:
    """Read an amount in dollars. A part of a millionth counts as a whole one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or not 0 <= value < 1_000_000_000:
        return None
    amount = round(value * MICRO, 6)
    return math.ceil(amount) if up else math.floor(amount)


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value < 2**31 else None


def _short(value: object) -> str | None:
    if not isinstance(value, str) or not value.isprintable():
        return None
    return value[:80] or None


def _moment(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(value).astimezone(UTC) if isinstance(value, str) else None
    except ValueError:
        return None
