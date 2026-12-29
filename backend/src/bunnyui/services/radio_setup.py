"""The steps for a new radio: search, check, code, and connection. And a mesh without a radio."""

from dataclasses import replace
from uuid import NAMESPACE_URL, uuid5

from bunnyui.domain.auth import Principal
from bunnyui.domain.radio_settings import RadioTransport
from bunnyui.domain.radio_setup import (
    PUBLIC_CHANNEL,
    PUBLIC_CHANNEL_KEY,
    PUBLIC_PASSWORD,
    PUBLIC_SERVER,
    PUBLIC_USERNAME,
    RadioAddress,
    RadioCheck,
    RadioConnection,
    RadioSearch,
    pairing_code,
    public_topics,
)
from bunnyui.domain.secrets import SecretBinding
from bunnyui.domain.sources import MqttSettings, SourceError
from bunnyui.ports.radio_setup import RadioFinder, RadioSetupRepository
from bunnyui.ports.secrets import SecretSealer
from bunnyui.services.auth import actor_id
from bunnyui.services.sources import SourceService


def code_binding(check_id: str) -> SecretBinding:
    return SecretBinding("bluetooth_code", "radio_check", check_id)


class RadioSetupService:
    def __init__(
        self,
        repository: RadioSetupRepository,
        sources: SourceService,
        sealer: SecretSealer | None,
        finder: RadioFinder | None,
    ) -> None:
        self._repository, self._sources = repository, sources
        self._sealer, self._finder = sealer, finder

    def search(self, transport: RadioTransport) -> RadioSearch:
        """Name the radios that are present. None of them is opened."""
        if self._finder is None:
            return RadioSearch(transport, "not_set_up")
        found = self._finder.search(transport)
        saved = self._repository.saved_radios()
        radios = [radio.known_from(saved) for radio in found.radios]
        # The ones that a person can still pick come first.
        radios.sort(key=lambda radio: radio.source_id is not None)
        return RadioSearch(transport, found.state, tuple(radios))

    def begin(self, principal: Principal, address: RadioAddress, request_key: str) -> RadioCheck:
        return self._repository.begin(address, actor_id(principal), request_key)

    def check(self, check_id: str) -> RadioCheck:
        return self._repository.get(check_id)

    def enter_code(self, check_id: str, code: str) -> RadioCheck:
        if self._sealer is None:
            raise SourceError("secret_storage_unavailable", 503)
        value = pairing_code(code).encode("ascii")
        # The ID comes from a request. Only the ID of a stored check becomes part of a binding.
        check = self._repository.get(check_id)
        return self._repository.store_code(
            check.id, self._sealer.seal(value, code_binding(check.id))
        )

    def cancel(self, principal: Principal, check_id: str) -> RadioCheck:
        return self._repository.cancel(check_id, actor_id(principal))

    def connect(
        self, principal: Principal, check_id: str, name: str, network_id: str | None
    ) -> RadioConnection:
        return self._repository.connect(
            check_id,
            name.strip(),
            network_id,
            actor_id(principal),
            allow_command_controls="radio:command" in principal.permissions,
        )

    def watch(
        self,
        principal: Principal,
        region: str,
        area: str | None,
        server: tuple[str, int, bool] | None,
        credentials: tuple[str, str] | None,
        replaces: tuple[str, int] | None,
        network_id: str | None,
        request_key: str,
    ) -> RadioConnection:
        """Listen to the public server, or to the person's own one. Each step can be repeated.

        `replaces` names the source and the revision of an earlier attempt that did not work.
        """
        if server is None:
            server, credentials = (PUBLIC_SERVER, 1883, False), (PUBLIC_USERNAME, PUBLIC_PASSWORD)
        hostname, port, tls = server
        # Checked before the first change, so that a refused server or login leaves nothing behind.
        settings = MqttSettings(
            ", ".join(filter(None, ("MQTT", region.replace("_", " "), area))),
            "not-chosen-yet",
            hostname,
            public_topics(region, area),
            port=port,
            tls=tls,
            # The public server has no encrypted port that the firmware uses, and everyone
            # knows its password. For another server, the person turned encryption off.
            allow_insecure=not tls,
            enabled=True,
        )
        if credentials is not None:
            self._sources.check_credentials(credentials)
        actor = actor_id(principal)
        source_id, revision = replaces or (None, None)
        network = self._repository.watched_network(actor, network_id, source_id)
        if not any(
            channel.name == PUBLIC_CHANNEL for channel in self._sources.channels(network.id)
        ):
            self._sources.save_channel(
                network.id,
                PUBLIC_CHANNEL,
                PUBLIC_CHANNEL_KEY,
                "aes_ctr",
                actor,
                _step(request_key, "channel"),
            )
        saved = self._sources.save_source(
            replace(settings, network_id=network.id),
            credentials,
            actor,
            _step(request_key, "source"),
            source_id,
            revision,
            new_host_drops_secret=True,
        )
        return RadioConnection(saved.id, saved.revision, network.id)


def _step(request_key: str, name: str) -> str:
    return uuid5(NAMESPACE_URL, f"{request_key}:{name}").hex
