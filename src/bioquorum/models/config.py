"""Provider and role configuration (ARCHITECTURE.md §6.1, ADR-004, ADR-013).

Read from ``~/.bioquorum/config.toml`` merged with the project's ``bioquorum.toml``::

    [providers.openai]                      # kind defaults to the provider name if known
    api = "responses"                       # newer OpenAI models need it for tools
    [providers.deepseek]
    [providers.lab]
    kind = "openai-compatible"
    base_url = "http://localhost:8000/v1"   # localhost => allowed for every classification
    family = "qwen"

    [roles]
    worker = "openai:gpt-6.1-sol"
    reviewer = "deepseek:deepseek-v4-pro"   # or "auto": best review_score (ADR-013)

    [models."deepseek:deepseek-v4-pro"]
    review_score = 94.4                     # from docs/research/reviewer-experiment.md

Secrets: ``api_key = "env:NAME"`` (default ``<KIND>_API_KEY``). The value is resolved only
when the client is built and is registered for redaction; it never enters events.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from ipaddress import ip_address
from math import isfinite
from typing import Any

import httpx2

from bioquorum.core.enums import Classification, ModelRole

# kind -> (default base_url, default family, default api)
KNOWN_KINDS: dict[str, tuple[str | None, str, str]] = {
    "chatgpt": (None, "openai-chatgpt", "responses"),
    "openai": (None, "openai", "responses"),
    "deepseek": ("https://api.deepseek.com", "deepseek", "chat"),
    "qwen": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen", "chat"),
    "openrouter": ("https://openrouter.ai/api/v1", "openrouter", "chat"),
    "ollama": ("http://localhost:11434/v1", "ollama", "chat"),
    "openai-compatible": (None, "", "chat"),
}
OPENAI_BASE_URL = "https://api.openai.com/v1"
REMOTE_DEFAULT = (Classification.PUBLIC, Classification.INTERNAL)


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    kind: str
    base_url: str | None
    family: str
    api: str  # "chat" | "responses"
    api_key: str  # reference, e.g. "env:DEEPSEEK_API_KEY"; never the value itself
    allowed_classifications: tuple[Classification, ...]

    _default_url: str = field(default=OPENAI_BASE_URL, repr=False)

    @property
    def inference_url(self) -> str:
        """Resolve the configured or frozen environment default used by the SDK."""
        return self.base_url if self.base_url is not None else self._default_url

    @property
    def endpoint_host(self) -> str:
        """Canonical inference destination, excluding ports, paths and credentials."""
        try:
            url = httpx2.URL(self.inference_url)
        except (ValueError, httpx2.InvalidURL):
            raise ConfigError("Invalid model endpoint URL") from None
        if url.scheme not in ("http", "https") or not url.raw_host or url.userinfo:
            raise ConfigError("Use an HTTP(S) model endpoint without embedded credentials")
        return url.raw_host.decode("ascii").lower()

    @property
    def is_local(self) -> bool:
        host = self.endpoint_host
        if host == "localhost":
            return True
        try:
            return ip_address(host).is_loopback
        except ValueError:
            return False

    def requires_disclosure(self, classification: Classification) -> bool:
        return classification not in REMOTE_DEFAULT and not self.is_local

    @classmethod
    def from_dict(cls, name: str, data: dict[str, Any]) -> ProviderConfig:
        kind = data.get("kind", data.get("type", name))
        if kind not in KNOWN_KINDS:
            raise ConfigError(
                f"provider '{name}': unknown kind '{kind}' ({', '.join(KNOWN_KINDS)})"
            )
        default_url, default_family, default_api = KNOWN_KINDS[kind]
        base_url = data.get("base_url", default_url)
        if kind == "chatgpt" and (
            base_url is not None
            or data.get("api_key", "none") != "none"
            or data.get("api", "responses") != "responses"
        ):
            raise ConfigError("ChatGPT plan usage requires the official OAuth Responses provider")
        if kind == "openai-compatible" and not base_url:
            raise ConfigError(f"provider '{name}': openai-compatible needs base_url")
        family = data.get("family") or default_family or name
        key_default = (
            "none"
            if kind in ("ollama", "chatgpt")
            else f"env:{kind.upper().replace('-', '_')}_API_KEY"
        )
        api_key = data.get("api_key", key_default)
        if api_key not in ("none",) and not str(api_key).startswith(("env:", "keyring:")):
            raise ConfigError(
                f"provider '{name}': api_key must be a reference like env:NAME, not a literal key"
            )
        sdk_default = (
            os.environ.get("OPENAI_BASE_URL") or OPENAI_BASE_URL
            if kind == "openai"
            else OPENAI_BASE_URL
        )
        probe = cls(
            name, kind, base_url, family, data.get("api", default_api), api_key, (), sdk_default
        )
        allowed = data.get("allowed_classifications")
        classes = (
            tuple(Classification(c) for c in allowed)
            if allowed is not None
            else (tuple(Classification) if probe.is_local else REMOTE_DEFAULT)
        )
        return replace(probe, allowed_classifications=classes)


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model: str

    @classmethod
    def parse(cls, text: str) -> ModelSpec:
        provider, sep, model = text.partition(":")
        if not sep or not provider or not model:
            raise ConfigError(f"model spec must look like provider:model, got {text!r}")
        return cls(provider, model)

    def __str__(self) -> str:
        return f"{self.provider}:{self.model}"


@dataclass
class ModelsConfig:
    providers: dict[str, ProviderConfig] = field(default_factory=dict)
    roles: dict[ModelRole, list[ModelSpec]] = field(default_factory=dict)
    """Each role maps to a fallback chain, first entry preferred."""
    declared_models: tuple[str, ...] = ()
    context_windows: dict[str, int] = field(default_factory=dict)
    review_scores: dict[str, float] = field(default_factory=dict)
    prefer_different_family: bool = False
    reviewer_auto: bool = False
    prices: dict[str, tuple[float, float]] = field(default_factory=dict)
    vision_models: frozenset[str] = field(default_factory=frozenset)
    reasoning_overrides: dict[str, bool] = field(default_factory=dict)
    """``[models."spec"] reasoning = true|false`` (ADR-051)."""

    def supports_reasoning_effort(self, spec: str) -> bool:
        """Whether a researcher-chosen reasoning effort is sent to this model (ADR-051).

        OpenAI's Responses models and the ChatGPT plan accept one by default; any other
        provider must be declared with ``reasoning = true``.
        """
        if spec in self.reasoning_overrides:
            return self.reasoning_overrides[spec]
        try:
            provider = self.providers.get(ModelSpec.parse(spec).provider)
        except ConfigError:
            return False
        return provider is not None and provider.kind in ("openai", "chatgpt")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ModelsConfig:
        providers = {
            name: ProviderConfig.from_dict(name, p) for name, p in data.get("providers", {}).items()
        }
        roles: dict[ModelRole, list[ModelSpec]] = {}
        reviewer_auto = False
        for role_name, value in data.get("roles", {}).items():
            if role_name == "prefer_different_family":
                continue
            role = ModelRole(role_name)
            if role is ModelRole.REVIEWER and value == "auto":
                reviewer_auto = True
                continue
            chain = [value] if isinstance(value, str) else list(value)
            roles[role] = [ModelSpec.parse(v) for v in chain]
        for chain in roles.values():
            for spec in chain:
                if spec.provider not in providers:
                    raise ConfigError(f"{spec}: provider '{spec.provider}' is not configured")
        scores = {
            k: float(v["review_score"])
            for k, v in data.get("models", {}).items()
            if isinstance(v, dict) and "review_score" in v
        }
        prices: dict[str, tuple[float, float]] = {}
        vision_models: set[str] = set()
        windows: dict[str, int] = {}
        reasoning: dict[str, bool] = {}
        for spec, values in data.get("models", {}).items():
            if not isinstance(values, dict):
                continue
            if "reasoning" in values:
                if type(values["reasoning"]) is not bool:
                    raise ConfigError(f"{spec}: reasoning must be true or false")
                reasoning[spec] = values["reasoning"]
            if "context_window" in values:
                window = values["context_window"]
                if type(window) is not int or window <= 0:
                    raise ConfigError(f"{spec}: context_window must be a positive integer")
                windows[spec] = window
            vision = values.get("vision", False)
            if type(vision) is not bool:
                raise ConfigError(f"{spec}: vision must be true or false")
            if vision:
                vision_models.add(spec)
            names = ("input_usd_per_million", "output_usd_per_million")
            if not any(name in values for name in names):
                continue
            rates: list[float] = []
            for name in names:
                price: object = values.get(name)
                if (
                    isinstance(price, bool)
                    or not isinstance(price, int | float)
                    or not isfinite(price)
                    or price < 0
                ):
                    raise ConfigError(f"{spec}: configure both nonnegative model prices")
                rates.append(float(price))
            prices[spec] = (rates[0], rates[1])
        return cls(
            providers=providers,
            roles=roles,
            context_windows=windows,
            declared_models=tuple(data.get("models", {})),
            review_scores=scores,
            prefer_different_family=bool(
                data.get("roles", {}).get("prefer_different_family", False)
            ),
            reviewer_auto=reviewer_auto,
            prices=prices,
            vision_models=frozenset(vision_models),
            reasoning_overrides=reasoning,
        )
