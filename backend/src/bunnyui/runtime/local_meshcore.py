"""Drive the name of a MeshCore radio from its collector's read loop."""

from bunnyui.domain.owner_management import OwnerJob, OwnerProfile
from bunnyui.domain.setting_exchange import SettingExchange
from bunnyui.runtime.setting_driver import SettingDriver
from bunnyui_meshcore.local_name import CompanionNameExchange, RepeaterNameExchange
from bunnyui_meshcore.remote_name import RemoteNameExchange


class MeshCoreSettingDriver(SettingDriver[bytes]):
    def _open(self, job: OwnerJob, profile: OwnerProfile) -> SettingExchange[bytes]:
        key = self._revision_key(job, profile)
        if job.remote is not None and job.action == "remote_read" and profile.role == "companion":
            return RemoteNameExchange(job.remote.public_key, revision_key=key)
        if profile.role == "companion" and job.action in ("read", "rename"):
            return CompanionNameExchange(
                profile.native_id,
                revision_key=key,
                expected_revision=job.expected_revision,
                name=None if job.value is None else str(job.value),
            )
        if profile.role == "repeater" and job.action == "read":
            return RepeaterNameExchange(profile.native_id, revision_key=key)
        raise ValueError("unsupported_meshcore_setting")
