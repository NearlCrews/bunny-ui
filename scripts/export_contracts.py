"""Generate or verify fixture OpenAPI and bounded analysis schemas without running a server."""

import argparse
import json
import sys
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "experiments/service-contracts/src"))
sys.path.insert(0, str(ROOT / "backend/src"))

from bunnyui.api.app import create_app as create_foundation_app  # noqa: E402
from bunnyui.services.auth import AuthService  # noqa: E402
from bunnyui.services.observations import ObservationService  # noqa: E402
from bunnyui.services.plugins import PluginLoader  # noqa: E402
from bunnyui_contract_spike.analysis import Answer, EvidenceBundle, ToolRequest  # noqa: E402
from bunnyui_contract_spike.api import create_app  # noqa: E402


def foundation_schema() -> dict[str, object]:
    # Schema generation assembles routes without calling services or reading configuration.
    app = create_foundation_app(
        cast(AuthService, None),
        cast(ObservationService, None),
        cast(PluginLoader, None),
        public_origin="https://fixture.invalid",
    )
    return app.openapi()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    artifacts = {
        "fixture-openapi.json": create_app().openapi(),
        "foundation-openapi.json": foundation_schema(),
        "analysis-tool-request.schema.json": ToolRequest.model_json_schema(),
        "analysis-evidence.schema.json": EvidenceBundle.model_json_schema(),
        "analysis-answer.schema.json": Answer.model_json_schema(),
    }
    for name, data in artifacts.items():
        target = ROOT / "contracts" / name
        rendered = json.dumps(data, indent=2, sort_keys=True) + "\n"
        if args.check:
            if not target.exists() or target.read_text() != rendered:
                raise SystemExit(f"Contract drift: {target.relative_to(ROOT)}")
        else:
            target.write_text(rendered)


if __name__ == "__main__":
    main()
