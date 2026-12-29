"""Send prepared requests to the model host, from the only process that can open the key.

The key is opened for one request and then dropped. These threads read no observation, and
the sources never wait for them, so a slow or silent host cannot delay the collection.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from threading import Event, Thread
from time import monotonic

from bunnyui.domain.analysis_runs import KeyState, KeyStatus, ModelError, Reply
from bunnyui.domain.observations import utc_now
from bunnyui.domain.secrets import SecretError
from bunnyui.domain.sources import SourceError
from bunnyui.ports.analysis import (
    ModelProvider,
    ModelRequest,
    ModelRequests,
    OpenProvider,
    SealedProviderKey,
)
from bunnyui.ports.secrets import SecretOpener
from bunnyui.runtime.background import repeat, report
from bunnyui.runtime.config import ConfigError
from bunnyui.services.analysis_settings import PROVIDER_KEY_BINDING
from sqlalchemy.exc import SQLAlchemyError

POLL_SECONDS = 0.5
UPKEEP_SECONDS = 5.0
# Two runs can wait for a model at the same time. A third one waits for them.
SENDERS = 2
CHECK_PERIOD = timedelta(hours=6)
RECHECK_PERIOD = timedelta(minutes=1)
# How long a result waits for the database, and how often it tries.
RECORD_SECONDS, RECORD_PAUSE = 60.0, 2.0
# These answers say that the key itself is no longer usable.
_KEY_FAILURES = {"provider_key_refused", "provider_credit_exhausted"}
_SETTLED = {KeyState.USABLE, KeyState.REFUSED, KeyState.NO_LIMIT}


class ModelSender:
    def __init__(
        self,
        requests: ModelRequests,
        opener: Callable[[], SecretOpener],
        provider: OpenProvider | None,
        scripted: ModelProvider,
        clock: Callable[[], datetime] = utc_now,
        *,
        slots: int = SENDERS,
        name: str = "model",
    ) -> None:
        self._requests, self._opener = requests, opener
        # The scripted model answers in the authored replay, which has no provider. A key that
        # is stored there is never opened.
        self._provider, self._scripted, self._clock = provider, scripted, clock
        self._slots, self._name = slots, name
        self._threads: list[Thread] = []

    def start(self, stop: Event) -> None:
        loops = [("keys", self.upkeep, UPKEEP_SECONDS)]
        loops += [(f"send-{number}", None, POLL_SECONDS) for number in range(self._slots)]
        for name, work, wait in loops:
            step = work or (lambda: self.send_once(stop))
            thread = Thread(
                target=repeat,
                args=(stop, step, wait, f"{self._name}_sender_failed"),
                name=f"bunny-ui-{self._name}-{name}",
            )
            # A request that never ends must not keep a stopped process alive.
            thread.daemon = True
            thread.start()
            self._threads.append(thread)

    def join(self, timeout: float = 2.0) -> None:
        deadline = monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0.0, deadline - monotonic()))

    def send_once(self, stop: Event) -> bool:
        if stop.is_set():
            return False
        request = self._requests.next_request()
        if request is None:
            return False
        result = self._result(request, stop)
        self._record(request, result, stop)
        if not stop.is_set() and isinstance(result, ModelError) and result.code in _KEY_FAILURES:
            self._check(self._requests.sealed_key())
        return True

    def _record(self, request: ModelRequest, result: Reply | ModelError, stop: Event) -> None:
        """Keep a known result while the database is away, because nothing is sent twice."""
        end = monotonic() + RECORD_SECONDS
        while True:
            last = stop.is_set() or monotonic() >= end
            try:
                return self._requests.record(request, result)
            except SQLAlchemyError:
                if last:
                    raise
            stop.wait(RECORD_PAUSE)

    def _result(self, request: ModelRequest, stop: Event) -> Reply | ModelError:
        first = self._attempt(request, stop)
        if not isinstance(first, ModelError) or not first.retry or stop.wait(first.after):
            return first
        # Exactly one more attempt, and only after a refusal that costs nothing.
        second = self._attempt(request, stop)
        if isinstance(second, ModelError):
            second.sent = True
        return second

    def _attempt(self, request: ModelRequest, stop: Event) -> Reply | ModelError:
        if stop.is_set():
            return ModelError("model_sender_stopped", charged=False, sent=False)
        try:
            provider = self._permitted(request)
        except ModelError as error:
            return error
        except SQLAlchemyError as error:
            report("model_request_failed", error)
            return ModelError("model_database_unavailable", charged=False, sent=False)
        if stop.is_set():
            return ModelError("model_sender_stopped", charged=False, sent=False)
        try:
            return provider.send(request.payload)
        except ModelError as error:
            return error
        except Exception as error:
            # Nobody knows whether the request arrived, so it counts in full.
            report("model_request_failed", error)
            return ModelError("model_failed", charged=True)

    def _permitted(self, request: ModelRequest) -> ModelProvider:
        """Check the run, the settings, and the key at the last moment before an attempt."""
        sealed = self._requests.permit(request)
        if request.fixture_mode:
            return self._scripted
        try:
            return self._opened(sealed)
        except SecretError, SourceError, ConfigError, ValueError, OSError:
            raise ModelError("provider_key_unusable", charged=False, sent=False) from None

    def _opened(self, sealed: SealedProviderKey) -> ModelProvider:
        if sealed.secret is None or self._provider is None:
            raise ValueError("no key")
        return self._provider(
            self._opener().open(sealed.secret, PROVIDER_KEY_BINDING).decode("ascii")
        )

    def upkeep(self) -> bool:
        """End lost requests, and ask what the key may spend after a change and every 6 hours."""
        self._requests.recover()
        if self._provider is None:
            return False
        sealed = self._requests.sealed_key()
        if sealed.secret is None:
            return False
        now = self._clock()
        period = CHECK_PERIOD if sealed.state in _SETTLED else RECHECK_PERIOD
        if sealed.checked_at is not None and now < sealed.checked_at + period:
            return False
        self._check(sealed)
        return False

    def _check(self, sealed: SealedProviderKey) -> None:
        if sealed.secret is None:
            return
        try:
            status = self._opened(sealed).key_status()
        except SecretError, SourceError, ConfigError, ValueError, OSError:
            status = KeyStatus(KeyState.UNREADABLE, checked_at=self._clock())
        self._requests.report_key(sealed.revision, status)
