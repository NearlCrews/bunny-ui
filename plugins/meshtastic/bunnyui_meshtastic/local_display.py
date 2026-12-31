"""Read or change how long the display of the radio at the other end of the link stays on.

The firmware answers a changed timeout, saves it, and restarts a few seconds later. The exchange
that sent it therefore ends at the answer. A second exchange compares the complete section that
the restarted radio reports with the one that was sent.
"""

from hashlib import sha256

from bunnyui.domain.display_timeouts import valid_display_timeout
from bunnyui.domain.setting_exchange import ExchangeResult, require_revision

from bunnyui_meshtastic.generated.meshtastic import admin_pb2, config_pb2
from bunnyui_meshtastic.local_exchange import LocalExchange


def _digest(display: config_pb2.Config.DisplayConfig) -> str:
    return sha256(display.SerializeToString(deterministic=True)).hexdigest()


class LocalDisplayExchange(LocalExchange):
    """Without a revision or a section it reads. A section checks the radio after its restart."""

    def __init__(
        self,
        node_number: int,
        *,
        revision_key: bytes,
        expected_revision: str | None = None,
        seconds: int | None = None,
        expected_section: str | None = None,
    ) -> None:
        super().__init__(node_number, revision_key)
        if seconds is not None:
            if not valid_display_timeout(seconds):
                raise ValueError("invalid_display_timeout")
            if expected_section is None:
                require_revision(expected_revision)
        elif expected_revision is not None or expected_section is not None:
            raise ValueError("invalid_owner_action")
        self._expected = expected_revision
        self._seconds = seconds
        # The digest of the complete section that the radio should report after its restart.
        self._section = expected_section
        self._checks = expected_section is not None

    def _request(self) -> admin_pb2.AdminMessage:
        return admin_pb2.AdminMessage(
            get_config_request=admin_pb2.AdminMessage.ConfigType.DISPLAY_CONFIG
        )

    def _accepted(self) -> tuple[bytes, ...]:
        self.result = ExchangeResult("restarting", section=self._section)
        return ()

    def _report(self, admin: admin_pb2.AdminMessage) -> tuple[bytes, ...]:
        if (
            self.write_started
            or admin.WhichOneof("payload_variant") != "get_config_response"
            or admin.get_config_response.WhichOneof("payload_variant") != "display"
        ):
            return ()
        display = admin.get_config_response.display
        reported, revision = display.screen_on_secs, self._revision(display)
        if self._checks:
            state = "verified" if _digest(display) == self._section else "mismatch"
            self.result = ExchangeResult(state, reported, revision)
        elif self._seconds is None:
            self.result = ExchangeResult("read", reported, revision)
        elif self._expected != revision:
            self.result = ExchangeResult("rejected", reported, revision, "owner_changed")
        elif reported == self._seconds:
            self.result = ExchangeResult("verified", reported, revision)
        else:
            update = admin_pb2.AdminMessage()
            update.set_config.display.CopyFrom(display)
            update.set_config.display.screen_on_secs = self._seconds
            self._section = _digest(update.set_config.display)
            outgoing = self._send(update, reply=False)
            self.write_started = True
            return (outgoing,)
        return ()
