"""Read or change the long name of a radio that the connected one reaches over the mesh.

The connected radio encrypts each request for the target's public key, and it proves the sender
of each reply with the same key pair. The target accepts a request only when its owner listed
the connected radio's key as an administrator. A change also needs the session key that the
target put into its last answer.
"""

from collections.abc import Collection

from bunnyui.domain.owner_management import OwnerQualification

from bunnyui_meshtastic.command_wire import radio_generated
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, mesh_pb2, portnums_pb2
from bunnyui_meshtastic.local_owner import LocalOwnerExchange

_UNAUTHORIZED = frozenset(
    {
        mesh_pb2.Routing.NOT_AUTHORIZED,
        mesh_pb2.Routing.ADMIN_BAD_SESSION_KEY,
        mesh_pb2.Routing.ADMIN_PUBLIC_KEY_UNAUTHORIZED,
    }
)
_NO_KEY = frozenset(
    {
        mesh_pb2.Routing.PKI_FAILED,
        mesh_pb2.Routing.PKI_UNKNOWN_PUBKEY,
        mesh_pb2.Routing.PKI_SEND_FAIL_PUBLIC_KEY,
    }
)
_SILENT = frozenset(
    {mesh_pb2.Routing.MAX_RETRANSMIT, mesh_pb2.Routing.NO_ROUTE, mesh_pb2.Routing.TIMEOUT}
)


class RemoteOwnerExchange(LocalOwnerExchange):
    def __init__(
        self,
        node_number: int,
        target: int,
        target_key: bytes,
        tested: Collection[OwnerQualification],
        *,
        revision_key: bytes,
        expected_revision: str | None = None,
        long_name: str | None = None,
    ) -> None:
        super().__init__(
            node_number,
            "read" if long_name is None else "rename",
            revision_key=revision_key,
            local_public_key=target_key,
            expected_revision=expected_revision,
            long_name=long_name,
        )
        if not 0 < target < 0xFFFFFFFF or target == node_number or len(target_key) != 32:
            raise ValueError("invalid_owner_binding")
        self._target, self._target_key, self._tested = target, target_key, tested
        self._session = b""
        self._target_reported = False
        self._checks = 3
        # A read first asks what the target is. Its owner reviewed that answer before a change.
        self._known: bool | None = None if long_name is None else True

    @property
    def _owner_number(self) -> int:
        return self._target

    def _address(self, packet: mesh_pb2.MeshPacket) -> None:
        packet.to = self._target
        packet.pki_encrypted = True
        # The connected radio refuses to send if it knows another key for this target.
        packet.public_key = self._target_key

    def _request(self) -> admin_pb2.AdminMessage:
        if self._known is None:
            return admin_pb2.AdminMessage(get_device_metadata_request=True)
        return super()._request()

    def _send(self, message: admin_pb2.AdminMessage, *, reply: bool) -> bytes:
        if not reply:
            message.session_passkey = self._session
        # A remote radio reports a refused change only when the request asks for a response.
        return super()._send(message, reply=True)

    def _answers(self, packet: mesh_pb2.MeshPacket) -> bool:
        if packet.decoded.portnum == portnums_pb2.ROUTING_APP:
            # A routing report carries no proof of its sender. It can end an exchange or start
            # the check of a change, but it never confirms one.
            return getattr(packet, "from") == self._target or radio_generated(packet)
        if (
            getattr(packet, "from") != self._target
            or not packet.pki_encrypted
            or packet.public_key != self._target_key
        ):
            return False
        if packet.via_mqtt:
            self._stop("owner_remote_mqtt")
            return False
        return True

    def _accepted(self) -> tuple[bytes, ...]:
        # The connected radio also reports the first transmission. Only the target can accept.
        return super()._accepted() if self._target_reported else ()

    def _refused(self, packet: mesh_pb2.MeshPacket, reason: int) -> tuple[bytes, ...]:
        if reason in _UNAUTHORIZED:
            self._stop("owner_remote_unauthorized")
        elif reason in _NO_KEY:
            self._stop("owner_remote_key_mismatch")
        elif reason in _SILENT and self.write_started and self._checks:
            # A changed name restarts the target, so it can miss the check. Only the read repeats.
            self._checks -= 1
            self._checking = True
            return (self._read(),)
        elif reason in _SILENT:
            self._stop("owner_remote_silent")
        else:
            return super()._refused(packet, reason)
        return ()

    def receive(self, frame: mesh_pb2.FromRadio) -> tuple[bytes, ...]:
        self._target_reported = getattr(frame.packet, "from") == self._target
        return super().receive(frame)

    def _report(self, admin: admin_pb2.AdminMessage) -> tuple[bytes, ...]:
        self._session = admin.session_passkey or self._session
        if self._known is None:
            if admin.WhichOneof("payload_variant") != "get_device_metadata_response":
                return ()
            found = admin.get_device_metadata_response
            self._known = (
                OwnerQualification("mesh", found.hw_model, found.firmware_version, found.role)
                in self._tested
            )
            return (self._read(),)
        return super()._report(admin)

    def _blocked(self, owner: mesh_pb2.User) -> str | None:
        return super()._blocked(owner) or (None if self._known else "owner_setting_read_only")
