"""In-memory publication contract fake. It opens no sockets and manages no tailnet."""

from enum import StrEnum
from typing import Literal, Protocol

from pydantic import Field

from .analysis import Contract, Identifier


class Stage(StrEnum):
    PREPARED = "prepared"
    SIMULATED = "simulated"
    DRAINING = "draining"
    UNPUBLISHED = "unpublished"


class Binding(Contract):
    publication_id: Identifier
    virtual_node_id: Identifier
    native_node_id: Identifier
    label: str = Field(pattern=r"^fixture-[a-z0-9](?:[a-z0-9-]{0,40}[a-z0-9])?$")
    revision: int = Field(ge=1)


class Publication(Contract):
    binding: Binding
    provider_resource_id: str = Field(min_length=1, max_length=128)
    provider: Literal["simulated"] = "simulated"
    dns_name: str
    port: Literal[4403] = 4403
    stage: Stage
    remotely_verified: Literal[False] = False


class PublicationProvider(Protocol):
    def prepare(self, binding: Binding, *, expected_revision: int) -> Publication: ...
    def publish(self, publication_id: str, *, revision: int) -> Publication: ...
    def inspect(self, publication_id: str) -> Publication: ...
    def drain(self, publication_id: str, *, revision: int) -> Publication: ...
    def unpublish(self, publication_id: str, *, revision: int) -> Publication: ...


class SimulatedPublicationProvider:
    def __init__(self, authorized_nodes: dict[str, str]) -> None:
        self._authorized_nodes = dict(authorized_nodes)
        self._resources: dict[str, Publication] = {}

    def prepare(self, binding: Binding, *, expected_revision: int) -> Publication:
        if self._authorized_nodes.get(binding.virtual_node_id) != binding.native_node_id:
            raise ValueError("Virtual node does not match the authorized native identity")
        existing = self._resources.get(binding.publication_id)
        if existing and existing.binding == binding:
            return existing
        current_revision = existing.binding.revision if existing else 0
        if expected_revision != current_revision or binding.revision != current_revision + 1:
            raise ValueError("Publication revision conflict")
        if any(
            item.binding.label == binding.label
            and item.binding.publication_id != binding.publication_id
            for item in self._resources.values()
        ):
            raise ValueError("Publication name is already reserved")
        if existing and existing.stage not in (Stage.DRAINING, Stage.UNPUBLISHED):
            raise ValueError("Drain before renaming or rebinding")
        result = Publication(
            binding=binding,
            provider_resource_id=f"simulated:{binding.publication_id}",
            dns_name=f"{binding.label}.example.test",
            stage=Stage.PREPARED,
        )
        self._resources[binding.publication_id] = result
        return result

    def inspect(self, publication_id: str) -> Publication:
        return self._resources[publication_id]

    def _transition(self, publication_id: str, revision: int, target: Stage) -> Publication:
        current = self.inspect(publication_id)
        if current.binding.revision != revision:
            raise ValueError("Publication revision conflict")
        allowed = {
            Stage.SIMULATED: (Stage.PREPARED, Stage.SIMULATED),
            Stage.DRAINING: (Stage.SIMULATED, Stage.DRAINING),
            Stage.UNPUBLISHED: (Stage.PREPARED, Stage.DRAINING, Stage.UNPUBLISHED),
        }
        if current.stage not in allowed[target]:
            raise ValueError("Invalid publication lifecycle transition")
        result = current.model_copy(update={"stage": target})
        self._resources[publication_id] = result
        return result

    def publish(self, publication_id: str, *, revision: int) -> Publication:
        return self._transition(publication_id, revision, Stage.SIMULATED)

    def drain(self, publication_id: str, *, revision: int) -> Publication:
        return self._transition(publication_id, revision, Stage.DRAINING)

    def unpublish(self, publication_id: str, *, revision: int) -> Publication:
        return self._transition(publication_id, revision, Stage.UNPUBLISHED)
