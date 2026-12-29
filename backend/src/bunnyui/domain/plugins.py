"""Versioned public plugin metadata. Plugins are trusted code, not a sandbox."""

from dataclasses import dataclass
from typing import Literal

CONTRACT_VERSION = 1
PluginKind = Literal["fixture_adapter", "configured_source_provider"]
FIXTURE_ADAPTER_LIFECYCLE: tuple[str, ...] = ("start", "collect", "stop")
CONFIGURED_SOURCE_LIFECYCLE: tuple[str, ...] = ("run",)


class PluginContractError(ValueError):
    """A plugin cannot safely register against the public contract."""


@dataclass(frozen=True)
class PluginManifest:
    id: str
    version: str
    contract_version: int
    configuration_schema: dict[str, object]
    capabilities: frozenset[str]
    required_permissions: frozenset[str]
    lifecycle: tuple[str, ...]
    kind: PluginKind = "fixture_adapter"
    source_kind: str | None = None
