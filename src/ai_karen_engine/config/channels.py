"""Validated, disabled-by-default settings for the canonical channel host.

Transport installations and secret names are operator-supplied configuration,
not inferred from native provider events, prompt text or plugin input. Channel
activation remains an explicit per-tenant RuntimePolicy decision.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
from dataclasses import dataclass, field
from typing import Mapping
from urllib.parse import urlsplit


_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_SECRET_TYPE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,49}$")
_PUBLIC_HOST = re.compile(r"^(?=.{4,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$")


@dataclass(frozen=True)
class ChannelHostSettings:
    enabled: bool = False
    installations: Mapping[str, frozenset[str]] = field(default_factory=dict)
    personal_pairing_providers: Mapping[str, str] = field(default_factory=dict)
    service_principal_id: str = ""
    max_native_body_bytes: int = 65_536
    http_timeout_seconds: float = 10.0
    telegram_webhook_public_origin: str | None = None
    # Local-first long-polling ingress is a separate operator opt-in; it is
    # never inferred and never enabled as a production default.
    telegram_polling_enabled: bool = False
    telegram_polling_long_poll_seconds: float = 0.0
    # Destructive cleanup requires a separate operator opt-in.
    status_retention_enabled: bool = False
    status_retention_days: int = 90
    status_retention_batch_limit: int = 100

    def validate(self) -> "ChannelHostSettings":
        if not 1 <= self.max_native_body_bytes <= 10_485_760:
            raise ValueError("Channel native request budget must be 1..10485760")
        if not 0.5 <= self.http_timeout_seconds <= 60:
            raise ValueError("Channel network timeout must be 0.5..60 seconds")
        if type(self.telegram_polling_enabled) is not bool:
            raise ValueError("Channel polling enablement must be boolean")
        if (
            type(self.telegram_polling_long_poll_seconds) is not float
            or not 0 <= self.telegram_polling_long_poll_seconds <= 50
            or (
                self.telegram_polling_long_poll_seconds > 0
                and self.telegram_polling_long_poll_seconds + 1.0
                > self.http_timeout_seconds
            )
        ):
            raise ValueError(
                "Telegram long poll must be 0..50 seconds and fit inside the "
                "channel network timeout"
            )
        if not isinstance(self.status_retention_enabled, bool):
            raise ValueError("Channel status retention enablement must be boolean")
        if type(self.status_retention_days) is not int or not 30 <= self.status_retention_days <= 3650:
            raise ValueError("Channel status retention days must be 30..3650")
        if type(self.status_retention_batch_limit) is not int or not 1 <= self.status_retention_batch_limit <= 1000:
            raise ValueError("Channel status retention batch limit must be 1..1000")
        if self.telegram_webhook_public_origin is not None:
            origin = self.telegram_webhook_public_origin
            if not isinstance(origin, str) or len(origin) > 300:
                raise ValueError("Invalid public channel webhook origin")
            try:
                parsed = urlsplit(origin)
                hostname = parsed.hostname
                if (
                    parsed.scheme != "https"
                    or not hostname
                    or _PUBLIC_HOST.fullmatch(hostname) is None
                    or parsed.netloc != hostname
                    or parsed.port is not None
                    or parsed.path not in ("", "/")
                    or parsed.query or parsed.fragment
                    or parsed.username is not None
                    or parsed.password is not None
                    or origin != "https://" + hostname
                    or hostname.lower() != hostname
                    or hostname.endswith(".local")
                ):
                    raise ValueError("Invalid public channel webhook origin")
                try:
                    ipaddress.ip_address(hostname)
                except ValueError:
                    pass
                else:
                    raise ValueError("IP-address webhook origins are not allowed")
            except (ValueError, TypeError, AttributeError):
                raise ValueError("Invalid public channel webhook origin") from None
        if not self.enabled:
            # Never parse or activate configured installations on a disabled host.
            return self
        if (
            not self.installations
            or len(self.installations) > 32
            or not self.service_principal_id.strip()
            or len(self.service_principal_id) > 128
        ):
            raise ValueError("Enabled channel host needs installed transports and audit actor")
        for installation, secrets in self.installations.items():
            if (
                not isinstance(installation, str)
                or _IDENTIFIER.fullmatch(installation) is None
                or not isinstance(secrets, frozenset)
                or not 1 <= len(secrets) <= 8
                or any(
                    not isinstance(kind, str)
                    or _SECRET_TYPE.fullmatch(kind) is None
                    for kind in secrets
                )
            ):
                raise ValueError("Invalid channel installation credential contract")
        for installation, provider in self.personal_pairing_providers.items():
            if (
                installation not in self.installations
                or not isinstance(provider, str)
                or _IDENTIFIER.fullmatch(provider) is None
                or "pairing_webhook_secret" not in self.installations[installation]
            ):
                raise ValueError("Personal pairing requires installed Vault-backed signing secret")
        return self


def _env_boolean(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean")


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate channel installation declaration")
        result[key] = value
    return result


def load_channel_host_settings() -> ChannelHostSettings:
    """Resolve operator config at process startup; invalid opt-in fails closed."""
    enabled = _env_boolean("KAREN_CHANNEL_HOST_ENABLED")
    if not enabled:
        return ChannelHostSettings().validate()
    try:
        raw = json.loads(
            os.getenv("KAREN_CHANNEL_HOST_INSTALLATIONS_JSON", "{}"),
            object_pairs_hook=_unique_json_object,
        )
        if not isinstance(raw, dict):
            raise ValueError("Expected installation-to-secret-type mapping")
        declared: dict[str, frozenset[str]] = {}
        for name, values in raw.items():
            if (
                not isinstance(values, list)
                or len(values) != len(set(values))
            ):
                raise ValueError("Channel secret types must be distinct lists")
            declared[name] = frozenset(values)
        pairings = json.loads(
            os.getenv("KAREN_CHANNEL_PERSONAL_PAIRING_PROVIDERS_JSON", "{}"),
            object_pairs_hook=_unique_json_object,
        )
        if not isinstance(pairings, dict):
            raise ValueError("Personal pairing provider registry must be a mapping")
        timeout = float(os.getenv("KAREN_CHANNEL_HTTP_TIMEOUT_SECONDS", "10"))
        body_budget = int(os.getenv("KAREN_CHANNEL_MAX_BODY_BYTES", "65536"))
        status_retention_enabled = _env_boolean("KAREN_CHANNEL_STATUS_RETENTION_ENABLED")
        status_retention_days = int(os.getenv("KAREN_CHANNEL_STATUS_RETENTION_DAYS", "90"))
        status_retention_limit = int(os.getenv("KAREN_CHANNEL_STATUS_RETENTION_BATCH_LIMIT", "100"))
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid enabled channel host configuration") from exc

    return ChannelHostSettings(
        enabled=True,
        installations=declared,
        personal_pairing_providers=pairings,
        service_principal_id=os.getenv("KAREN_CHANNEL_SERVICE_PRINCIPAL_ID", ""),
        max_native_body_bytes=body_budget,
        http_timeout_seconds=timeout,
        telegram_webhook_public_origin=(
            os.getenv("KAREN_TELEGRAM_WEBHOOK_PUBLIC_ORIGIN") or None
        ),
        telegram_polling_enabled=_env_boolean("KAREN_TELEGRAM_POLLING_ENABLED"),
        telegram_polling_long_poll_seconds=float(
            os.getenv("KAREN_TELEGRAM_POLLING_LONG_POLL_SECONDS", "0")
        ),
        status_retention_enabled=status_retention_enabled,
        status_retention_days=status_retention_days,
        status_retention_batch_limit=status_retention_limit,
    ).validate()


__all__ = ["ChannelHostSettings", "load_channel_host_settings"]
