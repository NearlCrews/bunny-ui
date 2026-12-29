"""Contract compatibility and lifecycle without a database or hardware."""

from dataclasses import replace

import pytest
from bunnyui.domain.observations import FixtureBatch, WorkReceipt
from bunnyui.domain.plugins import PluginContractError
from bunnyui.services.plugins import PluginLoader
from bunnyui_fixture import FixtureAdapter, fixture_batch


class Sink:
    def __init__(self) -> None:
        self.calls: list[tuple[FixtureBatch, str]] = []

    def submit_fixture(self, batch: FixtureBatch, idempotency_key: str) -> WorkReceipt:
        self.calls.append((batch, idempotency_key))
        return WorkReceipt("fixture-work")


def test_fixture_contract_lifecycle_and_public_work_port() -> None:
    loader = PluginLoader({"bunnyui.fixture": FixtureAdapter})
    (adapter,) = loader.load(["bunnyui.fixture"], frozenset({"observe:read"}))
    assert loader.manifests()[0].contract_version == 1
    sink = Sink()
    with pytest.raises(RuntimeError, match="not started"):
        adapter.collect()
    adapter.start(sink)
    assert adapter.collect().work_id == "fixture-work"
    assert sink.calls == [(fixture_batch(), "hoptrellis.fixture:initial:v2")]
    with pytest.raises(RuntimeError, match="already started"):
        adapter.start(sink)
    adapter.stop()
    with pytest.raises(RuntimeError, match="not started"):
        adapter.collect()


def test_unknown_duplicate_and_missing_permissions_fail_registration() -> None:
    loader = PluginLoader({"bunnyui.fixture": FixtureAdapter})
    with pytest.raises(PluginContractError, match="trusted"):
        loader.load(["arbitrary.module.path"], frozenset({"observe:read"}))
    with pytest.raises(PluginContractError, match="duplicate"):
        loader.load(["bunnyui.fixture", "bunnyui.fixture"], frozenset({"observe:read"}))
    with pytest.raises(PluginContractError, match="not granted"):
        loader.load(["bunnyui.fixture"], frozenset())


def test_configured_provider_registration_uses_manifest_contract_without_fixture_work() -> None:
    from bunnyui_meshtastic_mqtt import MANIFEST

    loader = PluginLoader({})
    loader.register_provider(MANIFEST, frozenset({"observe:read"}))
    assert loader.manifests() == (MANIFEST,)
    assert loader.load([], frozenset({"observe:read"})) == ()
    assert loader.manifests() == (MANIFEST,)
    with pytest.raises(PluginContractError, match="duplicate"):
        loader.register_provider(MANIFEST, frozenset({"observe:read"}))
    with pytest.raises(PluginContractError, match="not granted"):
        PluginLoader({}).register_provider(MANIFEST, frozenset())


@pytest.mark.parametrize(
    "change",
    [
        {"contract_version": 2},
        {"version": "future"},
        {"id": "wrong"},
        {"capabilities": frozenset({"transmit"})},
        {"required_permissions": frozenset({"everything"})},
        {"lifecycle": ("execute",)},
        {"configuration_schema": {"type": "string"}},
    ],
)
def test_incompatible_manifests_fail_before_adapter_start(change: dict[str, object]) -> None:
    adapter = FixtureAdapter()
    adapter.manifest = replace(adapter.manifest, **change)
    loader = PluginLoader({"bunnyui.fixture": lambda: adapter})
    with pytest.raises(PluginContractError):
        loader.load(["bunnyui.fixture"], frozenset({"observe:read"}))
    with pytest.raises(RuntimeError, match="not started"):
        adapter.collect()
