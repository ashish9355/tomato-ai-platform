"""Chaos header: ``X-Tomato-Chaos: fail-provider=groq[,gemini]; corrupt-output; latency-ms=200``.

Applies to the single request only. Failing providers behave as if they returned HTTP 503, so the request
exercises the normal fallback path. By default chaos failures do not feed the shared circuit breaker
(otherwise one test request could take a provider out for every team); ``trip-breaker`` opts in.
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass
class Chaos:
    fail_providers: set[str] = field(default_factory=set)
    corrupt_output: bool = False
    latency_ms: int = 0
    trip_breaker: bool = False

    @property
    def active(self) -> bool:
        return bool(self.fail_providers or self.corrupt_output or self.latency_ms)


# Lets helpers deep in the pipeline (e.g. the topic classifier) honour the current request's chaos header.
current_chaos: ContextVar[Chaos | None] = ContextVar("current_chaos", default=None)


def parse_chaos(header: str | None, known_providers: list[str] | None = None) -> Chaos:
    c = Chaos()
    if not header:
        return c
    for part in header.replace("&", ";").split(";"):
        part = part.strip()
        if not part:
            continue
        key, _, val = part.partition("=")
        key = key.strip().lower()
        val = val.strip()
        if key in ("fail-provider", "fail_provider", "fail-providers"):
            for name in val.split(","):
                name = name.strip().lower()
                if name in ("all", "*") and known_providers:
                    c.fail_providers.update(known_providers)
                elif name:
                    c.fail_providers.add(name)
        elif key in ("corrupt-output", "corrupt-json"):
            c.corrupt_output = val.lower() not in ("0", "false", "no")
        elif key == "latency-ms":
            try:
                c.latency_ms = max(0, min(int(val), 30_000))
            except ValueError:
                pass
        elif key == "trip-breaker":
            c.trip_breaker = val.lower() not in ("0", "false", "no")
    return c
