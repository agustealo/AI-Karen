from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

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
            "Unparseable expression.policies.default_timeout_ms (%s); using %dms",
            type(value).__name__,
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
    configuration_available: bool = True

    @classmethod
    def load_from_config(cls, *, strict: bool = False) -> ExpressionSettings:
        """Normalize one atomically published configuration snapshot.

        Runtime reads must not notify configuration observers, write files or
        reuse a mutable process-wide policy. Strict reads let the Settings API
        report storage/validation failure rather than display invented defaults.
        """
        try:
            from ai_karen_engine.config.config_manager import read_config_snapshot

            expr_cfg = read_config_snapshot().get("expression", {})
            if not isinstance(expr_cfg, dict):
                raise ValueError("invalid_expression_configuration")
            settings = cls()

            def string_list(value: Any) -> list[str]:
                if not isinstance(value, list) or any(
                    not isinstance(item, str) or not item.strip() for item in value
                ):
                    raise ValueError("invalid_expression_engine_list")
                return value

            def flag(config: dict[str, Any], key: str, default: bool) -> bool:
                value = config.get(key, default)
                if type(value) is not bool:
                    raise ValueError("invalid_expression_boolean")
                return value

            configured_active = expr_cfg.get("active_engine", settings.active_engine)
            if not isinstance(configured_active, str) or not configured_active.strip():
                raise ValueError("invalid_expression_active_engine")
            configured_active = configured_active.strip()
            if configured_active == "builtin":
                logger.warning(
                    "Retired expression engine 'builtin' requested; using 'local'."
                )
                configured_active = "local"
            settings.active_engine = configured_active

            configured_fallbacks = string_list(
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
            if not isinstance(persistent_engines, dict):
                raise ValueError("invalid_expression_engines")
            enabled_engines = set(string_list(expr_cfg.get("enabled_engines", [])))

            # An explicit canonical local config wins over the retired alias,
            # independent of JSON member ordering.
            entries = sorted(persistent_engines.items(), key=lambda item: item[0] != "builtin")
            for raw_engine_id, p_cfg in entries:
                if not isinstance(raw_engine_id, str) or not raw_engine_id.strip() or not isinstance(p_cfg, dict):
                    raise ValueError("invalid_expression_engine_configuration")
                metadata = p_cfg.get("metadata", {})
                if not isinstance(metadata, dict):
                    raise ValueError("invalid_expression_engine_metadata")
                engine_id = "local" if raw_engine_id == "builtin" else raw_engine_id
                if raw_engine_id == "builtin":
                    logger.warning(
                        "Retired expression engine config 'builtin' mapped to 'local'."
                    )

                if engine_id not in settings.engines:
                    settings.engines[engine_id] = EngineConfig(
                        enabled=flag(p_cfg, "enabled", True),
                        type="openai_compatible",
                        fallback_eligible=flag(p_cfg, "fallback_eligible", True),
                        metadata=metadata,
                        note=p_cfg.get("note"),
                        base_url=p_cfg.get("base_url"),
                    )
                    continue

                engine_cfg = settings.engines[engine_id]
                engine_cfg.enabled = flag(p_cfg, "enabled", engine_cfg.enabled)
                engine_cfg.type = "openai_compatible"
                engine_cfg.fallback_eligible = flag(
                    p_cfg, "fallback_eligible", engine_cfg.fallback_eligible
                )
                if "metadata" in p_cfg:
                    engine_cfg.metadata = metadata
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
                    elif engine_id not in persistent_engines and not (
                        engine_id == "local" and "builtin" in persistent_engines
                    ):
                        engine_cfg.enabled = False

            if settings.active_engine not in settings.engines and settings.active_engine != "disabled":
                raise ValueError("unknown_expression_active_engine")

            policy_cfg = expr_cfg.get("policies", {})
            if not isinstance(policy_cfg, dict):
                raise ValueError("invalid_expression_policy_configuration")
            settings.policies.allow_third_party_engines = flag(
                policy_cfg, "allow_third_party",
                settings.policies.allow_third_party_engines,
            )
            settings.policies.allow_external_engines = flag(
                policy_cfg, "allow_external",
                settings.policies.allow_external_engines,
            )
            settings.policies.require_admin_for_external = flag(
                policy_cfg, "require_admin_for_external",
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
            logger.warning("expression_configuration_unavailable (%s)", type(exc).__name__)
            # Never revive an enabled engine or previous network authorization
            # from defaults when the installed configuration cannot be read.
            return cls(
                active_engine="disabled",
                engines={},
                engine_fallback_order=[],
                policies=ExpressionPolicyConfig(allow_third_party_engines=False),
                configuration_available=False,
            )


def get_expression_settings() -> ExpressionSettings:
    """Read current installed settings; no process-local authorization cache."""
    return ExpressionSettings.load_from_config()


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
    """Return the validated default execution budget from expression policies.

    A settings object that carries no policy section (a partial or double object
    used by contract tests, or a downgraded configuration) keeps the packaged
    default instead of raising: the budget resolver must never be the thing that
    breaks a decision.
    """
    resolved = settings if settings is not None else get_expression_settings()
    policies = getattr(resolved, "policies", None)
    declared = getattr(policies, "default_timeout_ms", None)
    if declared is None:
        return DEFAULT_EXECUTION_TIMEOUT_MS
    return validate_execution_timeout_ms(declared)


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
    """Return a fresh snapshot through the canonical expression settings reader."""
    return get_expression_settings()
