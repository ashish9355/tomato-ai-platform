from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any

from tomato.common.catalog import ModelSpec


class ProviderError(Exception):
    """A failed provider attempt. ``kind`` is one of http, timeout, connect, protocol, chaos."""

    def __init__(self, provider: str, model: str, kind: str, message: str, status: int | None = None,
                 retry_after: float | None = None):
        super().__init__(message)
        self.provider = provider
        self.model = model
        self.kind = kind
        self.message = message
        self.status = status
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        if self.kind in ("timeout", "connect", "protocol", "chaos"):
            return True
        return self.status is not None and (self.status in (408, 409, 425, 429) or self.status >= 500)

    @property
    def is_client_error(self) -> bool:
        """The request itself is invalid (bad schema, unknown param); other providers will likely reject it too."""
        return self.kind == "http" and self.status in (400, 404, 413, 422)

    @property
    def counts_for_breaker(self) -> bool:
        """429 is a quota signal for one model, not provider ill-health: it must not open the provider circuit."""
        if self.kind == "chaos" or self.status == 429:
            return False
        return not self.is_client_error

    @property
    def provider_wide(self) -> bool:
        """Failures that likely affect every model of the provider (outage, network, auth) vs a single model (429)."""
        if self.kind in ("timeout", "connect", "chaos"):
            return True
        return self.status is not None and (self.status >= 500 or self.status in (401, 403))

    def label(self) -> str:
        return f"{self.kind}:{self.status}" if self.status else self.kind

    def to_dict(self) -> dict[str, Any]:
        return {"provider": self.provider, "model": self.model, "kind": self.kind, "status": self.status,
                "message": self.message[:300]}


class Provider(ABC):
    name: str
    type: str

    @abstractmethod
    async def chat(self, model: ModelSpec, body: dict[str, Any], timeout: float) -> dict[str, Any]: ...

    @abstractmethod
    def stream(self, model: ModelSpec, body: dict[str, Any], ttft_timeout: float, idle_timeout: float) -> AsyncIterator[dict[str, Any]]: ...

    async def close(self) -> None:  # pragma: no cover
        return None
