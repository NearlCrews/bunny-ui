"""Resolve an independent qualification and a saved name-management grant for one target."""

from dataclasses import asdict, dataclass

from bunnyui.domain.auth import AuthError
from bunnyui.domain.observations import NodeNotFound
from bunnyui.domain.owner_management import OwnerEnrollment, OwnerProfile
from bunnyui.domain.pages import selection_fingerprint
from bunnyui.storage.command_tables import OwnerEnrollmentRow
from bunnyui.storage.fleet_evidence import bindings
from bunnyui.storage.models import NodeProjection, RuntimeState
from bunnyui.storage.source_tables import SourceConfigurationRow, SourceHealthRow
from bunnyui.storage.sql_workspace import storable
from bunnyui.storage.virtual_node_tables import VirtualNodeRow
from sqlalchemy import select
from sqlalchemy.orm import Session


@dataclass(frozen=True)
class Candidate:
    profile: OwnerProfile
    generation: int
    config_revision: int

    @property
    def fingerprint(self) -> str:
        return selection_fingerprint(asdict(self.profile))


@dataclass(frozen=True)
class Local(Candidate):
    enrollment_revision: str


@dataclass(frozen=True)
class Binding:
    view: OwnerEnrollment
    candidate: Candidate | None
    row: OwnerEnrollmentRow | None
    refusal: AuthError | None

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
        return Local(c.profile, c.generation, c.config_revision, str(self.row.revision))

    def authorized(self) -> Local:
        if self.refusal is not None:
            raise self.refusal
        if (local := self.granted) is None:
            raise AuthError("owner_enrollment_required", 409)
        return local


def _candidate(
    session: Session, target: str, profiles: tuple[OwnerProfile, ...], state: RuntimeState
) -> tuple[Candidate | None, str | None, str | None, AuthError | None]:
    bound = [item for item in bindings(session) if item.target.id == target]
    if len(bound) != 1:
        return (
            None,
            None,
            None,
            AuthError("owner_source_ambiguous", 409)
            if bound
            else AuthError("owner_connection_unavailable", 409),
        )
    item = bound[0]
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
        config.kind == "direct"
        and item.target.native_id is not None
        and type(board) is int
        and type(role) is int
        and isinstance(firmware, str)
    ):
        actual = OwnerProfile(
            source.source_id,
            config.network_id,
            item.target.native_id,
            config.settings["transport"],
            config.settings["endpoint"],
            config.settings.get("port", 4403),
            board,
            firmware,
            role,
        )
        if actual in profiles:
            local = Candidate(actual, config.generation, config.revision)
    refusal = None
    if local is None:
        refusal = AuthError("owner_profile_unqualified", 409)
    elif source.state not in {"connected", "limited"} or data.get("probe_active"):
        refusal = AuthError("owner_connection_unavailable", 409)
    elif state.transmissions_paused:
        refusal = AuthError("transmissions_paused", 409)
    elif state.fixture_mode:
        refusal = AuthError("fixture_source_active", 409)
    elif (
        config.settings.get("mqtt_command_radio")
        or config.settings.get("mqtt_proxy_enabled")
        or session.scalar(
            select(VirtualNodeRow.id)
            .where(VirtualNodeRow.source_id == config.id, VirtualNodeRow.enabled)
            .limit(1)
        )
        is not None
    ):
        refusal = AuthError("owner_connection_in_use", 409)
    return local, source.source_id, source.source_name, refusal


def binding(
    session: Session, target: str, profiles: tuple[OwnerProfile, ...], state: RuntimeState
) -> Binding:
    if len(target) > 120 or not storable(target):
        raise NodeNotFound
    row = session.get(OwnerEnrollmentRow, target)
    local, source, name, refusal = _candidate(session, target, profiles, state)
    if (
        row is None
        and source is None
        and (refusal is None or refusal.code != "owner_source_ambiguous")
        and session.get(NodeProjection, target) is None
    ):
        raise NodeNotFound
    enrolled = row is not None and row.enabled and row.epoch == state.epoch
    qualified = local is not None
    marker = str(row.revision) if row else None
    # A pending enable addresses the live, verified session. A revoke addresses
    # the grant itself and remains valid if that session has since disappeared.
    candidate = None
    if enrolled and row is not None:
        if local and (
            row.profile != local.fingerprint or row.source_revision != local.config_revision
        ):
            qualified = False
            refusal = AuthError("owner_enrollment_mismatch", 409)
        source, name = row.source_id, row.source_name
    elif local:
        candidate = (local.fingerprint, local.generation, local.config_revision)
    revision = selection_fingerprint([str(state.epoch), target, marker, candidate])
    return Binding(
        OwnerEnrollment(
            target, source, name, qualified, enrolled, revision, refusal.code if refusal else None
        ),
        local,
        row,
        refusal,
    )
