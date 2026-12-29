import pytest
from bunnyui_contract_spike.publication import Binding, SimulatedPublicationProvider, Stage
from pydantic import ValidationError


def binding(suffix: str = "a", revision: int = 1) -> Binding:
    return Binding(
        publication_id=f"publication-{suffix}",
        virtual_node_id=f"virtual-{suffix}",
        native_node_id=f"native-{suffix}",
        label=f"fixture-{suffix}",
        revision=revision,
    )


def test_two_names_preserve_distinct_identity_and_do_not_claim_real_reachability() -> None:
    provider = SimulatedPublicationProvider({"virtual-a": "native-a", "virtual-b": "native-b"})
    for suffix in ("a", "b"):
        desired = binding(suffix)
        prepared = provider.prepare(desired, expected_revision=0)
        assert provider.prepare(desired, expected_revision=0) == prepared
        result = provider.publish(desired.publication_id, revision=1)
        assert result.binding.native_node_id == f"native-{suffix}"
        assert result.dns_name == f"fixture-{suffix}.example.test"
        assert result.port == 4403
        assert result.stage == Stage.SIMULATED
        assert result.remotely_verified is False


def test_wrong_identity_and_external_names_fail() -> None:
    provider = SimulatedPublicationProvider({"virtual-a": "native-a"})
    with pytest.raises(ValueError, match="identity"):
        provider.prepare(binding("b"), expected_revision=0)
    with pytest.raises(ValidationError):
        Binding.model_validate(binding().model_dump() | {"label": "real.tailnet.example"})
    with pytest.raises(ValidationError):
        Binding.model_validate(binding().model_dump() | {"target": "tcp://arbitrary.example:4403"})


def test_drain_rename_conflict_and_rollback() -> None:
    provider = SimulatedPublicationProvider({"virtual-a": "native-a"})
    original = binding()
    provider.prepare(original, expected_revision=0)
    provider.publish(original.publication_id, revision=1)
    renamed = Binding.model_validate(
        original.model_dump() | {"label": "fixture-renamed", "revision": 2}
    )
    with pytest.raises(ValueError, match="Drain"):
        provider.prepare(renamed, expected_revision=1)
    provider.drain(original.publication_id, revision=1)
    provider.prepare(renamed, expected_revision=1)
    provider.publish(original.publication_id, revision=2)
    with pytest.raises(ValueError, match="revision"):
        provider.unpublish(original.publication_id, revision=1)
    provider.drain(original.publication_id, revision=2)
    restored = Binding.model_validate(original.model_dump() | {"revision": 3})
    provider.prepare(restored, expected_revision=2)
    assert (
        provider.publish(original.publication_id, revision=3).dns_name == "fixture-a.example.test"
    )


def test_name_collision_and_direct_live_removal_fail() -> None:
    provider = SimulatedPublicationProvider({"virtual-a": "native-a", "virtual-b": "native-b"})
    provider.prepare(binding(), expected_revision=0)
    collision = Binding.model_validate(binding("b").model_dump() | {"label": "fixture-a"})
    with pytest.raises(ValueError, match="reserved"):
        provider.prepare(collision, expected_revision=0)
    provider.publish("publication-a", revision=1)
    with pytest.raises(ValueError, match="transition"):
        provider.unpublish("publication-a", revision=1)


def test_long_valid_publication_id_keeps_a_valid_resource_id() -> None:
    provider = SimulatedPublicationProvider({"virtual-a": "native-a"})
    desired = Binding.model_validate(binding().model_dump() | {"publication_id": "a" * 96})
    assert provider.prepare(desired, expected_revision=0).provider_resource_id.endswith("a" * 96)
