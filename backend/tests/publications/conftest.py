"""Names for one fictional radio, with the storage of each process that uses them."""

from dataclasses import dataclass, field
from uuid import uuid4

import pytest
from bunnyui.domain.publications import Publication
from bunnyui.domain.virtual_nodes import VirtualNode, VirtualNodeSettings
from bunnyui.security.secret_fingerprints import HmacSecretFingerprinter
from bunnyui.security.secrets import HpkeSecretOpener, HpkeSecretSealer, MappingPrivateKeys
from bunnyui.services.publications import ACCESS_KEY_BINDING
from bunnyui.storage.publications import PostgresPublicationRepository
from bunnyui.storage.virtual_nodes import PostgresVirtualNodeRepository
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from backend.tests.commands.test_command_repository import SOURCE, Bench, bench

from .support import TOKEN

__all__ = ["bench"]
ACTOR = "session:fictional-owner"


@dataclass
class Names:
    bench: Bench
    nodes: PostgresVirtualNodeRepository
    repository: PostgresPublicationRepository
    private: X25519PrivateKey = field(default_factory=X25519PrivateKey.generate, repr=False)

    @property
    def sealer(self) -> HpkeSecretSealer:
        return HpkeSecretSealer("fictional", self.private.public_key().public_bytes_raw())

    @property
    def fingerprinter(self) -> HmacSecretFingerprinter:
        return HmacSecretFingerprinter(b"f" * 32)

    @property
    def opener(self) -> HpkeSecretOpener:
        return HpkeSecretOpener(MappingPrivateKeys({"fictional": self.private.private_bytes_raw()}))

    def node(self, name: str = "Fictional endpoint", **changes: object) -> VirtualNode:
        values: dict[str, object] = {"enabled": True, **changes}
        settings = VirtualNodeSettings(name, SOURCE, **values)  # type: ignore[arg-type]
        return self.nodes.create(settings, ACTOR, uuid4().hex)

    def add(
        self, node: VirtualNode, label: str = "ht-fictional", replaces: Publication | None = None
    ) -> Publication:
        older = replaces.id if replaces is not None else None
        return self.repository.create(node.id, label, older, ACTOR, uuid4().hex)

    def save(self, item: Publication, wanted: bool = True, accept: bool = False) -> Publication:
        return self.repository.save(item.id, item.revision, wanted, accept, ACTOR, uuid4().hex)

    def retire(self, item: Publication, accept: bool = False) -> None:
        self.repository.retire(item.id, item.revision, accept, ACTOR, uuid4().hex)

    def join(self, item: Publication, device_id: str) -> None:
        """Record a device that joined with a one-time key, as the keeper does."""
        self.repository.record_key(item.id, item.revision)
        self.repository.record_device(item.id, device_id, item.revision)

    def store_key(self, value: str = TOKEN) -> None:
        self.repository.store_access_key(
            self.sealer.seal(value.encode(), ACCESS_KEY_BINDING),
            uuid4().hex,
            self.repository.access_key().revision,
            ACTOR,
            uuid4().hex,
        )


@pytest.fixture
def names(bench: Bench) -> Names:
    return Names(
        bench,
        PostgresVirtualNodeRepository(bench.database, bench.clock),
        PostgresPublicationRepository(bench.database, bench.clock),
    )
