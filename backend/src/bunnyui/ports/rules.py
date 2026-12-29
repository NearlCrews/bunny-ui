"""Persistence and text matching that the rule service needs."""

from collections.abc import Iterable
from typing import Protocol

from bunnyui.domain.alerts import Alerts, NewAlert
from bunnyui.domain.rule_catalog import ChannelOption, RuleRadio
from bunnyui.domain.rule_definition import RuleDefinition
from bunnyui.domain.rule_views import (
    Attention,
    AutomationSettings,
    RuleContext,
    RuleOrigin,
    RuleSummary,
    RuleVersion,
    RunFilter,
    RunPage,
    SettingsChange,
    StoredRule,
)


class TextPatterns(Protocol):
    def problem(self, pattern: str) -> str | None: ...

    def matches(self, pattern: str, text: str) -> bool: ...


class RuleRepository(Protocol):
    """Every change names an actor and a request key, and an exact retry repeats nothing."""

    def rules(self) -> tuple[RuleSummary, ...]: ...

    def radio_options(self) -> tuple[tuple[ChannelOption, ...], tuple[RuleRadio, ...]]: ...

    def rule(self, rule_id: str) -> StoredRule: ...

    def version(self, rule_id: str, version: int) -> RuleVersion: ...

    def runs(
        self, rule_id: str, after: str | None, limit: int, outcome: RunFilter = "all"
    ) -> RunPage: ...

    def context(
        self, definition: RuleDefinition, rule_id: str | None, node_ids: Iterable[str]
    ) -> RuleContext: ...

    def create(
        self, definition: RuleDefinition, origin: RuleOrigin, actor: str, request_key: str
    ) -> StoredRule: ...

    def save(
        self,
        rule_id: str,
        revision: int,
        definition: RuleDefinition,
        actor: str,
        request_key: str,
    ) -> StoredRule: ...

    def delete(self, rule_id: str, revision: int, actor: str, request_key: str) -> None: ...

    def enable(
        self, rule_id: str, revision: int, actor: str, request_key: str, *, checked: bool
    ) -> StoredRule:
        """Run the present draft as a new version.

        `checked` means that the caller approved exactly this revision. Without it, only an
        exact retry succeeds. The same applies to `resume` and `save_settings`.
        """
        ...

    def disable(self, rule_id: str, revision: int, actor: str, request_key: str) -> StoredRule: ...

    def pause(self, rule_id: str, revision: int, actor: str, request_key: str) -> StoredRule: ...

    def resume(
        self, rule_id: str, revision: int, actor: str, request_key: str, *, checked: bool
    ) -> StoredRule: ...

    def settings(self) -> AutomationSettings: ...

    def save_settings(
        self, change: SettingsChange, revision: int, actor: str, request_key: str, *, checked: bool
    ) -> AutomationSettings: ...

    def alerts(self) -> Alerts: ...

    def add_alert(self, alert: NewAlert, actor: str, request_key: str) -> Alerts: ...

    def answer_offer(self, accept: bool, actor: str, request_key: str) -> Alerts: ...

    def attention(self) -> Attention: ...

    def acknowledge(self, notice_id: str, actor: str, request_key: str) -> None: ...
