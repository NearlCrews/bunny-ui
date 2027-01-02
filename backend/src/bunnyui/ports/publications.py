"""What the publication service, the key keeper, and the session service need from storage."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from bunnyui.domain.publications import AccessKey, Publication
from bunnyui.domain.secrets import SealedSecret


class PublicationRepository(Protocol):
    """Every change names an actor and a request key, and an exact retry repeats nothing."""

    def publications(self) -> tuple[Publication, ...]: ...

    def publication(self, publication_id: str) -> Publication: ...

    def create(
        self,
        virtual_node_id: str,
        label: str | None,
        replaces_id: str | None,
        actor: str,
        request_key: str,
        web_account: str | None = None,
    ) -> Publication: ...

    def save(
        self,
        publication_id: str,
        revision: int,
        wanted: bool,
        accept_binding: bool,
        actor: str,
        request_key: str,
    ) -> Publication: ...

    def retire(
        self,
        publication_id: str,
        revision: int,
        accept_unproven: bool,
        actor: str,
        request_key: str,
    ) -> None: ...

    def access_key(self) -> AccessKey: ...

    def store_access_key(
        self, secret: SealedSecret | None, fingerprint: str, revision: int, actor: str, key: str
    ) -> AccessKey: ...


@dataclass(frozen=True)
class PublicationPlan:
    """What should exist at present. The epoch names the database that says so."""

    epoch: str
    publications: tuple[Publication, ...]
    # The latest revision with which the device of a publication was connected.
    connected: Mapping[str, int] = field(default_factory=dict[str, int])
    # Publications with a one-time key whose device is not known yet.
    keyed: frozenset[str] = frozenset()


@dataclass(frozen=True)
class SealedAccessKey:
    revision: int
    state: str
    secret: SealedSecret | None = None
    expires_at: datetime | None = None
    checked_at: datetime | None = None


@dataclass(frozen=True)
class TailnetReport:
    """One publication, as the publisher sees it."""

    state: str
    code: str | None = None
    full_name: str | None = None
    listening: bool = False


@dataclass(frozen=True)
class PortReport:
    """One publication, as the session service sees it."""

    accepting: bool
    sessions: int = 0
    last_app_at: datetime | None = field(default=None)


class PublicationRuntime(Protocol):
    """Only the connectors process calls these."""

    def plan(self) -> PublicationPlan: ...

    def report_tailnet(self, reports: dict[str, TailnetReport], at: datetime) -> None: ...

    def report_ports(self, reports: dict[str, PortReport], at: datetime) -> None: ...

    def sealed_access_key(self) -> SealedAccessKey: ...

    def report_access_key(
        self, revision: int, state: str, expires_at: datetime | None, at: datetime
    ) -> None: ...

    def record_key(self, publication_id: str, revision: int) -> None: ...

    def record_device(self, publication_id: str, device_id: str, revision: int) -> None: ...

    def finish(
        self, publication_id: str, result: str, epoch: str, device_id: str | None
    ) -> bool: ...
