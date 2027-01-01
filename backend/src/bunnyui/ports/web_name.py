"""What the service and the keeper of the web name need from storage."""

from datetime import datetime
from typing import Protocol

from bunnyui.domain.web_name import StoredWebName, WebNameReport


class WebNameRepository(Protocol):
    """Every change names an actor and a request key, and an exact retry repeats nothing."""

    def web_name(self) -> StoredWebName | None: ...

    def label_used(self, label: str) -> bool: ...

    def save(
        self, revision: int, label: str, sign_in: bool, actor: str, request_key: str
    ) -> None: ...

    def remove(self, revision: int, actor: str, request_key: str) -> None: ...


class WebNameRuntime(Protocol):
    """Only the connectors process calls these."""

    def wanted(self) -> StoredWebName | None: ...

    def report(self, revision: int, report: WebNameReport, at: datetime) -> None: ...

    def finish(self, revision: int, epoch: str) -> None: ...
