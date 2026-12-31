"""Drive the settings of a Meshtastic radio from its collector's read loop."""

import asyncio
from collections import deque
from collections.abc import Callable, Collection

from bunnyui.domain.owner_management import (
    SETTING_ACTIONS,
    OwnerJob,
    OwnerProfile,
    OwnerQualification,
)
from bunnyui.ports.commands import CommandWriter
from bunnyui.runtime.setting_driver import SettingDriver
from bunnyui.storage.owner_management import PostgresOwnerManagement
from bunnyui_meshtastic.command_wire import MAX_COMMAND_FRAME
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2, portnums_pb2
from bunnyui_meshtastic.local_display import LocalDisplayExchange
from bunnyui_meshtastic.local_exchange import LocalExchange
from bunnyui_meshtastic.local_owner import LocalOwnerExchange
from bunnyui_meshtastic.local_preset import LocalPresetExchange
from bunnyui_meshtastic.local_restart import LocalRestartExchange
from bunnyui_meshtastic.remote_owner import RemoteOwnerExchange
from google.protobuf.message import DecodeError


class LocalOwnerDriver(SettingDriver[mesh_pb2.FromRadio]):
    """The settings of a Meshtastic radio, on the connection that also serves its apps."""

    def __init__(
        self,
        repository: PostgresOwnerManagement,
        generation: int,
        epoch: str,
        lock: asyncio.Lock,
        binding: Callable[[], OwnerProfile | None],
        local_public_key: Callable[[], bytes | None],
        starts: Callable[[], int],
        *,
        waiting: Callable[[], bool],
        changed: Callable[[], None],
        remote_tested: Collection[OwnerQualification] = (),
    ) -> None:
        super().__init__(
            repository, generation, epoch, lock, binding, waiting=waiting, changed=changed
        )
        self._local_public_key = local_public_key
        self._starts = starts
        self._remote_tested = remote_tested
        # The connected radio, the radio that a request was for, and the ID of the request.
        self._sent: deque[tuple[int, int, int]] = deque(maxlen=128)

    def new_connection(self) -> None:
        super().new_connection()
        self._sent.clear()

    def _open(self, job: OwnerJob, profile: OwnerProfile) -> LocalExchange:
        node = int(profile.native_id[1:], 16)
        key = self._revision_key(job, profile)
        if job.remote is not None:
            return RemoteOwnerExchange(
                node,
                int(job.remote.native_id[1:], 16),
                bytes.fromhex(job.remote.public_key),
                self._remote_tested,
                revision_key=key,
                expected_revision=job.expected_revision,
                long_name=None if job.value is None else str(job.value),
            )
        if job.action == "read" or job.action == "rename":
            return LocalOwnerExchange(
                node,
                job.action,
                revision_key=key,
                local_public_key=self._local_public_key(),
                expected_revision=job.expected_revision,
                long_name=None if job.value is None else str(job.value),
            )
        value = None if job.value is None else int(job.value)
        if job.action in SETTING_ACTIONS["restart"]:
            return LocalRestartExchange(
                node,
                self._starts(),
                revision_key=key,
                expected_revision=job.expected_revision,
                value=value,
                expected_section=job.expected_section,
            )
        section = (
            LocalPresetExchange if job.action in SETTING_ACTIONS["preset"] else LocalDisplayExchange
        )
        return section(
            node,
            revision_key=key,
            expected_revision=job.expected_revision,
            value=value,
            expected_section=job.expected_section,
        )

    async def _write(self, writer: CommandWriter, body: bytes) -> None:
        assert self._profile is not None and isinstance(self._exchange, LocalExchange)
        node = int(self._profile.native_id[1:], 16)
        remote = self._job.remote if self._job is not None else None
        target = node if remote is None else int(remote.native_id[1:], 16)
        self._sent.append((node, target, self._exchange.pending_id))
        await super()._write(writer, body)

    async def receive(self, writer: CommandWriter, raw: bytes) -> bool:
        """Keep the replies, including late ones, out of observation and phone feeds."""
        if not self._sent or len(raw) > MAX_COMMAND_FRAME:
            return False
        try:
            frame = mesh_pb2.FromRadio.FromString(raw)
            packet = frame.packet
            sender, id = getattr(packet, "from"), packet.decoded.request_id
            if (
                packet.decoded.portnum not in (portnums_pb2.ADMIN_APP, portnums_pb2.ROUTING_APP)
                or (sender == packet.to and packet.via_mqtt)
                or not any(
                    (node, sent) == (packet.to, id) and sender in (node, target)
                    for node, target, sent in self._sent
                )
            ):
                return False
        except DecodeError:
            return False
        await self.answer(writer, frame)
        return True
