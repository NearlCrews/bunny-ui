"""Restart the radio at the other end of the link, and prove it with the radio's own counter.

The radio reports its number of starts only when a connection opens. An exchange therefore uses
the count of its own connection, and a check always runs on a later one.
"""

from hashlib import sha256

from bunnyui.domain.setting_exchange import ExchangeResult, require_revision

from bunnyui_meshtastic.generated.meshtastic import admin_pb2, mesh_pb2
from bunnyui_meshtastic.local_exchange import LocalExchange

# Time for the radio to answer the request before it stops.
RESTART_SECONDS = 5


class LocalRestartExchange(LocalExchange):
    def __init__(
        self,
        node_number: int,
        starts: int,
        *,
        revision_key: bytes,
        expected_revision: str | None = None,
        value: int | None = None,
        expected_section: str | None = None,
    ) -> None:
        super().__init__(node_number, revision_key)
        if value is None:
            if expected_revision is not None or expected_section is not None:
                raise ValueError("invalid_owner_action")
        elif expected_section is None:
            require_revision(expected_revision)
        self._starts, self._value = starts, value
        self._expected = expected_revision
        self._checks = expected_section is not None

    def _request(self) -> admin_pb2.AdminMessage:
        # Any answer proves that the radio still takes requests on this connection.
        return admin_pb2.AdminMessage(get_device_metadata_request=True)

    def _accepted(self) -> tuple[bytes, ...]:
        section = sha256(f"starts:{self._value}".encode()).hexdigest()
        self.result = ExchangeResult("restarting", section=section)
        return ()

    def _report(self, admin: admin_pb2.AdminMessage) -> tuple[bytes, ...]:
        if (
            self.write_started
            or admin.WhichOneof("payload_variant") != "get_device_metadata_response"
        ):
            return ()
        starts = self._starts
        revision = self._revision(mesh_pb2.MyNodeInfo(reboot_count=starts))
        uncounted = None if starts else "owner_restart_uncounted"
        if self._checks:
            # Opening a port can start some boards once more, so a higher count is a restart too.
            assert self._value is not None
            state = "verified" if starts >= self._value else "mismatch"
            self.result = ExchangeResult(state, starts, revision)
        elif self._value is None:
            self.result = ExchangeResult("read", starts, revision, uncounted)
        elif uncounted:
            self.result = ExchangeResult("rejected", starts, revision, uncounted)
        elif self._expected != revision or self._value != starts + 1:
            self.result = ExchangeResult("rejected", starts, revision, "owner_changed")
        else:
            message = admin_pb2.AdminMessage(reboot_seconds=RESTART_SECONDS)
            outgoing = self._send(message, reply=False)
            self.write_started = True
            return (outgoing,)
        return ()
