"""Boundaries between the steps for a new radio, its search, its check, and its source."""

from collections.abc import Callable
from typing import Protocol

from bunnyui.domain.radio_settings import RadioTransport
from bunnyui.domain.radio_setup import (
    RadioAddress,
    RadioCheck,
    RadioConnection,
    RadioFacts,
    RadioInUse,
    RadioSearch,
    SavedRadio,
)
from bunnyui.domain.secrets import SealedSecret
from bunnyui.domain.sources import MqttSettings


class RadioFinder(Protocol):
    """Names radios without opening one."""

    def search(self, transport: RadioTransport) -> RadioSearch: ...


class RadioSetupRepository(Protocol):
    def saved_radios(self) -> tuple[SavedRadio, ...]: ...
    def begin(self, address: RadioAddress, actor: str, request_key: str) -> RadioCheck: ...
    def get(self, check_id: str) -> RadioCheck: ...
    def store_code(self, check_id: str, code: SealedSecret) -> RadioCheck: ...
    def cancel(self, check_id: str, actor: str) -> RadioCheck: ...
    def connect(
        self,
        check_id: str,
        name: str,
        network_id: str | None,
        actor: str,
        *,
        allow_command_controls: bool,
    ) -> RadioConnection: ...
    def watch(
        self,
        settings: MqttSettings,
        network_id: str | None,
        source_id: str,
        revision: int | None,
        secret: SealedSecret | None,
        secret_fingerprint: str | None,
        actor: str,
        request_key: str,
        prepare_channel: Callable[[str], tuple[str, SealedSecret, str]],
    ) -> RadioConnection:
        """Save the source and its public channel together, selecting or creating the mesh."""
        ...


class RadioCheckRuntime(Protocol):
    """What the process of one check records and reads."""

    def advance(self, check_id: str, owner: str, state: str) -> bool:
        """Record a step. False means that nobody waits for this check any more."""
        ...

    def waiting(self, check_id: str, owner: str) -> bool: ...
    def take_code(self, check_id: str, owner: str) -> SealedSecret | None: ...
    def succeed(self, check_id: str, owner: str, facts: RadioFacts) -> bool: ...
    def fail(self, check_id: str, owner: str, code: str, source_id: str | None = None) -> bool: ...
    def radios_in_use(self) -> tuple[RadioInUse, ...]: ...
