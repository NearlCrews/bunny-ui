"""Source administration seals secrets before crossing the persistence port."""

import base64
import json
import re
from uuid import NAMESPACE_URL, uuid4, uuid5

from bunnyui.domain.direct_sources import DirectSettings, DirectSource
from bunnyui.domain.meshcore_sources import MeshCoreSettings, MeshCoreSource
from bunnyui.domain.observations import Protocol, WorkReceipt
from bunnyui.domain.positions import valid_coordinates
from bunnyui.domain.secrets import SealedSecret, SecretBinding
from bunnyui.domain.sources import (
    Channel,
    Enrollment,
    MqttSettings,
    MqttSource,
    Network,
    NodeData,
    SourceCheck,
    SourceError,
    SourceMutation,
    node_number,
)
from bunnyui.ports.secrets import SecretFingerprinter, SecretSealer
from bunnyui.ports.sources import SourceRepository


class SourceService:
    def __init__(
        self,
        repository: SourceRepository,
        sealer: SecretSealer | None,
        fingerprinter: SecretFingerprinter | None = None,
    ) -> None:
        self._repository, self._sealer = repository, sealer
        self._fingerprinter = fingerprinter

    def networks(self) -> tuple[Network, ...]:
        return self._repository.networks()

    def create_network(
        self,
        name: str,
        actor: str,
        request_key: str,
        protocol: str = Protocol.MESHTASTIC.value,
    ) -> Network:
        if not 1 <= len(name.strip()) <= 120 or any(ord(c) < 32 for c in name):
            raise SourceError("invalid_network_name")
        if protocol not in {item.value for item in Protocol}:
            raise SourceError("invalid_network_protocol")
        return self._repository.create_network(name.strip(), actor, request_key, protocol)

    def sources(self) -> tuple[MqttSource, ...]:
        return self._repository.sources()

    def direct_sources(self) -> tuple[DirectSource, ...]:
        return self._repository.direct_sources()

    def save_direct_source(
        self,
        settings: DirectSettings,
        actor: str,
        request_key: str,
        source_id: str | None = None,
        revision: int | None = None,
        *,
        allow_command_controls: bool = False,
    ) -> SourceMutation:
        """Save a direct source.

        `allow_command_controls` states that the caller holds radio:command. Without it, a
        source whose saved or submitted settings enable a command or proxy control is refused.
        """
        target = source_id or "source-" + uuid4().hex
        return self._repository.save_direct_source(
            settings,
            actor,
            target,
            revision,
            request_key,
            allow_command_controls=allow_command_controls,
        )

    def meshcore_sources(self) -> tuple[MeshCoreSource, ...]:
        return self._repository.meshcore_sources()

    def save_meshcore_source(
        self,
        settings: MeshCoreSettings,
        actor: str,
        request_key: str,
        source_id: str | None = None,
        revision: int | None = None,
    ) -> SourceMutation:
        target = source_id or "source-" + uuid4().hex
        return self._repository.save_meshcore_source(settings, actor, target, revision, request_key)

    def prepare_login(
        self, credentials: tuple[str, str] | None, source_id: str | None, request_key: str
    ) -> tuple[str, SealedSecret | None, str | None]:
        # A create proposes a new ID each time, because its request key can be reused after it
        # expires. Its retry fingerprint therefore binds to the request instead of the new ID.
        target = source_id or "source-" + uuid4().hex
        retry_owner = source_id or "source-" + uuid5(NAMESPACE_URL, request_key).hex
        secret = None
        secret_fingerprint = None
        if credentials is not None:
            sealer, fingerprinter = self._check_credentials(credentials)
            username, password = credentials
            raw = json.dumps(
                {"username": username, "password": password},
                sort_keys=True,
                ensure_ascii=True,
                separators=(",", ":"),
            ).encode("ascii")
            secret_fingerprint = fingerprinter.fingerprint(
                raw, SecretBinding("mqtt_credentials", "source", retry_owner)
            )
            secret = sealer.seal(raw, SecretBinding("mqtt_credentials", "source", target))
        return target, secret, secret_fingerprint

    def _check_credentials(
        self, credentials: tuple[str, str]
    ) -> tuple[SecretSealer, SecretFingerprinter]:
        """Refuse a login that cannot be stored, and return what stores it."""
        if self._sealer is None:
            raise SourceError("secret_storage_unavailable", 503)
        if self._fingerprinter is None:
            raise SourceError("secret_fingerprint_unavailable", 503)
        username, password = credentials
        if (
            len(username.encode()) > 256
            or len(password.encode()) > 4096
            or any(c in username or c in password for c in ("\x00", "\r", "\n"))
        ):
            raise SourceError("invalid_broker_credentials")
        return self._sealer, self._fingerprinter

    def save_source(
        self,
        settings: MqttSettings,
        credentials: tuple[str, str] | None,
        actor: str,
        request_key: str,
        source_id: str | None = None,
        revision: int | None = None,
        *,
        new_host_drops_secret: bool = False,
    ) -> SourceMutation:
        target, secret, secret_fingerprint = self.prepare_login(credentials, source_id, request_key)
        return self._repository.save_source(
            settings,
            secret,
            actor,
            target,
            revision,
            request_key,
            secret_fingerprint,
            new_host_drops_secret=new_host_drops_secret,
        )

    def delete_source(
        self,
        source_id: str,
        revision: int,
        actor: str,
        request_key: str,
        *,
        allow_command_controls: bool = False,
    ) -> SourceMutation:
        """Delete a source of any kind. `allow_command_controls` is as in `save_direct_source`."""
        return self._repository.delete_source(
            source_id,
            revision,
            actor,
            request_key,
            allow_command_controls=allow_command_controls,
        )

    def channels(self, network_id: str) -> tuple[Channel, ...]:
        return self._repository.channels(network_id)

    def prepare_channel(
        self, network_id: str, name: str, key: str, mode: str
    ) -> tuple[str, SealedSecret, str]:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,31}", name) or mode not in {
            "aes_ctr",
            "aes_ccm",
        }:
            raise SourceError("invalid_channel")
        try:
            raw = base64.b64decode(key, validate=True)
        except ValueError:
            raise SourceError("invalid_channel_key") from None
        # Explicit short PSKs follow the pinned Meshtastic channel convention.
        if len(raw) == 1:
            if raw[0] == 0:
                raise SourceError("unencrypted_channel_needs_no_key")
            default = bytearray.fromhex("d4f1bb3a20290759f0bcffabcf4e6901")
            default[-1] = (default[-1] + raw[0] - 1) % 256
            raw = bytes(default)
        elif 2 <= len(raw) < 16:
            raw = raw.ljust(16, b"\0")
        elif 16 < len(raw) < 32:
            raw = raw.ljust(32, b"\0")
        if len(raw) not in {16, 32}:
            raise SourceError("invalid_channel_key")
        if self._sealer is None:
            raise SourceError("secret_storage_unavailable", 503)
        if self._fingerprinter is None:
            raise SourceError("secret_fingerprint_unavailable", 503)
        channel_id = "channel-" + uuid5(NAMESPACE_URL, f"{network_id}:{name}:{mode}").hex
        binding = SecretBinding("channel_key", "channel", channel_id)
        secret_fingerprint = self._fingerprinter.fingerprint(raw, binding)
        secret = self._sealer.seal(raw, binding)
        return channel_id, secret, secret_fingerprint

    def save_channel(
        self,
        network_id: str,
        name: str,
        key: str,
        mode: str,
        actor: str,
        request_key: str,
        revision: int | None = None,
    ) -> Channel:
        channel_id, secret, secret_fingerprint = self.prepare_channel(network_id, name, key, mode)
        return self._repository.save_channel(
            network_id,
            name,
            mode,
            secret,
            actor,
            channel_id,
            revision,
            request_key,
            secret_fingerprint,
        )

    def enroll(self, source_id: str, native_id: str, actor: str, request_key: str) -> Enrollment:
        return self._repository.enroll(source_id, node_number(native_id), actor, request_key)

    def node_data(self, node_id: str) -> NodeData:
        return self._repository.node_data(node_id)

    def enqueue_check(self, source_id: str, actor: str, request_key: str) -> SourceCheck:
        return self._repository.enqueue_check(source_id, actor, request_key)

    def check(self, check_id: str) -> SourceCheck:
        return self._repository.check(check_id)

    def override_position(
        self,
        node_id: str,
        longitude: float | None,
        latitude: float | None,
        actor: str,
        request_key: str,
    ) -> WorkReceipt:
        if (longitude is None) != (latitude is None):
            raise SourceError("invalid_position")
        if (
            longitude is not None
            and latitude is not None
            and not valid_coordinates(longitude, latitude)
        ):
            raise SourceError("invalid_position")
        return self._repository.override_position(node_id, longitude, latitude, actor, request_key)
