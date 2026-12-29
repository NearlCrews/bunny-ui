"""An administrator's choice of the model, the budgets, and the sealed key of the provider."""

from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.analysis_runs import (
    MODELS,
    Budgets,
    ProviderSettings,
    provider_key,
)
from bunnyui.domain.auth import Principal, require_permissions
from bunnyui.domain.command_routing import require_range
from bunnyui.domain.secrets import SecretBinding
from bunnyui.ports.analysis import AnalysisRepository, Standing
from bunnyui.ports.secrets import SecretFingerprinter, SecretSealer
from bunnyui.services.auth import actor_id

PROVIDER_KEY_BINDING = SecretBinding("api_access_token", "integration", "openrouter")


class AnalysisSettingsService:
    def __init__(
        self,
        repository: AnalysisRepository,
        sealer: SecretSealer | None = None,
        fingerprinter: SecretFingerprinter | None = None,
    ) -> None:
        self._repository, self._sealer = repository, sealer
        self._fingerprinter = fingerprinter

    def standing(self, principal: Principal) -> Standing:
        require_permissions(principal, "admin")
        return self._repository.standing()

    def save(
        self,
        principal: Principal,
        revision: int,
        enabled: bool,
        model: str,
        budgets: Budgets,
        request_key: str,
    ) -> ProviderSettings:
        require_permissions(principal, "admin")
        self._revision(revision)
        if model not in MODELS:
            raise AnalysisError("unknown_model")
        return self._repository.save_settings(
            revision, enabled, model, budgets, actor_id(principal), request_key
        )

    def store_key(
        self, principal: Principal, value: str, revision: int, request_key: str
    ) -> ProviderSettings:
        require_permissions(principal, "admin")
        self._revision(revision)
        raw = provider_key(value).encode("ascii")
        if self._sealer is None or self._fingerprinter is None:
            raise AnalysisError("secret_storage_unavailable", 503)
        return self._repository.store_key(
            self._sealer.seal(raw, PROVIDER_KEY_BINDING),
            self._fingerprinter.fingerprint(raw, PROVIDER_KEY_BINDING),
            revision,
            actor_id(principal),
            request_key,
        )

    def delete_key(self, principal: Principal, revision: int, request_key: str) -> ProviderSettings:
        require_permissions(principal, "admin")
        self._revision(revision)
        return self._repository.store_key(
            None, "deleted", revision, actor_id(principal), request_key
        )

    @staticmethod
    def _revision(value: int) -> None:
        require_range(value, 0, 2**31 - 1, "invalid_revision")
