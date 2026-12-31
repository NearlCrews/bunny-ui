"""Resolve an independent qualification and a saved grant for one setting of one target."""

from collections.abc import Collection
from dataclasses import asdict, dataclass, replace

from bunnyui.domain.auth import AuthError
from bunnyui.domain.observations import NodeNotFound
from bunnyui.domain.owner_management import (
    OwnerEnrollment,
    OwnerProfile,
    OwnerQualification,
    RadioSetting,
    RemoteTarget,
)
from bunnyui.domain.pages import selection_fingerprint
from bunnyui.domain.setting_forms import access_note, explain
from bunnyui.storage.command_routes import mqtt_only_nodes
from bunnyui.storage.command_tables import OwnerEnrollmentRow
from bunnyui.storage.fleet_evidence import Binding as Connection
from bunnyui.storage.fleet_evidence import bindings
from bunnyui.storage.models import NodeProjection, RuntimeState
from bunnyui.storage.source_tables import (
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceHealthRow,
)
from bunnyui.storage.sql_workspace import storable
from sqlalchemy.orm import Session


@dataclass(frozen=True)
class Candidate:
    profile: OwnerProfile
    generation: int
    config_revision: int
    # Set when the profile describes the radio that sends, and not the target.
    remote: RemoteTarget | None = None

    @property
    def fingerprint(self) -> str:
        return selection_fingerprint(asdict(self.profile))

    @property
    def grant(self) -> str:
        """What an owner approves: the connected radio, and a remote radio with its key."""
        if self.remote is None:
            return self.fingerprint
        return selection_fingerprint([self.fingerprint, asdict(self.remote)])


@dataclass(frozen=True)
class Local(Candidate):
    enrollment_revision: str = ""


@dataclass(frozen=True)
class Binding:
    view: OwnerEnrollment
    candidate: Candidate | None
    row: OwnerEnrollmentRow | None
    refusal: AuthError | None

    @property
    def unavailable(self) -> str | None:
        """Why this setting cannot be read now."""
        return self.view.reason or (None if self.view.enrolled else "owner_enrollment_required")

    @property
    def granted(self) -> Local | None:
        if (
            not self.view.enrolled
            or not self.view.qualified
            or self.row is None
            or self.candidate is None
        ):
            return None
        c = self.candidate
        return Local(c.profile, c.generation, c.config_revision, c.remote, str(self.row.revision))

    def authorized(self) -> Local:
        if self.refusal is not None:
            raise self.refusal
        if (local := self.granted) is None:
            raise AuthError("owner_enrollment_required", 409)
        return local


type Found = tuple[Candidate | None, str | None, str | None, AuthError | None]


def _candidate(
    session: Session, target: str, qualified: Collection[OwnerQualification], state: RuntimeState
) -> Found:
    bound = [item for item in bindings(session) if item.target.id == target]
    if len(bound) != 1:
        return _missing(bool(bound))
    return _connected(session, bound[0], qualified, state)


def _missing(ambiguous: bool) -> Found:
    return (
        None,
        None,
        None,
        AuthError("owner_source_ambiguous", 409)
        if ambiguous
        else AuthError("owner_connection_unavailable", 409),
    )


def _remote_target(
    session: Session, node: NodeIdentityRow
) -> tuple[RemoteTarget | None, AuthError | None]:
    """The key that a remote radio must prove, when BunnyUI has exactly one for it."""
    if node.identity_state == "conflicted":
        return None, AuthError("owner_remote_key_conflict", 409)
    if node.protocol == "meshcore":
        if node.native_key is None:
            return None, AuthError("owner_remote_key_unknown", 409)
        # A MeshCore radio is its key. A reply can only come from the one that holds it.
        return RemoteTarget(node.native_key, node.native_key), None
    if node.public_key is None or node.native_id is None:
        return None, AuthError("owner_remote_key_unknown", 409)
    if mqtt_only_nodes(session, (node.id,)):
        return None, AuthError("owner_remote_mqtt", 409)
    return RemoteTarget(f"!{node.native_id:08x}", node.public_key.hex()), None


def _remote(
    session: Session,
    target: str,
    qualified: Collection[OwnerQualification],
    state: RuntimeState,
    chosen: str | None,
) -> Found:
    """Find the one tested connection that can reach a radio of its mesh."""
    node = session.get(NodeIdentityRow, target)
    connections = bindings(session)
    if node is None:
        return _missing(False)
    if any(item.target.id == target for item in connections):
        return None, None, None, AuthError("owner_remote_connected", 409)
    # An approval names one connection, so a second one cannot take its place.
    found = [
        _connected(session, item, qualified, state)
        for item in connections
        if (item.target.network_id, item.target.protocol) == (node.network_id, node.protocol)
        and chosen in (None, item.source.source_id)
    ]
    usable = [item for item in found if item[0] is not None]
    if len(usable) != 1:
        return found[0] if len(found) == 1 else _missing(len(usable) > 1)
    local, source, name, refusal = usable[0]
    assert local is not None
    remote, problem = _remote_target(session, node)
    if remote is None:
        return None, source, name, problem
    return replace(local, remote=remote), source, name, refusal


def _connected(
    session: Session,
    item: Connection,
    qualified: Collection[OwnerQualification],
    state: RuntimeState,
) -> Found:
    source = item.source
    config = session.get(SourceConfigurationRow, source.source_id)
    health = session.get(SourceHealthRow, source.source_id)
    if (
        config is None
        or health is None
        or config.revision != item.config_revision
        or config.generation != item.generation
        or health.generation != item.generation
    ):
        return (
            None,
            source.source_id,
            source.source_name,
            AuthError("owner_connection_unavailable", 409),
        )
    data = health.payload
    local = None
    board, firmware, role = (
        data.get("radio_board"),
        data.get("radio_firmware"),
        data.get("radio_role"),
    )
    if (
        item.target.native_id is not None
        and isinstance(board, (int, str))
        and isinstance(role, (int, str))
        and isinstance(firmware, str)
    ):
        actual = OwnerProfile(
            source.source_id,
            config.network_id,
            item.target.native_id,
            config.settings["transport"],
            config.settings["endpoint"],
            config.settings.get("port", 4403 if config.kind == "direct" else 5000),
            board,
            firmware,
            role,
        )
        if actual.qualification in qualified:
            local = Candidate(actual, config.generation, config.revision)
    refusal = None
    if local is None:
        refusal = AuthError("owner_profile_unqualified", 409)
    elif source.state not in {"connected", "limited"}:
        refusal = AuthError("owner_connection_unavailable", 409)
    elif data.get("probe_active"):
        refusal = AuthError("owner_connection_busy", 409)
    elif state.transmissions_paused:
        refusal = AuthError("transmissions_paused", 409)
    elif state.fixture_mode:
        refusal = AuthError("fixture_source_active", 409)
    return local, source.source_id, source.source_name, refusal


def binding(
    session: Session,
    target: str,
    setting: RadioSetting,
    qualified: Collection[OwnerQualification],
    state: RuntimeState,
) -> Binding:
    if len(target) > 120 or not storable(target):
        raise NodeNotFound
    row = session.get(OwnerEnrollmentRow, (target, setting))
    enrolled = row is not None and row.enabled and row.epoch == state.epoch
    local, source, name, refusal = (
        _remote(session, target, qualified, state, row.source_id if row and enrolled else None)
        if setting == "remote"
        else _candidate(session, target, qualified, state)
    )
    if (
        row is None
        and source is None
        and (refusal is None or refusal.code != "owner_source_ambiguous")
        and session.get(NodeProjection, target) is None
    ):
        raise NodeNotFound
    usable = local is not None
    marker = str(row.revision) if row else None
    # A pending enable addresses the live, verified session. A revoke addresses
    # the grant itself and remains valid if that session has since disappeared.
    candidate = None
    if enrolled and row is not None:
        if local and (row.profile != local.grant or row.source_revision != local.config_revision):
            usable = False
            refusal = AuthError("owner_enrollment_mismatch", 409)
        source, name = row.source_id, row.source_name
    elif local:
        candidate = (local.grant, local.generation, local.config_revision)
    revision = selection_fingerprint([str(state.epoch), target, marker, candidate])
    reason = refusal.code if refusal else None
    return Binding(
        OwnerEnrollment(
            target,
            source,
            name,
            usable,
            enrolled,
            revision,
            reason,
            explain(reason),
            access_note(
                setting, target, local.remote.public_key if local and local.remote else None
            ),
        ),
        local,
        row,
        refusal,
    )
