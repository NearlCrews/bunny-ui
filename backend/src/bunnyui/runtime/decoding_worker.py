"""Run decoding jobs beside the source supervisor, the only role that can open channel keys.

A key is opened for one batch and then dropped. Nothing here connects to a radio or a broker.
"""

import json
import sys
from collections.abc import Callable
from threading import Event, Thread

from bunnyui.domain.ingestion import MeshObservation
from bunnyui.domain.observations import utc_now
from bunnyui.domain.runtime_sources import RuntimeChannel
from bunnyui.domain.secrets import SecretError
from bunnyui.domain.sources import SourceError
from bunnyui.ports.secrets import SecretOpener
from bunnyui.runtime.config import Config, ConfigError
from bunnyui.runtime.mqtt_source import open_channel_key
from bunnyui.runtime.source_supervisor import observation_fingerprinter, secret_opener
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.storage.database import Database
from bunnyui.storage.decoding import Decode, DecodingUnavailable, decode_batch
from bunnyui_meshtastic.codec import decode_stored
from sqlalchemy.exc import SQLAlchemyError

POLL_SECONDS = 2.0
# A pause between batches leaves the database to live traffic.
BATCH_SECONDS = 0.05
RETRY_SECONDS = 10.0


def stored_decoder(
    channel: RuntimeChannel, opener: SecretOpener, fingerprinter: HmacObservationFingerprinter
) -> Decode:
    key = open_channel_key(channel, opener)

    def decode(seen: MeshObservation) -> MeshObservation | None:
        found = decode_stored(seen, key)
        # The same digest as a copy that arrived readable, so both are one message.
        return fingerprinter.protect(found) if found is not None else None

    return decode


class DecodingWorker:
    def __init__(self, config: Config, database: Database, ready: Callable[[], bool]) -> None:
        self._config, self._database, self._ready = config, database, ready
        self._thread: Thread | None = None

    def start(self, stop: Event) -> None:
        if self._config.fixture_mode:
            return
        self._thread = Thread(target=self._run, args=(stop,), daemon=True, name="bunny-ui-decoding")
        self._thread.start()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self, stop: Event) -> None:
        wait = POLL_SECONDS
        while not stop.wait(wait):
            if not self._ready():
                continue
            try:
                wait = BATCH_SECONDS if self.run_once() else POLL_SECONDS
            except SQLAlchemyError:
                # The batch was rolled back, so the job continues where it was.
                wait = RETRY_SECONDS
            except Exception as error:
                # Never the message, which could describe a packet.
                event = {"event": "decoding_failed", "error": type(error).__name__}
                print(json.dumps(event), file=sys.stderr)
                wait = RETRY_SECONDS

    def run_once(self) -> bool:
        return decode_batch(self._database, self._open, utc_now())

    def _open(self, channel: RuntimeChannel) -> Decode:
        try:
            return stored_decoder(
                channel, secret_opener(self._config), observation_fingerprinter(self._config)
            )
        except SourceError, SecretError, ConfigError, ValueError, OSError:
            raise DecodingUnavailable("channel_key_unavailable") from None
