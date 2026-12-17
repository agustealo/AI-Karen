from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)

MIN_EXECUTION_TIMEOUT_MS = 5000
MAX_EXECUTION_TIMEOUT_MS = 300000
DEFAULT_EXECUTION_TIMEOUT_MS = 120000


def validate_execution_timeout_ms(
    value: Any, *, fallback: int = DEFAULT_EXECUTION_TIMEOUT_MS
) -> int:
    """Validate an execution timeout budget in milliseconds within safe bounds."""
    if isinstance(value, bool):
        logger.warning(
            "Invalid boolean expression.policies.default_timeout_ms; using %dms",
            fallback,
        )
        return fallback
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        logger.warning(
            "Unparseable expression.policies.default_timeout_ms=%r; using %dms",
            value,
            fallback,
        )
        return fallback
    if not MIN_EXECUTION_TIMEOUT_MS <= parsed <= MAX_EXECUTION_TIMEOUT_MS:
        logger.warning(
            "Out-of-bounds expression.policies.default_timeout_ms=%d (allowed %d..%d); using %dms",
            parsed,
            MIN_EXECUTION_TIMEOUT_MS,
            MAX_EXECUTION_TIMEOUT_MS,
            fallback,
        )
        return fallback
    return parsed


@dataclass(slots=True)
class EngineConfig:
    enabled: bool = True
    type: str = "openai_compatible"
    fallback_eligible: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)
    note: str | None = None
    base_url: str | None = None


@dataclass(slots=True)
class ExpressionPolicyConfig:
    allow_third_party_engines: bool = True
    allow_external_engines: bool = False
    require_admin_for_external: bool = True
    default_timeout_ms: int = DEFAULT_EXECUTION_TIMEOUT_MS
    adaptive_timeout_enabled: bool = False
    # Independent owner-execution opt-in; never an infrastructure permission.
    allow_personal_external_engines: bool = False


@dataclass(slots=True)
class ExpressionSettings:
    """Expression routing configuration.

    Chat generation is provider-agnostic. Local OpenAI-compatible endpoints are
    the default execution surface; specialized ML runtimes remain capabilities
    of Core and are not exposed as a parallel chat-provider authority.
    """

    active_engine: str = "local"
    engines: dict[str, EngineConfig] = field(
        default_factory=lambda: {
            "local": EngineConfig(
                enabled=True,
                type="openai_compatible",
                fallback_eligible=True,
            ),
            "cloud": EngineConfig(
                enabled=False,
                type="openai_compatible",
                fallback_eligible=True,
            ),
        }
    )
    policies: ExpressionPolicyConfig = field(default_factory=ExpressionPolicyConfig)
    engine_fallback_order: list[str] = field(default_factory=lambda: ["local", "cloud"])
    local_first_mode: bool = True
    provider_fallback_policy: str = "ordered"
    third_party_endpoint_url: str | None = None
    deployment_profile: str = "desktop_local"

    @classmethod
    def load_from_config(cls, *, strict: bool = False) -> ExpressionSettings:
        """Load expression settings from the canonical global config manager."""
        try:
            from ai_karen_engine.config.config_manager import config_manager

            expr_cfg = config_manager.get_config_value("expression", default={})
            settings = cls()
            if not expr_cfg:
                return settings

            configured_active = str(
                expr_cfg.get("active_engine", settings.active_engine)
            ).strip()
            if configured_active == "builtin":
                logger.warning(
                    "Retired expression engine 'builtin' requested; using 'local'."
                )
                configured_active = "local"
            settings.active_engine = configured_active or "local"

            configured_fallbacks = list(
                expr_cfg.get("fallback_order", settings.engine_fallback_order)
            )
            settings.engine_fallback_order = [
                "local" if engine_id == "builtin" else engine_id
                for engine_id in configured_fallbacks
                if engine_id != "disabled"
            ]
            # Explicitly clearing fallback is a real preference. Do not
            # restore default candidates after the user removes every step.
            settings.engine_fallback_order = list(
                dict.fromkeys(settings.engine_fallback_order)
            )

            settings.local_first_mode = expr_cfg.get(
                "local_first_mode", settings.local_first_mode
            )
            settings.deployment_profile = expr_cfg.get(
                "deployment_profile", settings.deployment_profile
            )

            persistent_engines = expr_cfg.get("engines", {})
            enabled_engines = set(expr_cfg.get("enabled_engines", []))

            for raw_engine_id, p_cfg in persistent_engines.items():
                engine_id = "local" if raw_engine_id == "builtin" else raw_engine_id
                if raw_engine_id == "builtin":
                    logger.warning(
                        "Retired expression engine config 'builtin' mapped to 'local'."
                    )

                if engine_id not in settings.engines:
                    settings.engines[engine_id] = EngineConfig(
                        enabled=p_cfg.get("enabled", True),
                        type="openai_compatible",
                        fallback_eligible=p_cfg.get("fallback_eligible", True),
                        metadata=p_cfg.get("metadata", {}),
                        note=p_cfg.get("note"),
                        base_url=p_cfg.get("base_url"),
                    )
                    continue

                engine_cfg = settings.engines[engine_id]
                engine_cfg.enabled = p_cfg.get("enabled", engine_cfg.enabled)
                engine_cfg.type = "openai_compatible"
                engine_cfg.fallback_eligible = p_cfg.get(
                    "fallback_eligible", engine_cfg.fallback_eligible
                )
                engine_cfg.metadata = p_cfg.get("metadata") or engine_cfg.metadata
                engine_cfg.note = p_cfg.get("note", engine_cfg.note)
                engine_cfg.base_url = p_cfg.get("base_url", engine_cfg.base_url)

            if "enabled_engines" in expr_cfg:
                normalized_enabled = {
                    "local" if engine_id == "builtin" else engine_id
                    for engine_id in enabled_engines
                }
                for engine_id, engine_cfg in settings.engines.items():
                    if engine_id in normalized_enabled:
                        engine_cfg.enabled = True
                    elif engine_id not in persistent_engines:
                        engine_cfg.enabled = False

            if settings.active_engine not in settings.engines:
                logger.warning(
                    "Unknown active expression engine '%s'; using 'local'.",
                    settings.active_engine,
                )
                settings.active_engine = "local"

            policy_cfg = expr_cfg.get("policies", {})
            settings.policies.allow_third_party_engines = policy_cfg.get(
                "allow_third_party",
                settings.policies.allow_third_party_engines,
            )
            settings.policies.allow_external_engines = policy_cfg.get(
                "allow_external",
                settings.policies.allow_external_engines,
            )
            settings.policies.require_admin_for_external = policy_cfg.get(
                "require_admin_for_external",
                settings.policies.require_admin_for_external,
            )
            settings.policies.allow_personal_external_engines = (
                policy_cfg.get("allow_personal_external", False) is True
            )
            settings.policies.adaptive_timeout_enabled = (
                policy_cfg.get("adaptive_timeout_enabled", False) is True
            )
            settings.policies.default_timeout_ms = validate_execution_timeout_ms(
                policy_cfg.get(
                    "default_timeout_ms",
                    settings.policies.default_timeout_ms,
                ),
                fallback=settings.policies.default_timeout_ms,
            )
            return settings
        except Exception as exc:
            if strict:
                raise
            logger.warning("Failed to load expression settings; using safe defaults (%s)", type(exc).__name__)
            return cls()


_expression_settings_instance: Optional[ExpressionSettings] = None


def get_expression_settings() -> ExpressionSettings:
    """Get the global expression settings instance."""
    global _expression_settings_instance
    if _expression_settings_instance is None:
        _expression_settings_instance = ExpressionSettings.load_from_config()
    return _expression_settings_instance


def personal_model_external_policy_allowed(policies: object) -> bool:
    """Local qualification only: separate owner use from shared administration.

    The existing installation-wide network restriction remains the master
    switch. A personal opt-in never authorizes a shared credential or a
    production deployment, and malformed configuration cannot enable it.
    """
    from ai_karen_engine.config.runtime import (
        Environment, get_runtime_settings, local_only_mode_enabled,
        production_environment_declared,
    )

    return (
        getattr(policies, "allow_external_engines", None) is True
        and getattr(policies, "allow_personal_external_engines", None) is True
        and not local_only_mode_enabled()
        and not production_environment_declared()
        and get_runtime_settings().environment in {Environment.LOCAL, Environment.DEVELOPMENT}
        and get_runtime_settings().deployment_mode in {"local", "development"}
    )


def resolve_default_execution_budget_ms(
    settings: ExpressionSettings | None = None,
) -> int:
    """Return the validated default execution budget from expression policies."""
    resolved = settings if settings is not None else get_expression_settings()
    return validate_execution_timeout_ms(resolved.policies.default_timeout_ms)


def resolve_effective_execution_budget_ms(
    requested: Any,
    *,
    default_ms: int | None = None,
) -> int:
    """Validate an explicit execution budget override and enforce the authorized ceiling.

    Explicit ``0`` is preserved for fail-closed zero-budget gating. Positive
    overrides are bounded to ``<= MAX_EXECUTION_TIMEOUT_MS``. Missing, boolean,
    negative, or unparseable values fall back to the validated policy default.
    """
    fallback = (
        validate_execution_timeout_ms(default_ms)
        if default_ms is not None
        else resolve_default_execution_budget_ms()
    )
    if requested is None:
        return fallback
    if isinstance(requested, bool):
        logger.warning(
            "Invalid boolean time_budget_ms override; using %dms",
            fallback,
        )
        return fallback
    try:
        parsed = int(requested)
    except (TypeError, ValueError):
        logger.warning(
            "Unparseable time_budget_ms override=%r; using %dms",
            requested,
            fallback,
        )
        return fallback
    if parsed == 0:
        return 0
    if parsed < 0:
        logger.warning(
            "Negative time_budget_ms override=%d rejected; using %dms",
            parsed,
            fallback,
        )
        return fallback
    if parsed > MAX_EXECUTION_TIMEOUT_MS:
        logger.warning(
            "time_budget_ms override=%d exceeds authorized ceiling %d; clamping",
            parsed,
            MAX_EXECUTION_TIMEOUT_MS,
        )
        return MAX_EXECUTION_TIMEOUT_MS
    return parsed


def reload_expression_settings() -> ExpressionSettings:
    """Reload expression settings from config."""
    global _expression_settings_instance
    _expression_settings_instance = ExpressionSettings.load_from_config()
    return _expression_settings_instance
