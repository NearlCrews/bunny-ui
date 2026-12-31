"""Bounded observation-only PhoneAPI session with conservative cache classification."""

import hashlib
import json
import math
import re
import secrets
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from threading import Lock

from bunnyui.domain.ingestion import (
    MeshObservation,
    NeighborEntry,
    NeighborReport,
    metric_state_key,
)
from bunnyui.domain.mqtt_proxy import FirmwareMqtt
from google.protobuf.message import DecodeError

from bunnyui_meshtastic.cached_packets import cached_packet_kind
from bunnyui_meshtastic.codec import decode_packet
from bunnyui_meshtastic.command_wire import radio_generated
from bunnyui_meshtastic.generated.meshtastic import (
    config_pb2,
    mesh_pb2,
    portnums_pb2,
    telemetry_pb2,
)
from bunnyui_meshtastic.metadata import MAX_NEIGHBORS
from bunnyui_meshtastic.radio_settings import settings_key

MAX_FRAME = 512
MAX_HANDSHAKE_FRAMES = 16_384
MAX_HANDSHAKE_BYTES = 8 * 1024 * 1024
MAX_NODE_RECORDS = 10_000
MAX_SNAPSHOT_FIELDS = 64
# An older entry says nothing about how the radios are connected now.
MAX_HEARD_AGE = timedelta(days=1)
# Undecodable frames tolerated between two configuration requests. The radio
# replays the same stored catalog for each request, so the budget restarts there.
MAX_MALFORMED_FRAMES = 64
MAX_CHANNEL_NAME_BYTES = 32
_VERSION = re.compile(r"2\.(\d+)\.(\d+)(?:[.\-][A-Za-z0-9+._-]+)?")
_RESERVED = {0, 1, 69420, 69421}
MAX_CLOCK_LEAD = timedelta(minutes=5)
_LOCAL_STATE = "local_radio_state_not_rf_reception"
# The two cache reasons that a local probe alone can cause.
_PROBE_REASONS = frozenset(
    {"configuration_cache_or_pending_probe", "reception_predates_verification"}
)
# The cache reasons that a report from the radio about itself always has.
_OWN_REPORT_REASONS = frozenset({_LOCAL_STATE, "firmware_cache_semantics_unverified"})
# The display names of the pinned firmware, which are also its MQTT channel names.
PRESET_NAMES = {
    0: "LongFast",
    1: "LongSlow",
    3: "MediumSlow",
    4: "MediumFast",
    5: "ShortSlow",
    6: "ShortFast",
    7: "LongMod",
    8: "ShortTurbo",
    9: "LongTurbo",
    10: "LiteFast",
    11: "LiteSlow",
    12: "NarrowFast",
    13: "NarrowSlow",
    14: "TinyFast",
    15: "TinySlow",
    16: "MediumTurbo",
}


class SessionError(ValueError):
    """Finite protocol failure without radio fields, bodies, or configuration."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def supported_firmware(version: str) -> bool:
    parsed = _VERSION.fullmatch(version)
    return parsed is not None and int(parsed[1]) >= 8 and len(version) <= 64


def _channel_name(value: str) -> str | None:
    """Return a displayable local name. MQTT topic restrictions do not apply here."""
    if len(value.encode()) > MAX_CHANNEL_NAME_BYTES or any(
        ord(char) < 32 or 127 <= ord(char) < 160 for char in value
    ):
        return None
    return value


class RadioSession:
    def __init__(
        self,
        expected_node_id: str,
        *,
        nonce_factory: Callable[[], int] | None = None,
        retain_mqtt: bool = False,
    ) -> None:
        if not re.fullmatch(r"![0-9a-fA-F]{8}", expected_node_id):
            raise SessionError("invalid_expected_identity")
        self._expected = int(expected_node_id[1:], 16)
        self._retain_mqtt = retain_mqtt
        self.mqtt_config: FirmwareMqtt | None = None
        self.mqtt_channels: dict[int, tuple[str, bool, bool]] = {}
        self.mqtt_ignore: bool | None = None
        self.mqtt_native_network = False
        # What this radio passes on to its MQTT server. Neither fact needs an account or a key.
        self._mqtt_enabled = False
        self._uplink_channels: set[int] = set()
        if self._expected in {0, 0xFFFFFFFF}:
            raise SessionError("invalid_expected_identity")
        self._nonce_factory = nonce_factory or (lambda: secrets.randbits(32))
        self._nonce: int | None = None
        self._pending: int | None = None
        self._seen_identity = False
        self._seen_metadata = False
        self._reboot_count: int | None = None
        self._first_received: datetime | None = None
        self._frame_count = self._byte_count = self._node_count = 0
        self._recent_malformed = 0
        # An empty name stands for the name that the firmware derives from the modem settings.
        self._channels: dict[int, str] = {}
        self._default_channel: str | None = None
        self._snapshots: dict[int, dict[str, bytes]] = {}
        # What the radio heard directly before this session. Later receptions speak for themselves.
        self._heard: dict[int, NeighborEntry] | None = {}
        self._snapshot_lock = Lock()
        self.snapshot_suppressed = 0
        self.unusable_snapshots = 0
        self.malformed_frames = 0
        self.unknown_frames = 0
        self.rejected_packets = 0
        self.demotion_counts: dict[str, int] = {}
        self.probe_demotions = 0
        self.radio_time_untrusted = False
        self.ready = False
        self.firmware: str | None = None
        self.firmware_reported_at: datetime | None = None
        self.board: int | None = None
        self.role: int | None = None
        self.local_public_key: bytes | None = None
        self.node_id: int | None = None
        self.command_hop_limit: int | None = None
        self.command_tx_enabled: bool | None = None
        # None for custom modem settings, whose airtime is unknown.
        self.modem_preset: str | None = None
        self._lora: config_pb2.Config.LoRaConfig | None = None
        # The index and the name of the channel that can decide the frequency.
        self._primary: tuple[int, str] | None = None
        # The radio's own latest report. Another sender's claim never changes it.
        self.channel_utilization: float | None = None
        self.channel_utilization_at: datetime | None = None
        self.command_channels: set[int] = set()
        self.liveness_sequence = 0
        self.last_liveness_at: datetime | None = None
        self.last_reason: str | None = None

    @property
    def pending_probe(self) -> bool:
        return self._pending is not None

    @property
    def starts(self) -> int:
        """How often the radio started, as this connection reported it. Zero means unknown."""
        return self._reboot_count or 0

    @property
    def settings_key(self) -> str | None:
        """Identify the LoRa settings of a complete configuration, for this installation only."""
        if not self.ready or self.pending_probe or self._lora is None:
            return None
        name = self._primary[1] if self._primary is not None else None
        return settings_key(self._lora, name, self._default_channel)

    def _reset_configuration(self) -> None:
        """Forget every fact that a configuration response supplies.

        Only the response that completes with the present nonce may supply them. A partial,
        stale, or interrupted response must not leave any of its settings behind.
        """
        if self._heard is not None:
            self._heard.clear()
        self.local_public_key = None
        self.role = None
        self._channels.clear()
        self._default_channel = None
        self.command_hop_limit = None
        self.command_tx_enabled = None
        self.modem_preset = None
        self._lora = self._primary = None
        self.command_channels.clear()
        self.mqtt_config = None
        self.mqtt_channels.clear()
        self.mqtt_ignore = None
        self.mqtt_native_network = False
        self._mqtt_enabled = False
        self._uplink_channels.clear()

    def _begin(self) -> bytes:
        if self._nonce is None:
            value = self._nonce_factory()
            if not 0 <= value <= 0xFFFFFFFF:
                raise SessionError("invalid_probe_nonce")
        else:
            value = (self._nonce + 1) & 0xFFFFFFFF
        while value in _RESERVED:
            value = (value + 1) & 0xFFFFFFFF
        self._nonce = self._pending = value
        self._seen_identity = self._seen_metadata = False
        self._reset_configuration()
        self._frame_count = self._byte_count = self._node_count = 0
        self._recent_malformed = 0
        return mesh_pb2.ToRadio(want_config_id=value).SerializeToString()

    def start(self) -> bytes:
        if self._nonce is not None:
            raise SessionError("session_already_started")
        return self._begin()

    def probe(self) -> bytes:
        """Fresh correlated local read, with no RF packet or configuration write."""
        if not self.ready:
            raise SessionError("session_not_ready")
        if self.pending_probe:
            raise SessionError("probe_in_progress")
        return self._begin()

    def heartbeat(self) -> bytes:
        """Nonce zero is a local keepalive; nonce one would transmit NodeInfo."""
        if self._nonce is None:
            raise SessionError("session_not_started")
        return mesh_pb2.ToRadio(heartbeat=mesh_pb2.Heartbeat(nonce=0)).SerializeToString()

    def _cache_reason(
        self,
        packet: mesh_pb2.MeshPacket,
        at: datetime,
        *,
        ignore_pending: bool = False,
        not_before: datetime | None = None,
    ) -> str | None:
        """Return why a packet is not proven fresh. `not_before` replaces the last verification."""
        if not self.ready or (self.pending_probe and not ignore_pending):
            return "configuration_cache_or_pending_probe"
        if not self.firmware or not self.firmware.startswith("2.8."):
            return "firmware_cache_semantics_unverified"
        if packet.WhichOneof("payload_variant") == "decoded":
            try:
                if cached_packet_kind(packet) is not None:
                    return "firmware_synthetic_cache_packet"
            except DecodeError:
                return "unclassified_metadata_payload"
        if getattr(packet, "from") == self.node_id:
            return _LOCAL_STATE
        mqtt = packet.via_mqtt and packet.transport_mechanism == mesh_pb2.MeshPacket.TRANSPORT_MQTT
        if (not packet.HasField("rx_rssi") and not mqtt) or not packet.HasField("rx_time"):
            return "reception_evidence_absent"
        assert self._first_received is not None
        if packet.rx_time < int(self._first_received.timestamp()):
            return "reception_predates_connection"
        verified = not_before or self.last_liveness_at
        if verified is not None and packet.rx_time < int(verified.timestamp()):
            return "reception_predates_verification"
        if packet.rx_time < int((at - timedelta(seconds=30)).timestamp()):
            return "reception_time_stale"
        if packet.rx_time > int((at + MAX_CLOCK_LEAD).timestamp()):
            return "reception_time_untrusted"
        if packet.transport_mechanism != mesh_pb2.MeshPacket.TRANSPORT_LORA and not mqtt:
            return "reception_transport_unconfirmed"
        return None

    def reply_during_probe(
        self, packet: mesh_pb2.MeshPacket, at: datetime, *, sent_at: datetime
    ) -> MeshObservation | None:
        """Read one packet that only a local probe kept from counting as a fresh reception.

        The caller must already have matched the packet to a request that this session sent at
        `sent_at`. The radio must have received the packet since then, and every other cache
        rule still applies. The result is evidence for that one command. It is never ingested,
        and it does not change how the same packet is classified as an observation.
        """
        if self.node_id is None or self._cache_reason(packet, at) not in _PROBE_REASONS:
            return None
        if self._cache_reason(packet, at, ignore_pending=True, not_before=sent_at) is not None:
            return None
        return decode_packet(
            packet, at, receiver_id=self.node_id, channel=None, decoded_by_radio=True
        ).observation

    @staticmethod
    def _snapshot_parts(value: MeshObservation) -> dict[str, bytes]:
        parts: dict[str, bytes] = {}
        for name in ("node_claim", "position", "neighbors", "traceroute"):
            metadata = getattr(value, name)
            if metadata is not None:
                parts[name] = hashlib.sha256(
                    json.dumps(asdict(metadata), sort_keys=True, default=str).encode()
                ).digest()
        for metric in value.telemetry:
            # The digest keeps the actual name, so a change between alternatives is a change.
            parts["telemetry:" + metric_state_key(metric.name)] = hashlib.sha256(
                json.dumps(asdict(metric), sort_keys=True).encode()
            ).digest()
        return parts

    def acknowledge_cache(self, value: MeshObservation) -> bool:
        """Remember normalized metadata only after its durable admission.

        A dropped initial buffer, full queue, or failed spool must never prevent
        a later probe from retrying the snapshot. No frames or bodies are kept.
        """
        if value.ingest_class != "device_cache" or value.native_sender is None:
            return False
        parts = self._snapshot_parts(value)
        if not parts:
            return False
        with self._snapshot_lock:
            if value.native_sender not in self._snapshots:
                if len(self._snapshots) >= MAX_NODE_RECORDS:
                    return False
                self._snapshots[value.native_sender] = {}
            previous = self._snapshots[value.native_sender]
            if len(previous.keys() | parts.keys()) > MAX_SNAPSHOT_FIELDS:
                return False
            previous.update(parts)
        return True

    def _snapshot_unchanged(self, value: MeshObservation) -> bool:
        if value.native_sender is None or not (parts := self._snapshot_parts(value)):
            return False
        with self._snapshot_lock:
            previous = self._snapshots.get(value.native_sender)
            if previous is None:
                if len(self._snapshots) >= MAX_NODE_RECORDS:
                    raise SessionError("snapshot_catalog_limit")
                return False
            if len(previous.keys() | parts.keys()) > MAX_SNAPSHOT_FIELDS:
                raise SessionError("snapshot_field_limit")
            if all(previous.get(name) == digest for name, digest in parts.items()):
                self.snapshot_suppressed += 1
                return True
        return False

    def _packet(
        self, packet: mesh_pb2.MeshPacket, at: datetime, *, cache_reason: str | None = None
    ) -> tuple[MeshObservation, ...]:
        if self.node_id is None:
            self.last_reason = "packet_before_identity"
            return ()
        reason = cache_reason or self._cache_reason(packet, at)
        if (
            cache_reason is None
            and reason == "configuration_cache_or_pending_probe"
            and self.ready
            and self._cache_reason(packet, at, ignore_pending=True) is None
        ):
            self.probe_demotions += 1
        local = reason == _LOCAL_STATE and packet.WhichOneof("payload_variant") == "decoded"
        result = decode_packet(
            packet,
            at,
            receiver_id=self.node_id,
            channel=self.channel_names().get(packet.channel)
            if packet.WhichOneof("payload_variant") == "decoded"
            else None,
            ingest_class="local_report" if local else "device_cache" if reason else "live",
            decoded_by_radio=True,
            extra_notes=("direct_radio_report",) + ((reason,) if reason else ()),
        )
        self.last_reason = result.reason or reason
        value = result.observation
        if value is None:
            self.rejected_packets += 1
            return ()
        # The limit on a busy channel also needs firmware without a verified cache profile.
        if (
            cache_reason is None
            and reason in _OWN_REPORT_REASONS
            and getattr(packet, "from") == self.node_id
            and radio_generated(packet)
        ):
            for metric in value.telemetry:
                if metric.name == "channel_utilization":
                    self.channel_utilization, self.channel_utilization_at = metric.value, at
        if packet.via_mqtt and packet.transport_mechanism == mesh_pb2.MeshPacket.TRANSPORT_MQTT:
            value = replace(value, rssi_dbm=None, snr_db=None)
        if local and not any(
            (value.node_claim, value.position, value.telemetry, value.neighbors, value.traceroute)
        ):
            local = False
            value = replace(value, ingest_class="device_cache")
        if reason:
            value = replace(
                value,
                rssi_dbm=None,
                snr_db=None,
                position=replace(value.position, origin="local_report" if local else "device_cache")
                if value.position
                else None,
            )
        if cache_reason is None and reason is not None and not local:
            self.demotion_counts[reason] = self.demotion_counts.get(reason, 0) + 1
            if (
                getattr(packet, "from") != self.node_id
                and packet.HasField("rx_rssi")
                and packet.transport_mechanism == mesh_pb2.MeshPacket.TRANSPORT_LORA
                and reason
                in {
                    "reception_evidence_absent",
                    "reception_predates_connection",
                    "reception_predates_verification",
                    "reception_time_stale",
                    "reception_time_untrusted",
                }
            ):
                self.radio_time_untrusted = True
        elif reason is None:
            self.radio_time_untrusted = False
        if value.ingest_class == "device_cache" and self._snapshot_unchanged(value):
            return ()
        return (value,)

    def _node(self, node: mesh_pb2.NodeInfo, at: datetime) -> tuple[MeshObservation, ...]:
        self._node_count += 1
        if self._node_count > MAX_NODE_RECORDS:
            raise SessionError("node_catalog_limit")
        if self.node_id is None or node.num in {0, 0xFFFFFFFF}:
            self.last_reason = "node_before_identity"
            return ()
        if (
            self.pending_probe
            and self._seen_identity
            and node.num == self.node_id
            and node.HasField("user")
        ):
            key = node.user.public_key
            self.local_public_key = key if len(key) == 32 and any(key) else None
        self._remember_heard(node, at)
        result: list[MeshObservation] = []
        for field, port in (
            ("user", portnums_pb2.NODEINFO_APP),
            ("position", portnums_pb2.POSITION_APP),
            ("device_metrics", portnums_pb2.TELEMETRY_APP),
        ):
            if not node.HasField(field):
                continue
            if field == "device_metrics":
                body = telemetry_pb2.Telemetry(device_metrics=node.device_metrics)
            else:
                body = getattr(node, field)
            packet = mesh_pb2.MeshPacket(
                to=0xFFFFFFFF, channel=node.channel, via_mqtt=node.via_mqtt
            )
            setattr(packet, "from", node.num)
            if node.last_heard:
                packet.rx_time = node.last_heard
            packet.decoded.portnum = port
            packet.decoded.payload = body.SerializeToString()
            values = self._packet(packet, at, cache_reason="radio_node_database_snapshot")
            if values and not any(self._snapshot_parts(value) for value in values):
                self.unusable_snapshots += len(values)
                continue
            if field == "user" and node.num == self.node_id:
                values = tuple(
                    replace(value, notes=(*value.notes, "direct_radio_handshake"))
                    for value in values
                )
            result.extend(values)
        return tuple(result)

    def _remember_heard(self, node: mesh_pb2.NodeInfo, at: datetime) -> None:
        """Keep a radio that this one heard itself, without a relay and not over the internet."""
        if (
            self._heard is None
            or node.num == self.node_id
            or node.via_mqtt
            or not node.HasField("hops_away")
            or node.hops_away != 0
            or not math.isfinite(node.snr)
            or node.snr == 0
            or not node.last_heard
        ):
            return
        heard_at = datetime.fromtimestamp(node.last_heard, UTC)
        if at - MAX_HEARD_AGE <= heard_at <= at + MAX_CLOCK_LEAD:
            self._heard[node.num] = NeighborEntry(node.num, node.snr, min(heard_at, at))

    def _heard_before(self, at: datetime) -> tuple[MeshObservation, ...]:
        """Report once who the radio already heard, as its neighbor module would."""
        heard, self._heard = self._heard, None
        if not heard or self.node_id is None:
            return ()
        newest = sorted(heard.values(), key=lambda entry: entry.heard_at or at, reverse=True)
        packet = mesh_pb2.MeshPacket(to=0xFFFFFFFF)
        setattr(packet, "from", self.node_id)
        packet.decoded.portnum = portnums_pb2.NEIGHBORINFO_APP
        packet.decoded.payload = mesh_pb2.NeighborInfo(node_id=self.node_id).SerializeToString()
        return tuple(
            replace(value, neighbors=NeighborReport(self.node_id, tuple(newest[:MAX_NEIGHBORS])))
            for value in self._packet(packet, at, cache_reason=_LOCAL_STATE)
        )

    def consume(self, payload: bytes, received_at: datetime) -> tuple[MeshObservation, ...]:
        self.last_reason = None
        if self._nonce is None:
            raise SessionError("session_not_started")
        if received_at.tzinfo is None or received_at.utcoffset() != timedelta(0):
            raise SessionError("invalid_receive_time")
        if not 0 < len(payload) <= MAX_FRAME:
            raise SessionError("radio_frame_size_limit")
        if self.pending_probe:
            self._frame_count += 1
            self._byte_count += len(payload)
            if self._frame_count > MAX_HANDSHAKE_FRAMES or self._byte_count > MAX_HANDSHAKE_BYTES:
                raise SessionError("handshake_budget_exceeded")
        try:
            frame = mesh_pb2.FromRadio.FromString(payload)
        except DecodeError:
            # One stored record, such as a name truncated inside a character,
            # returns on every connection. Skipping it cannot hide a required
            # frame: completion still demands identity, metadata, and the nonce.
            self.malformed_frames += 1
            self._recent_malformed += 1
            if self._recent_malformed > MAX_MALFORMED_FRAMES:
                raise SessionError("malformed_radio_frame") from None
            self.last_reason = "malformed_radio_frame"
            return ()
        variant = frame.WhichOneof("payload_variant")
        if variant is None:
            # Later firmware can add variants. They carry no liveness evidence.
            self.unknown_frames += 1
            self.last_reason = "unsupported_radio_variant"
            return ()
        if self._first_received is None:
            self._first_received = received_at
        if variant == "rebooted" and frame.rebooted:
            if self.node_id is None:
                # Opening a port can restart the board. No identity exists to
                # invalidate yet, so the same request can still be answered.
                # Settings sent before the restart must not describe the later session.
                self._reset_configuration()
                self.last_reason = "radio_boot_announcement"
                return ()
            self.ready = False
            raise SessionError("radio_rebooted")
        if variant == "my_info":
            if frame.my_info.my_node_num != self._expected:
                self.ready = False
                raise SessionError("radio_identity_mismatch")
            if self._reboot_count is not None and frame.my_info.reboot_count != self._reboot_count:
                self.ready = False
                raise SessionError("radio_rebooted")
            if self._pending is not None:
                # The pinned firmware starts each configuration response with my_info.
                # Anything earlier belongs to a response that never completed.
                self._seen_metadata = False
                self._reset_configuration()
            self._reboot_count = frame.my_info.reboot_count
            self.node_id = self._expected
            self._seen_identity = True
        elif variant == "metadata":
            version = frame.metadata.firmware_version
            if not supported_firmware(version):
                raise SessionError("unsupported_firmware")
            if not self._seen_identity:
                raise SessionError("handshake_identity_missing")
            if self.firmware is not None and self.firmware != version:
                self.ready = False
                raise SessionError("radio_firmware_changed")
            if self.pending_probe:
                self.board = frame.metadata.hw_model or None
                self.firmware_reported_at = received_at
            self.firmware = version
            self._seen_metadata = True
        elif variant == "config_complete_id":
            if self._pending is None or frame.config_complete_id != self._pending:
                if self._pending is not None:
                    self._seen_identity = self._seen_metadata = False
                    self._reset_configuration()
                self.last_reason = "stale_configuration_completion"
                return ()
            if not self._seen_identity or not self._seen_metadata:
                raise SessionError("incomplete_configuration")
            self._pending = None
            self.ready = True
            self.liveness_sequence += 1
            self.last_liveness_at = received_at
            return self._heard_before(received_at)
        elif variant == "channel":
            channel = frame.channel
            if not 0 <= channel.index <= 7:
                raise SessionError("channel_catalog_limit")
            if self._retain_mqtt and channel.role in {1, 2}:
                self.mqtt_channels[channel.index] = (
                    channel.settings.name,
                    channel.settings.uplink_enabled,
                    channel.settings.downlink_enabled,
                )
            else:
                self.mqtt_channels.pop(channel.index, None)
            if channel.role in {1, 2}:
                self.command_channels.add(channel.index)
            else:
                self.command_channels.discard(channel.index)
            if channel.role in {1, 2} and channel.settings.uplink_enabled:
                self._uplink_channels.add(channel.index)
            else:
                self._uplink_channels.discard(channel.index)
            if channel.role == 1:
                self._primary = channel.index, channel.settings.name
            elif self._primary is not None and self._primary[0] == channel.index:
                self._primary = None
            name = _channel_name(channel.settings.name)
            if name is not None:
                self._channels[channel.index] = name
            else:
                # The name is optional metadata. Leave this channel unnamed
                # instead of keeping an older label or closing the session.
                self._channels.pop(channel.index, None)
                self.last_reason = "unusable_channel_name"
        elif variant == "node_info":
            return self._node(frame.node_info, received_at)
        elif variant == "config" and frame.config.HasField("device"):
            role = frame.config.device.role
            if self.pending_probe and self._seen_identity:
                self.role = role if role in config_pb2.Config.DeviceConfig.Role.values() else None
            elif role != self.role:
                # A changed role needs a fresh, complete local configuration before management.
                self.role = None
        elif variant == "config" and frame.config.WhichOneof("payload_variant") == "lora":
            lora = self._lora = frame.config.lora
            self.command_hop_limit = lora.hop_limit if 0 <= lora.hop_limit <= 7 else None
            self.command_tx_enabled = lora.tx_enabled
            self.modem_preset = PRESET_NAMES.get(lora.modem_preset) if lora.use_preset else None
            self._default_channel = self.modem_preset if lora.use_preset else "Custom"
            if self._retain_mqtt:
                self.mqtt_ignore = lora.ignore_mqtt
        elif (
            self._retain_mqtt
            and variant == "config"
            and frame.config.WhichOneof("payload_variant") == "network"
        ):
            self.mqtt_native_network = (
                frame.config.network.wifi_enabled or frame.config.network.eth_enabled
            )
        elif (
            variant == "moduleConfig" and frame.moduleConfig.WhichOneof("payload_variant") == "mqtt"
        ):
            config = frame.moduleConfig.mqtt
            self._mqtt_enabled = config.enabled
            if self._retain_mqtt:
                self.mqtt_config = FirmwareMqtt(
                    config.enabled,
                    config.encryption_enabled,
                    config.proxy_to_client_enabled,
                    config.tls_enabled,
                    config.address,
                    config.root or "msh",
                    config.username,
                    config.password,
                )
        elif variant == "packet":
            return self._packet(frame.packet, received_at)
        # Optional MQTT account data remains only in this owning session's memory.
        # Security keys, unrelated configuration, logs, and file bodies are discarded.
        return ()

    def channel_names(self) -> dict[int, str]:
        """Name the channels of the radio, as other nodes and gateways name them."""
        names = {index: name or self._default_channel for index, name in self._channels.items()}
        return {index: name for index, name in names.items() if name is not None}

    def mqtt_channel_names(self) -> dict[int, str]:
        """Resolve unnamed channels using the current verified modem preset."""
        result: dict[int, str] = {}
        for index, (name, _up, _down) in self.mqtt_channels.items():
            resolved = name or self._default_channel
            if resolved is not None:
                result[index] = resolved
        return result

    def mqtt_uplink_channels(self) -> tuple[int, ...]:
        """List the channels whose messages the radio also sends over MQTT."""
        return tuple(sorted(self._uplink_channels)) if self._mqtt_enabled else ()

    def mqtt_command_readiness(
        self, *, proxy_connected: bool
    ) -> tuple[tuple[int, ...], str | None]:
        config = self.mqtt_config
        if not self.ready or self.pending_probe or config is None:
            return (), "mqtt_configuration_unverified"
        if not config.enabled:
            return (), "radio_mqtt_disabled"
        if not config.encryption:
            return (), "mqtt_encryption_required"
        if self.mqtt_ignore is not False:
            return (), "radio_ignores_mqtt"
        if config.proxy and not proxy_connected:
            return (), "mqtt_proxy_unavailable"
        if not config.proxy and not self.mqtt_native_network:
            return (), "radio_mqtt_network_unverified"
        channels = tuple(
            sorted(index for index, (_name, up, down) in self.mqtt_channels.items() if up and down)
        )
        return (channels, None) if channels else ((), "mqtt_channel_uplink_downlink_required")
