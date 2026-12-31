"""Read or change the long name of the radio at the other end of the link."""

from typing import Literal

from bunnyui.domain.radio_names import valid_owner_name
from bunnyui.domain.setting_exchange import ExchangeResult, require_revision

from bunnyui_meshtastic.generated.meshtastic import admin_pb2, mesh_pb2
from bunnyui_meshtastic.local_exchange import LocalExchange


class LocalOwnerExchange(LocalExchange):
    def __init__(
        self,
        node_number: int,
        action: Literal["read", "rename"],
        *,
        revision_key: bytes,
        local_public_key: bytes | None = None,
        expected_revision: str | None = None,
        long_name: str | None = None,
    ) -> None:
        super().__init__(node_number, revision_key)
        if action == "rename":
            if long_name is None or not valid_owner_name(long_name):
                raise ValueError("invalid_owner_name")
            require_revision(expected_revision)
        elif action != "read" or long_name is not None or expected_revision is not None:
            raise ValueError("invalid_owner_action")
        self._local_public_key = local_public_key
        self._expected = expected_revision
        self._name = long_name
        self._checking = False
        self._expected_owner: mesh_pb2.User | None = None

    @property
    def _owner_number(self) -> int:
        return self._node

    def _blocked(self, owner: mesh_pb2.User) -> str | None:
        """Say why this radio's name cannot change, although it can be read."""
        # The setter would replace an older ID.
        return None if owner.id == f"!{self._owner_number:08x}" else "owner_name_read_only"

    def _request(self) -> admin_pb2.AdminMessage:
        return admin_pb2.AdminMessage(get_owner_request=True)

    def _accepted(self) -> tuple[bytes, ...]:
        if self._checking:
            return ()
        self._checking = True
        return (self._read(),)

    def _report(self, admin: admin_pb2.AdminMessage) -> tuple[bytes, ...]:
        if admin.WhichOneof("payload_variant") != "get_owner_response" or (
            self.write_started and not self._checking
        ):
            return ()
        owner = admin.get_owner_response
        # Firmware can retain its MAC-derived User.id after adopting a different node number.
        # The bound session's own NodeInfo can identify that same owner by its public key.
        if self._local_public_key is not None:
            matches = (
                len(self._local_public_key) == 32
                and any(self._local_public_key)
                and owner.public_key == self._local_public_key
            )
        else:
            matches = owner.id.lower() == f"!{self._node:08x}"
        if not matches:
            self._stop("owner_identity_mismatch")
            return ()
        revision = self._revision(owner)
        blocked = self._blocked(owner)
        if self._checking:
            state = "verified" if owner == self._expected_owner else "mismatch"
            self.result = ExchangeResult(state, owner.long_name, revision)
        elif self._name is None:
            self.result = ExchangeResult("read", owner.long_name, revision, blocked)
        elif blocked:
            self.result = ExchangeResult("rejected", owner.long_name, revision, blocked)
        elif self._expected != revision:
            self.result = ExchangeResult("rejected", owner.long_name, revision, "owner_changed")
        elif owner.long_name == self._name:
            self.result = ExchangeResult("verified", owner.long_name, revision)
        else:
            update = admin_pb2.AdminMessage()
            update.set_owner.CopyFrom(owner)
            update.set_owner.long_name = self._name
            outgoing = self._send(update, reply=False)
            self._expected_owner = update.set_owner
            self.write_started = True
            return (outgoing,)
        return ()
