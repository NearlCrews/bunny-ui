"""Known-forbidden examples prove that the boundary check can reject drift."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest


def guard() -> ModuleType:
    path = Path(__file__).resolve().parents[3] / "scripts/check_boundaries.py"
    spec = importlib.util.spec_from_file_location("boundary_guard", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_python_layers_and_plugin_forbidden_examples() -> None:
    check = guard().python_violations
    assert check("bunnyui.services.example", "from bunnyui.ports.auth import AuthRepository") == []
    assert check(
        "bunnyui.services.example", "from bunnyui.storage.auth import PostgresAuthRepository"
    )
    assert check("bunnyui.api.example", "from ..storage.models import Base")
    assert check("bunnyui.domain.example", "import fastapi")
    assert check("bunnyui.services.example", "from bunnyui_fixture import FixtureAdapter")
    assert (
        check(
            "bunnyui_fixture.adapter",
            "from bunnyui.ports.observations import ObservationWorkPort",
            plugin=True,
        )
        == []
    )
    assert check(
        "bunnyui_fixture.adapter", "from bunnyui.storage.models import UIEvent", plugin=True
    )
    assert check("bunnyui_fixture.adapter", "import sqlalchemy", plugin=True)
    assert check("bunnyui_meshtastic_mqtt.decoder", "import sqlalchemy", plugin=True)
    assert check(
        "bunnyui_meshtastic_mqtt.decoder",
        "from bunnyui.storage.ingestion import project_observation",
        plugin=True,
    )
    assert check("bunnyui.services.sources", "from bunnyui_meshtastic_mqtt import decode")
    assert check("bunnyui_fixture.adapter", "import cryptography", plugin=True)
    assert check("bunnyui_meshtastic_mqtt.transport", "import aiomqtt", plugin=True) == []


def test_cross_plugin_imports_require_explicit_plugin_external() -> None:
    check = guard().python_violations
    assert (
        check(
            "bunnyui_meshtastic_mqtt.decoder",
            "from bunnyui_meshtastic.codec import decode_packet",
            plugin=True,
        )
        == []
    )
    assert check(
        "bunnyui_fixture.adapter",
        "from bunnyui_meshtastic_direct.transport import open_link",
        plugin=True,
    )
    assert check(
        "bunnyui_fixture.adapter",
        "from bunnyui_meshtastic_mqtt import decode",
        plugin=True,
    )
    assert check(
        "bunnyui_meshtastic.codec",
        "from bunnyui_meshtastic_mqtt import decode",
        plugin=True,
    )
    assert check(
        "bunnyui_meshtastic_direct.transport",
        "from bunnyui_meshtastic.session import RadioSession",
        plugin=True,
    )


@pytest.mark.parametrize(
    "source",
    [
        'import importlib\nimportlib.import_module("bunnyui.storage.auth")',
        'import importlib as loader\nloader.import_module("bunnyui.storage.auth")',
        'import importlib.util\nimportlib.import_module("bunnyui.storage.auth")',
        'from importlib import import_module\nimport_module("bunnyui.storage.auth")',
        'from importlib import import_module as load\nload(name="bunnyui.storage.auth")',
        'from importlib import *\nimport_module("bunnyui.storage.auth")',
        'from importlib import import_module\nimport_module("..storage.auth", __package__)',
        'from importlib import import_module\nimport_module(".storage.auth", package="bunnyui")',
        '__import__("bunnyui.storage.auth")',
        '__import__("bunnyui", fromlist=["storage"])',
        '__import__("storage.auth", globals(), None, (), 2)',
        'import builtins\nbuiltins.__import__("bunnyui.storage.auth")',
        'from builtins import __import__ as load\nload("bunnyui.storage.auth")',
        # A helper module cannot hide the function by passing it on.
        'from bunnyui.ports.tools import import_module\nimport_module("bunnyui.storage")',
        'def load() -> None:\n    __import__("bunnyui.storage.auth")',
    ],
)
def test_dynamic_import_of_a_forbidden_layer_is_rejected_in_every_form(source: str) -> None:
    module = guard()
    violations = module.python_violations("bunnyui.services.example", source)
    assert len(violations) == 1 and "cannot import bunnyui.storage" in violations[0]
    # The same call is an ordinary dependency in the layer that owns storage.
    assert module.python_violations("bunnyui.storage.example", source) == []


@pytest.mark.parametrize(
    "source",
    [
        "from importlib import import_module\nimport_module(name)",
        'from importlib import import_module\nimport_module("bunnyui." + layer)',
        'from importlib import import_module\nimport_module(f"bunnyui.{layer}")',
        "from importlib import import_module\nimport_module(*arguments)",
        "from importlib import import_module\nimport_module(**arguments)",
        'from importlib import import_module\nimport_module(".storage", package=package)',
        'from importlib import import_module\nimport_module("....storage", __package__)',
        '__import__("bunnyui", fromlist=names)',
        '__import__("storage", level=level)',
        "from importlib import import_module\nload = import_module",
        "from importlib import import_module\nlist(map(import_module, names))",
        "import importlib\nloader = importlib",
        'import importlib\ngetattr(importlib, "import_module")("bunnyui.storage")',
        'import importlib\nimportlib.__dict__["import_module"]("bunnyui.storage")',
        "load = __import__",
        '__builtins__["__import__"]("bunnyui.storage")',
    ],
)
def test_dynamic_import_with_a_hidden_target_is_rejected(source: str) -> None:
    check = guard().python_violations
    for module, plugin in (("bunnyui.runtime.example", False), ("bunnyui_fixture.adapter", True)):
        violations = check(module, source, plugin=plugin)
        assert len(violations) == 1, violations
        assert "must call a dynamic import directly with a literal target" in violations[0]


def test_dynamic_imports_follow_plugin_and_experiment_rules_and_join_the_cycle_check() -> None:
    module = guard()
    check = module.python_violations
    prefix = "from importlib import import_module\n"
    adapter = "bunnyui_fixture.adapter"
    assert check(adapter, prefix + 'import_module("bunnyui.storage.models")', plugin=True)
    assert check(adapter, prefix + 'import_module("sqlalchemy")', plugin=True)
    assert check(adapter, prefix + 'import_module("bunnyui.ports.plugins")', plugin=True) == []
    assert check(adapter, prefix + 'import_module(".replay", __package__)', plugin=True) == []
    assert check("bunnyui.services.example", prefix + 'import_module("bunnyui_meshcore")')
    assert check("bunnyui.runtime.example", prefix + 'import_module("bunnyui_meshcore")') == []
    assert check("bunnyui.runtime.example", prefix + 'import_module("bunnyui_protocol_spike")')
    graph = module.import_graph(
        {
            "bunnyui.domain.a": prefix + 'import_module("bunnyui.domain.b")',
            "bunnyui.domain.b": "from bunnyui.domain import a",
        }
    )
    assert module.cycles(graph) == [
        "Import cycle: bunnyui.domain.a -> bunnyui.domain.b -> bunnyui.domain.a"
    ]


@pytest.mark.parametrize(
    "source",
    [
        "from importlib.metadata import entry_points\n"
        'adapters = [entry.load() for entry in entry_points(group="bunnyui.plugins")]',
        'import importlib.metadata\nimportlib.metadata.version("bunny-ui")',
        "from importlib import resources\nresources.files(__package__)",
        "import builtins\nvalue: builtins.str = builtins.repr(1)",
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n    from bunnyui.domain.auth import Principal",
        "def import_module(name: str) -> str:\n    return name\nimport_module(selected)",
    ],
)
def test_entry_points_typing_and_unrelated_names_stay_available(source: str) -> None:
    check = guard().python_violations
    assert check("bunnyui.runtime.example", source) == []
    assert check("bunnyui_fixture.adapter", source, plugin=True) == []


def test_radio_io_is_independent_of_the_core_and_of_every_protocol() -> None:
    check = guard().python_violations
    module = "bunnyui_radio_io.streams"
    for allowed in (
        "from .errors import RadioTransportError",
        "from bunnyui_radio_io.health import LinkHealth",
        "from bleak import BleakClient",
        "from dbus_fast.aio import MessageBus",
        "import termios",
    ):
        assert check(module, allowed, plugin=True) == []
    for forbidden in (
        # Public contracts are core modules too. A protocol plugin can import these two.
        "from bunnyui.domain.radio_settings import RadioTransport",
        "from bunnyui.ports.plugins import ConfiguredSourceCollector",
        "from bunnyui.runtime.config import Config",
        "from bunnyui.storage.database import Database",
        "import bunnyui",
        "from bunnyui_meshcore.framing import frame",
        "from bunnyui_meshtastic.codec import decode_packet",
        "from bunnyui_meshtastic_direct.framing import frame",
        "from meshcore.events import EventType",
        # A deferred or type-only import still couples the package.
        "def load() -> None:\n    from bunnyui.domain.sources import SourceError",
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n    from bunnyui.domain.sources import SourceError",
    ):
        assert check(module, forbidden, plugin=True), forbidden


def test_direct_and_meshcore_reach_hardware_only_through_shared_radio_io() -> None:
    check = guard().python_violations
    for module in ("bunnyui_meshtastic_direct.transport", "bunnyui_meshcore.transport"):
        for allowed in (
            "from bunnyui_radio_io.bluez import ble_client",
            "from bunnyui.domain.radio_settings import RadioTransport",
            "from bunnyui.ports.plugins import ConfiguredSourceCollector",
        ):
            assert check(module, allowed, plugin=True) == []
        for forbidden in (
            "from bleak import BleakClient",
            "import serial",
            "from dbus_fast.aio import MessageBus",
            "def load() -> None:\n    import bleak",
            "from bunnyui.runtime.source_providers import SourceProvider",
            "from bunnyui.storage.source_runtime import SourceRuntimeRepository",
        ):
            assert check(module, forbidden, plugin=True), (module, forbidden)
    assert check("bunnyui_meshcore.codec", "from meshcore.events import Event", plugin=True) == []
    for module, forbidden in (
        ("bunnyui_meshcore.codec", "from bunnyui_meshtastic.codec import decode_packet"),
        ("bunnyui_meshcore.codec", "from bunnyui_meshtastic_direct.framing import frame"),
        ("bunnyui_meshcore.codec", "import sqlalchemy"),
        ("bunnyui_meshtastic_direct.transport", "from meshcore.events import Event"),
        ("bunnyui_meshtastic_direct.transport", "from bunnyui_meshcore.framing import frame"),
    ):
        assert check(module, forbidden, plugin=True), (module, forbidden)
    assert check("bunnyui.services.sources", "from bunnyui_radio_io.errors import ErrorCode")


def test_every_shared_api_module_is_closed_to_primitives_and_renderers() -> None:
    check = guard().frontend_violations
    violation = "UI primitives and renderers cannot call application APIs"
    for path in (
        Path("/fixture/apps/web/src/ui/Button.svelte"),
        Path("/fixture/apps/web/src/rendering/map.ts"),
    ):
        for module in (
            "meshcore-sources-api",
            "meshcore-sources-api.ts",
            # No list names these, so a future API module is covered when it is added.
            "future-feature-api",
            "future-feature-api/index",
            "future-feature-api.svelte.ts",
        ):
            for statement in (
                f'import {{ call }} from "../shared/{module}";',
                f'import type {{ Item }} from "../shared/{module}";',
                f'const load = () => import("../shared/{module}");',
            ):
                assert check(path, statement) == [f"{path}: {violation}"], statement
        assert check(path, 'import { shape } from "../shared/api-shape";') == []
    feature = Path("/fixture/apps/web/src/features/sources/MeshCoreSources.svelte")
    assert check(feature, 'import { call } from "../../shared/meshcore-sources-api";') == []


def test_ui_feature_and_primitive_forbidden_examples() -> None:
    check = guard().frontend_violations
    path = Path("/fixture/apps/web/src/features/Nodes.svelte")
    assert check(path, 'import Button from "../ui/Button.svelte";') == []
    assert check(path, 'import OtherFeature from "./Access.svelte";')
    ui_button = Path("/fixture/apps/web/src/ui/Button.svelte")
    for forbidden_api in (
        'import { api } from "../shared/api";',
        'import { sourcesApi } from "../shared/sources-api";',
        'import { directSourcesApi } from "../shared/direct-sources-api";',
        'import { nodeApi } from "../shared/node-api";',
    ):
        assert check(ui_button, forbidden_api)
    assert check(
        Path("/fixture/apps/web/src/shared/api.ts"),
        'import Widget from "../features/Nodes.svelte";',
    )


def test_shared_cannot_mistake_renderer_contracts_for_public_contracts() -> None:
    check = guard().frontend_violations
    assert check(
        Path("/fixture/apps/web/src/shared/x.ts"),
        'import type { Scene } from "../rendering/contracts";',
    )
    assert (
        check(
            Path("/fixture/apps/web/src/features/mesh/MeshWorkspace.svelte"),
            'import type { Scene } from "../../rendering/contracts";',
        )
        == []
    )
    assert (
        check(
            Path("/fixture/apps/web/src/shared/api.ts"),
            'import { sdk } from "../../../../contracts/foundation-client/sdk.gen";',
        )
        == []
    )


def test_ui_and_renderers_allow_type_only_contracts_and_forbid_generated_clients() -> None:
    check = guard().frontend_violations
    for target in (
        Path("/fixture/apps/web/src/ui/Button.svelte"),
        Path("/fixture/apps/web/src/rendering/map.ts"),
    ):
        assert (
            check(
                target,
                "import type { Snapshot } from "
                '"../../../../contracts/foundation-client/types.gen";',
            )
            == []
        )
        for forbidden in (
            'import { sdk } from "../../../../contracts/foundation-client/sdk.gen";',
            'import { client } from "../../../../contracts/foundation-client/client.gen";',
            'import { sdk } from "../../../../contracts/foundation-client/index";',
            'import { sdk } from "../../../../contracts/foundation-client";',
            'import { sdk } from "../../../../contracts/foundation-client/";',
        ):
            assert check(target, forbidden)


def test_design_token_json_is_not_an_allowed_import() -> None:
    check = guard().frontend_violations
    statement = 'import tokens from "../../../../docs/design/system/tokens.json";'
    for path in (
        Path("/fixture/apps/web/src/ui/Button.svelte"),
        Path("/fixture/apps/web/src/rendering/map.ts"),
        Path("/fixture/apps/web/src/shared/tokens.ts"),
    ):
        assert check(path, statement), path


def test_frontend_computed_dynamic_imports_global_fetch_and_directory_edge_cases() -> None:
    check = guard().frontend_violations
    ui_button = Path("/fixture/apps/web/src/ui/Button.svelte")
    renderer = Path("/fixture/apps/web/src/rendering/map.ts")
    surface = Path("/fixture/apps/web/src/rendering/RendererSurface.svelte")
    assert check(surface, 'const load = () => import("./map");') == []
    assert check(ui_button, "const load = (name: string) => import(name);")
    assert check(renderer, 'const load = () => import("../shared/" + "api");')
    assert check(renderer, "const load = (name: string) => import(`../shared/${name}`);")
    for fetch_bypass in (
        'void fetch("/api/v1/snapshot");',
        'void globalThis.fetch("/api/v1/snapshot");',
        'void window.fetch("/api/v1/snapshot");',
        'void self.fetch("/api/v1/snapshot");',
        'void globalThis["fetch"]("/api/v1/snapshot");',
        'const request = fetch; void request("/api/v1/snapshot");',
        'void new EventSource("/api/v1/events");',
    ):
        assert check(ui_button, fetch_bypass)
        assert check(renderer, fetch_bypass)
    assert (
        check(
            ui_button,
            '/* fetch("/api/v1/snapshot") */\n<p>Unable to fetch status.</p>',
        )
        == []
    )
    # Relative import resolving to apps/web/src itself must report a violation, never IndexError.
    assert check(ui_button, 'import root from "..";')
    assert check(renderer, 'import root from "..";')


def test_dependency_cycles_and_package_init_cycles_are_rejected() -> None:
    module = guard()
    assert module.cycles({"a": {"b"}, "b": set()}) == []
    assert module.cycles({"a": {"b"}, "b": {"a"}}) == ["Import cycle: a -> b -> a"]
    graph = module.import_graph(
        {
            "bunnyui_meshtastic_mqtt.__init__": (
                "from bunnyui_meshtastic_mqtt.decoder import decode\n"
            ),
            "bunnyui_meshtastic_mqtt.decoder": "from bunnyui_meshtastic_mqtt import MANIFEST\n",
        }
    )
    assert module.cycles(graph) == [
        "Import cycle: bunnyui_meshtastic_mqtt.__init__"
        " -> bunnyui_meshtastic_mqtt.decoder"
        " -> bunnyui_meshtastic_mqtt.__init__"
    ]
    acyclic = module.import_graph(
        {
            "bunnyui_meshtastic_mqtt.__init__": (
                "from bunnyui_meshtastic_mqtt.decoder import decode\n"
            ),
            "bunnyui_meshtastic_mqtt.decoder": "import math\n",
        }
    )
    assert module.cycles(acyclic) == []


def test_renderers_only_consume_scenes_and_public_primitives() -> None:
    check = guard().frontend_violations
    path = Path("/fixture/apps/web/src/rendering/map.ts")
    assert check(path, 'import { color } from "../shared/tokens";') == []
    assert check(path, 'import { api } from "../shared/api";')
    assert check(path, 'import { nodeApi } from "../shared/node-api";')
    assert check(path, 'import { sourcesApi } from "../shared/sources-api";')
    assert check(path, 'import { directSourcesApi } from "../shared/direct-sources-api";')
    assert check(path, 'import Mesh from "../features/mesh/MeshWorkspace.svelte";')
    assert check(path, 'import { connect } from "../live/client";')
    assert (
        check(
            Path("/fixture/apps/web/src/features/mesh/MeshWorkspace.svelte"),
            'import Surface from "../../rendering/RendererSurface.svelte";',
        )
        == []
    )


def test_composition_cannot_bypass_experiment_isolation() -> None:
    check = guard().python_violations
    assert check("bunnyui.runtime.composition", "from experiments.protocol import Packet")
    assert check(
        "bunnyui.runtime.composition", "from bunnyui_protocol_spike.sessions import Session"
    )
    assert check("bunnyui.runtime.composition", "from bunnyui_contract_spike.api import create_app")
    assert check(
        "bunnyui_fixture.adapter",
        "from bunnyui_protocol_spike.framing import FrameDecoder",
        plugin=True,
    )
    root = Path(__file__).resolve().parents[3]
    assert guard().frontend_violations(
        root / "apps/web/src/App.svelte",
        'import Lab from "../../../experiments/rendering/src/App.svelte";',
    )
