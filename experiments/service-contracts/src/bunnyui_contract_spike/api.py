"""Schema exercise only. No write routes, credentials, provider calls, or live mesh data."""

from fastapi import FastAPI

from .analysis import ReadTool
from .publication import Binding, Publication, SimulatedPublicationProvider


def fixture_publications() -> tuple[Publication, ...]:
    provider = SimulatedPublicationProvider({"virtual-a": "native-a", "virtual-b": "native-b"})
    result: list[Publication] = []
    for suffix in ("a", "b"):
        binding = Binding(
            publication_id=f"publication-{suffix}",
            virtual_node_id=f"virtual-{suffix}",
            native_node_id=f"native-{suffix}",
            label=f"fixture-{suffix}",
            revision=1,
        )
        provider.prepare(binding, expected_revision=0)
        result.append(provider.publish(binding.publication_id, revision=1))
    return tuple(result)


def create_app() -> FastAPI:
    app = FastAPI(title="BunnyUI fixture contracts", version="0.0.0")

    @app.get("/api/v1/fixture/publications", response_model=tuple[Publication, ...])
    def publications() -> tuple[Publication, ...]:
        return fixture_publications()

    @app.get("/api/v1/fixture/analysis-tools", response_model=tuple[ReadTool, ...])
    def tools() -> tuple[ReadTool, ...]:
        return tuple(ReadTool)

    return app
