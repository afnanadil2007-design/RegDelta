"""Fixed hosted adapters and their local Free-plan limits."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import SecretStr

from app.ai.provider_secrets import checked_config_path, config_path, read_credentials, valid_key
from app.core.config import Settings

Classification = Literal["synthetic", "public", "private", "unknown"]


class HostedProvider(StrEnum):
    GROQ = "groq"
    CLOUDFLARE = "cloudflare"


@dataclass(frozen=True)
class ModelCapabilities:
    model: str
    strict_schema: bool
    token_cap_field: Literal["max_completion_tokens", "max_tokens"]
    max_rpm: int
    max_tpm: int
    max_daily_neurons: int | None = None


# Conservative local limits. The provider's account limits and billing plan still apply.
CAPABILITIES = {
    HostedProvider.GROQ: ModelCapabilities(
        "openai/gpt-oss-120b", True, "max_completion_tokens", 4, 7500
    ),
    HostedProvider.CLOUDFLARE: ModelCapabilities(
        "@cf/openai/gpt-oss-120b", False, "max_tokens", 4, 7500, 8_000
    ),
}


@dataclass(frozen=True)
class ProviderConfig:
    provider: HostedProvider
    capabilities: ModelCapabilities
    key: SecretStr
    account: str

    @property
    def endpoint(self) -> str:
        if self.provider == HostedProvider.GROQ:
            return "https://api.groq.com/openai/v1/chat/completions"
        return (
            f"https://api.cloudflare.com/client/v4/accounts/{self.account}/ai/v1/chat/completions"
        )

    @property
    def account_key(self) -> str:
        return opaque(f"regdelta:{self.provider}:{self.account}")

    @property
    def revision(self) -> str:
        # Credential changes invalidate unsettled requests. They never reset accounting.
        return opaque(f"{self.account_key}:{self.key.get_secret_value()}")


def opaque(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def provider_profiles(
    settings: Settings, scope: str, classifications: frozenset[Classification]
) -> tuple[list[ProviderConfig], list[dict[str, object]]]:
    """Read private credentials without making an inference request."""
    file_reason = "credential_missing"
    try:
        stored = read_credentials(
            checked_config_path(settings.rd_hosted_config)
            if settings.rd_hosted_config
            else config_path()
        )
    except FileNotFoundError:
        stored = {}
    except (OSError, ValueError):
        stored = {}
        file_reason = "credential_file_invalid"
    configs: list[ProviderConfig] = []
    statuses: list[dict[str, object]] = []
    for provider, capabilities in CAPABILITIES.items():
        entry = stored.get(provider, {})
        if provider == HostedProvider.GROQ:
            override = settings.rd_hosted_groq_key
            account = "local"
        else:
            override = settings.rd_hosted_cloudflare_token
            account = entry.get("account", "")
            if override and override.get_secret_value():
                account = settings.rd_hosted_cloudflare_account or ""
        key = (override.get_secret_value() if override else "") or entry.get("key", "")
        reason: str | None = file_reason
        if scope != settings.postgres_db or classifications - {"synthetic", "public"}:
            reason = "scope_not_authorized"
        elif key:
            if not valid_key(key) or (
                provider == HostedProvider.CLOUDFLARE and not re.fullmatch(r"[0-9a-f]{32}", account)
            ):
                reason = "credential_invalid"
            else:
                configs.append(ProviderConfig(provider, capabilities, SecretStr(key), account))
                reason = None
        statuses.append(
            {
                "provider": provider.value,
                "model": capabilities.model,
                "status": "configured" if not reason else "blocked",
                "reason": reason,
            }
        )
    return configs, statuses
