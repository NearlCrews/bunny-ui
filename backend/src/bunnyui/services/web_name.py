"""The name of the web page on the tailnet, which only a signed-in administrator sees."""

from collections.abc import Callable
from datetime import datetime

from bunnyui.domain.auth import AuthError, Permission, Principal, require_permissions
from bunnyui.domain.command_routing import require_range
from bunnyui.domain.observations import utc_now
from bunnyui.domain.publications import publication_label
from bunnyui.domain.web_name import (
    DEFAULT_LABEL,
    Step,
    WebName,
    WebNameError,
    describe,
    unavailable,
    unnamed,
)
from bunnyui.ports.web_name import WebNameRepository
from bunnyui.services.auth import actor_id

TURN_ON = "./deploy/compose.sh up --tailscale"
START = "./deploy/compose.sh up"
LOCAL_ACTOR = "local-installer"


class WebNameService:
    def __init__(
        self,
        repository: WebNameRepository,
        draw: Callable[[str], bytes],
        *,
        available: bool = False,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        """Without a publisher, nobody could serve the name, and the page says how to add one."""
        self._repository, self._draw = repository, draw
        self._available, self._clock = available, clock

    @staticmethod
    def _allow(principal: Principal) -> None:
        """Refuse an API key, which could add BunnyUI to the network of someone else."""
        require_permissions(principal, Permission.ADMIN.value)
        if principal.kind != "session":
            raise AuthError("browser_session_required", 403)

    def web_name(self, principal: Principal) -> WebName:
        self._allow(principal)
        return self._present()

    def at_computer(self) -> WebName:
        """Answer a person who runs a command on this computer, and so needs no session."""
        return self._present()

    def _present(self) -> WebName:
        if not self._available:
            return unavailable(TURN_ON)
        found = describe(self._repository.web_name(), self._clock(), START)
        if found.step is Step.NEW and self._repository.label_used(DEFAULT_LABEL):
            return unnamed(f"{DEFAULT_LABEL}-web")
        return found

    def save(
        self, principal: Principal, revision: int, label: str, sign_in: bool, request_key: str
    ) -> WebName:
        self._allow(principal)
        return self._save(revision, label, sign_in, actor_id(principal), request_key)

    def save_at_computer(
        self, revision: int, label: str, sign_in: bool, request_key: str
    ) -> WebName:
        return self._save(revision, label, sign_in, LOCAL_ACTOR, request_key)

    def _save(
        self, revision: int, label: str, sign_in: bool, actor: str, request_key: str
    ) -> WebName:
        if not self._available:
            raise WebNameError("web_name_unavailable")
        require_range(revision, 0, 2**31 - 1, "invalid_revision")
        self._repository.save(revision, publication_label(label), sign_in, actor, request_key)
        return self._present()

    def remove(self, principal: Principal, revision: int, request_key: str) -> WebName:
        self._allow(principal)
        require_range(revision, 0, 2**31 - 1, "invalid_revision")
        self._repository.remove(revision, actor_id(principal), request_key)
        return self._present()

    def qr_code(self, principal: Principal) -> bytes:
        """Draw the address, so that a phone can open it without typing."""
        self._allow(principal)
        address = self._present().address
        if address is None:
            raise WebNameError("web_name_not_ready")
        return self._draw(address)
