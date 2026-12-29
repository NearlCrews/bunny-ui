"""Authorized changes, checks, and previews of automation rules."""

from dataclasses import replace

from bunnyui.domain.alerts import Alerts, NewAlert, check_new_alert
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.rule_catalog import CATALOG, RuleCatalog
from bunnyui.domain.rule_checks import check_definition
from bunnyui.domain.rule_definition import RuleDefinition, RuleError, required_permissions
from bunnyui.domain.rule_events import Budgets, World
from bunnyui.domain.rule_limits import check_budgets
from bunnyui.domain.rule_planning import estimate_daily
from bunnyui.domain.rule_preview import (
    PreviewSample,
    RulePreview,
    check_samples,
    preview_rule,
)
from bunnyui.domain.rule_views import (
    MAX_RUN_PAGE,
    Attention,
    AutomationSettings,
    RuleCheck,
    RuleDetail,
    RuleOrigin,
    RuleSummary,
    RuleVersion,
    RunFilter,
    RunPage,
    SettingsChange,
    StoredRule,
)
from bunnyui.domain.sources import identifier
from bunnyui.ports.rules import RuleRepository, TextPatterns
from bunnyui.services.auth import actor_id


def _require(principal: Principal, permission: str) -> None:
    if permission not in principal.permissions:
        raise AuthError("permission_denied", 403)


class RuleService:
    """Every method except those for Attention needs `rules:manage`."""

    def __init__(self, repository: RuleRepository, patterns: TextPatterns) -> None:
        self._repository, self._patterns = repository, patterns

    # Reading

    def catalog(self, principal: Principal) -> RuleCatalog:
        _require(principal, "rules:manage")
        channels, radios = self._repository.radio_options()
        return replace(CATALOG, channels=channels, radios=radios)

    def rules(self, principal: Principal) -> tuple[RuleSummary, ...]:
        _require(principal, "rules:manage")
        return self._repository.rules()

    def rule(self, principal: Principal, rule_id: str) -> RuleDetail:
        _require(principal, "rules:manage")
        identifier(rule_id)
        return self._detail(principal, self._repository.rule(rule_id))

    def version(self, principal: Principal, rule_id: str, version: int) -> RuleVersion:
        _require(principal, "rules:manage")
        identifier(rule_id)
        return self._repository.version(rule_id, version)

    def runs(
        self,
        principal: Principal,
        rule_id: str,
        after: str | None,
        limit: int,
        outcome: RunFilter = "all",
    ) -> RunPage:
        _require(principal, "rules:manage")
        identifier(rule_id)
        if not 1 <= limit <= MAX_RUN_PAGE:
            raise RuleError("invalid_page_limit")
        return self._repository.runs(rule_id, after, limit, outcome)

    # Checking

    def _check(
        self, principal: Principal, definition: RuleDefinition, rule_id: str | None = None
    ) -> RuleCheck:
        context = self._repository.context(definition, rule_id, ())
        needed = required_permissions(definition)
        return RuleCheck(
            issues=(*check_definition(definition, self._patterns.problem), *context.issues),
            permissions=tuple(sorted(needed)),
            missing_permissions=tuple(sorted(needed - principal.permissions)),
            estimate=estimate_daily(definition, context.world.budgets, _presets(context.world)),
        )

    def _detail(self, principal: Principal, stored: StoredRule) -> RuleDetail:
        check = self._check(principal, stored.draft, stored.summary.id)
        return RuleDetail(stored.summary, stored.draft, stored.active, check)

    def validate(self, principal: Principal, definition: RuleDefinition) -> RuleCheck:
        _require(principal, "rules:manage")
        return self._check(principal, definition)

    def preview(
        self,
        principal: Principal,
        definition: RuleDefinition,
        samples: tuple[PreviewSample, ...],
        rule_id: str | None = None,
    ) -> RulePreview:
        """Evaluate sample events against the present state, without any side effect."""
        _require(principal, "rules:manage")
        check_samples(samples)
        issues = check_definition(definition, self._patterns.problem)
        if issues:
            raise RuleError(f"rule_not_valid:{issues[0].path}")
        nodes = {item.node_id for item in samples if item.node_id is not None}
        context = self._repository.context(definition, rule_id, nodes)
        return preview_rule(definition, samples, context.world, self._patterns.matches)

    # Changing

    def create(
        self,
        principal: Principal,
        definition: RuleDefinition,
        origin: RuleOrigin,
        request_key: str,
    ) -> RuleDetail:
        _require(principal, "rules:manage")
        stored = self._repository.create(definition, origin, actor_id(principal), request_key)
        return self._detail(principal, stored)

    def save(
        self,
        principal: Principal,
        rule_id: str,
        revision: int,
        definition: RuleDefinition,
        request_key: str,
    ) -> RuleDetail:
        _require(principal, "rules:manage")
        identifier(rule_id)
        stored = self._repository.save(
            rule_id, revision, definition, actor_id(principal), request_key
        )
        return self._detail(principal, stored)

    def delete(self, principal: Principal, rule_id: str, revision: int, request_key: str) -> None:
        _require(principal, "rules:manage")
        identifier(rule_id)
        self._repository.delete(rule_id, revision, actor_id(principal), request_key)

    def enable(
        self, principal: Principal, rule_id: str, revision: int, request_key: str
    ) -> RuleDetail:
        """Check the draft at exactly this revision, and then let storage confirm it."""
        _require(principal, "rules:manage")
        identifier(rule_id)
        stored = self._repository.rule(rule_id)
        # Another revision is a retry of an earlier request, or storage refuses it.
        checked = stored.summary.revision == revision
        if checked:
            check = self._check(principal, stored.draft, rule_id)
            if check.missing_permissions:
                raise AuthError("permission_denied", 403)
            if check.issues:
                raise RuleError(f"rule_not_valid:{check.issues[0].path}", 409)
        stored = self._repository.enable(
            rule_id, revision, actor_id(principal), request_key, checked=checked
        )
        return self._detail(principal, stored)

    def resume(
        self, principal: Principal, rule_id: str, revision: int, request_key: str
    ) -> RuleDetail:
        _require(principal, "rules:manage")
        identifier(rule_id)
        present = self._repository.rule(rule_id)
        checked = present.summary.revision == revision
        needed = required_permissions(present.active) if present.active is not None else set[str]()
        if checked and needed - principal.permissions:
            raise AuthError("permission_denied", 403)
        stored = self._repository.resume(
            rule_id, revision, actor_id(principal), request_key, checked=checked
        )
        return self._detail(principal, stored)

    def pause(
        self, principal: Principal, rule_id: str, revision: int, request_key: str
    ) -> RuleDetail:
        _require(principal, "rules:manage")
        identifier(rule_id)
        stored = self._repository.pause(rule_id, revision, actor_id(principal), request_key)
        return self._detail(principal, stored)

    def disable(
        self, principal: Principal, rule_id: str, revision: int, request_key: str
    ) -> RuleDetail:
        _require(principal, "rules:manage")
        identifier(rule_id)
        stored = self._repository.disable(rule_id, revision, actor_id(principal), request_key)
        return self._detail(principal, stored)

    # Settings and Attention

    def settings(self, principal: Principal) -> AutomationSettings:
        _require(principal, "rules:manage")
        return self._repository.settings()

    def save_settings(
        self, principal: Principal, change: SettingsChange, revision: int, request_key: str
    ) -> AutomationSettings:
        """A larger budget allows more transmissions, so it also needs the radio permission."""
        _require(principal, "rules:manage")
        check_budgets(Budgets(change.source_budget_ms, change.network_budget_ms))
        present = self._repository.settings()
        more = (
            change.source_budget_ms > present.source_budget_ms
            or change.network_budget_ms > present.network_budget_ms
            or (present.automation_paused and not change.automation_paused)
            or change.accept_clock
        )
        checked = present.revision == revision
        if checked and more:
            _require(principal, "radio:command")
        return self._repository.save_settings(
            change, revision, actor_id(principal), request_key, checked=checked
        )

    # Alerts. None of them transmits, so changing them needs no other permission.

    def alerts(self, principal: Principal) -> Alerts:
        _require(principal, "rules:manage")
        return self._repository.alerts()

    def add_alert(self, principal: Principal, alert: NewAlert, request_key: str) -> Alerts:
        _require(principal, "rules:manage")
        check_new_alert(alert)
        return self._repository.add_alert(alert, actor_id(principal), request_key)

    def answer_offer(self, principal: Principal, accept: bool, request_key: str) -> Alerts:
        _require(principal, "rules:manage")
        return self._repository.answer_offer(accept, actor_id(principal), request_key)

    def attention(self, principal: Principal) -> Attention:
        _require(principal, "observe:read")
        return self._repository.attention()

    def acknowledge(self, principal: Principal, notice_id: str, request_key: str) -> Attention:
        _require(principal, "rules:manage")
        identifier(notice_id)
        self._repository.acknowledge(notice_id, actor_id(principal), request_key)
        return self._repository.attention()


def _presets(world: World) -> tuple[str | None, ...]:
    return tuple(source.modem_preset for source in world.sources if source.reason is None)
