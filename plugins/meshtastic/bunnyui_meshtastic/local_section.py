"""Change one number in a configuration section of the radio at the other end of the link."""

from abc import abstractmethod
from hashlib import sha256

from bunnyui.domain.setting_exchange import ExchangeResult, require_revision
from google.protobuf.message import Message

from bunnyui_meshtastic.generated.meshtastic import admin_pb2, config_pb2
from bunnyui_meshtastic.local_exchange import LocalExchange


def _digest(section: Message) -> str:
    return sha256(section.SerializeToString(deterministic=True)).hexdigest()


class LocalSectionExchange[Section: Message](LocalExchange):
    """Read the complete section, change one field, and compare the complete result.

    Without a value it only reads. The firmware restarts after some changes. Such an exchange ends
    at the answer, and a second one with `expected_section` checks the restarted radio.
    """

    request: admin_pb2.AdminMessage.ConfigType
    restarts = False

    def __init__(
        self,
        node_number: int,
        *,
        revision_key: bytes,
        expected_revision: str | None = None,
        value: int | None = None,
        expected_section: str | None = None,
    ) -> None:
        super().__init__(node_number, revision_key)
        if value is not None:
            self._require(value)
            if expected_section is None:
                require_revision(expected_revision)
        elif expected_revision is not None or expected_section is not None:
            raise ValueError("invalid_owner_action")
        self._expected = expected_revision
        self._value = value
        # The digest of the complete section that the radio should report after the change.
        self._section = expected_section
        self._checks = expected_section is not None

    @abstractmethod
    def _require(self, value: int) -> None:
        """Raise an error for a value that this field cannot have."""

    @abstractmethod
    def _part(self, config: config_pb2.Config) -> Section | None:
        """The section, if the message holds it."""

    @abstractmethod
    def _get(self, section: Section) -> int: ...

    @abstractmethod
    def _set(self, section: Section, value: int) -> None: ...

    def _kept(self, section: Section) -> bool:
        """Whether the radio reports the complete section that this change wrote."""
        return _digest(section) == self._section

    def _blocked(self, section: Section) -> str | None:
        """Say why this radio's value cannot change, although it can be read."""
        return None

    def _request(self) -> admin_pb2.AdminMessage:
        return admin_pb2.AdminMessage(get_config_request=self.request)

    def _accepted(self) -> tuple[bytes, ...]:
        if self.restarts:
            self.result = ExchangeResult("restarting", section=self._section)
        elif not self._checks:
            self._checks = True
            return (self._read(),)
        return ()

    def _report(self, admin: admin_pb2.AdminMessage) -> tuple[bytes, ...]:
        if admin.WhichOneof("payload_variant") != "get_config_response" or (
            self.write_started and not self._checks
        ):
            return ()
        section = self._part(admin.get_config_response)
        if section is None:
            return ()
        reported, revision = self._get(section), self._revision(section)
        blocked = self._blocked(section)
        if self._checks:
            state = "verified" if self._kept(section) else "mismatch"
            self.result = ExchangeResult(state, reported, revision)
        elif self._value is None:
            self.result = ExchangeResult("read", reported, revision, blocked)
        elif blocked:
            self.result = ExchangeResult("rejected", reported, revision, blocked)
        elif self._expected != revision:
            self.result = ExchangeResult("rejected", reported, revision, "owner_changed")
        elif reported == self._value:
            self.result = ExchangeResult("verified", reported, revision)
        else:
            update = admin_pb2.AdminMessage()
            update.set_config.CopyFrom(admin.get_config_response)
            edited = self._part(update.set_config)
            assert edited is not None
            self._set(edited, self._value)
            self._section = _digest(edited)
            outgoing = self._send(update, reply=False)
            self.write_started = True
            return (outgoing,)
        return ()
