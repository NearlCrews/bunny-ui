"""Stored provider kinds cannot silently select a different radio adapter."""

from dataclasses import asdict

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.sources import MqttSettings, SourceError
from bunnyui.storage.source_runtime import _source  # pyright: ignore[reportPrivateUsage]
from bunnyui.storage.source_tables import SourceConfigurationRow


def stored_source(kind: str, settings: dict[str, object]) -> SourceConfigurationRow:
    return SourceConfigurationRow(
        id="fictional-source",
        kind=kind,
        network_id="fictional",
        revision=1,
        generation=1,
        client_id="fictional-client",
        settings=settings,
    )


@pytest.mark.parametrize("kind", ["unsupported", "directs"])
@pytest.mark.parametrize("direct_shape", [False, True])
def test_unknown_kind_is_rejected_even_with_valid_direct_settings(
    kind: str, direct_shape: bool
) -> None:
    settings = (
        asdict(DirectSettings("Fictional", "fictional", "tcp", "gateway.invalid", "!00000001"))
        if direct_shape
        else {}
    )
    with pytest.raises(SourceError) as failure:
        _source(stored_source(kind, settings), [], "fictional-epoch")
    assert failure.value.code == "unknown_source_kind"


def test_known_kinds_retain_their_public_settings_and_identity() -> None:
    direct = DirectSettings("Fictional", "fictional", "tcp", "gateway.invalid", "!00000001")
    result = _source(stored_source("direct", asdict(direct)), [], "fictional-epoch")
    assert result.settings == direct and result.generation == 1

    mqtt = MqttSettings("Fictional MQTT", "fictional", "broker.invalid", ("msh/fixture/#",))
    settings = asdict(mqtt)
    settings["topics"] = list(mqtt.topics)
    result = _source(stored_source("mqtt", settings), [], "fictional-epoch")
    assert isinstance(result.settings, MqttSettings)
    assert result.settings == mqtt and result.settings.topics == mqtt.topics
