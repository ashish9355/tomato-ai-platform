"""Model/provider catalog loaded from models.yaml."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import yaml

from tomato.common.config import get_settings

MICRO_PAISE_PER_INR = 100_000_000  # 1 INR = 100 paise = 1e8 micro-paise


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    type: str
    base_url: str = ""
    api_key: str = ""
    enabled: bool = True


@dataclass(frozen=True)
class ModelSpec:
    id: str
    provider: str
    upstream: str
    price_in_inr_per_m: float
    price_out_inr_per_m: float
    quality: float
    ttft_ms_prior: float
    tools: bool = True
    json_schema: bool = False
    context: int = 32768
    last_resort: bool = False
    extra_body: dict[str, Any] = field(default_factory=dict)

    def cost_micro_paise(self, tokens_in: int, tokens_out: int) -> int:
        return int(round(tokens_in * self.price_in_inr_per_m * 100 + tokens_out * self.price_out_inr_per_m * 100))

    def cost_inr(self, tokens_in: int, tokens_out: int) -> float:
        return self.cost_micro_paise(tokens_in, tokens_out) / MICRO_PAISE_PER_INR


def _truthy(v: str | None, default: bool) -> bool:
    if v is None or v == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


class Catalog:
    def __init__(self, data: dict[str, Any]):
        s = get_settings()
        self.usd_inr: float = float(s.usd_inr_override or data.get("usd_inr", 85.0))
        self.providers: dict[str, ProviderSpec] = {}
        for name, p in (data.get("providers") or {}).items():
            base_url = p.get("base_url", "")
            if p.get("base_url_env"):
                env_name = p["base_url_env"]
                base_url = os.environ.get(env_name) or getattr(s, env_name.lower(), "") or base_url
                base_url = base_url.rstrip("/") + p.get("base_url_suffix", "")
            api_key = p.get("api_key", "")
            if p.get("api_key_env"):
                env_name = p["api_key_env"]
                api_key = os.environ.get(env_name) or getattr(s, env_name.lower(), "") or ""
            enabled = True
            if p.get("enabled_env"):
                env_name = p["enabled_env"]
                enabled = _truthy(os.environ.get(env_name), bool(getattr(s, env_name.lower(), False)))
            if p.get("api_key_env") and not api_key:
                enabled = False
            self.providers[name] = ProviderSpec(name=name, type=p["type"], base_url=base_url, api_key=api_key, enabled=enabled)

        self.models: dict[str, ModelSpec] = {}
        self._aliases: dict[str, str] = {}
        for m in data.get("models") or []:
            spec = ModelSpec(
                id=m["id"],
                provider=m["provider"],
                upstream=m["upstream"],
                price_in_inr_per_m=float(m["price_in_usd"]) * self.usd_inr,
                price_out_inr_per_m=float(m["price_out_usd"]) * self.usd_inr,
                quality=float(m.get("quality", 0.5)),
                ttft_ms_prior=float(m.get("ttft_ms_prior", 800)),
                tools=bool(m.get("tools", True)),
                json_schema=bool(m.get("json_schema", False)),
                context=int(m.get("context", 32768)),
                last_resort=bool(m.get("last_resort", False)),
                extra_body=dict(m.get("extra_body") or {}),
            )
            self.models[spec.id] = spec
            self._aliases[spec.id.lower()] = spec.id
            self._aliases.setdefault(spec.upstream.lower(), spec.id)
            for a in m.get("aliases") or []:
                self._aliases[a.lower()] = spec.id

    def provider_enabled(self, name: str) -> bool:
        p = self.providers.get(name)
        return bool(p and p.enabled)

    def enabled_providers(self) -> list[str]:
        return [n for n, p in self.providers.items() if p.enabled]

    def enabled_models(self) -> list[ModelSpec]:
        return [m for m in self.models.values() if self.provider_enabled(m.provider)]

    def resolve(self, name: str | None) -> ModelSpec | None:
        """Return the model for a known name/alias, or None (unknown -> route by policy)."""
        if not name:
            return None
        mid = self._aliases.get(name.strip().lower())
        return self.models.get(mid) if mid else None

    def get(self, model_id: str) -> ModelSpec | None:
        return self.models.get(model_id)


@lru_cache
def get_catalog() -> Catalog:
    with open(get_settings().catalog_path, encoding="utf-8") as f:
        return Catalog(yaml.safe_load(f))
