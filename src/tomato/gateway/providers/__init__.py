from __future__ import annotations

from tomato.common.catalog import Catalog
from tomato.gateway.providers.base import Provider, ProviderError
from tomato.gateway.providers.mock import MockProvider
from tomato.gateway.providers.openai_compat import OpenAICompatProvider

__all__ = ["Provider", "ProviderError", "build_providers"]


def build_providers(catalog: Catalog) -> dict[str, Provider]:
    out: dict[str, Provider] = {}
    for name, spec in catalog.providers.items():
        if not spec.enabled:
            continue
        if spec.type == "mock":
            out[name] = MockProvider(spec)
        elif spec.type == "openai_compat":
            out[name] = OpenAICompatProvider(spec)
        else:
            raise ValueError(f"unknown provider type {spec.type} for {name}")
    return out
