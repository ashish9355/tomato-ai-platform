"""Executes a routing plan: try candidates in order with retries, backoff, timeouts and the circuit breaker.

Per candidate model:
  - provider already failed provider-wide in this request (5xx, timeout, connect, chaos) -> skip it
  - chaos header names the provider -> synthetic 503, no network call (does not trip the shared breaker)
  - breaker open -> skip (unless it is the very last option and nothing was tried: one forced attempt)
  - breaker half-open -> this request is a probe: exactly one attempt, no retries
  - 5xx / connect / protocol error -> retry the same model (full-jitter exponential backoff), then move on
  - 429 -> honour Retry-After if <= 2s, otherwise move to the next model immediately; the model is parked for
           Retry-After (default 5s) in this process. 429 never opens the provider's circuit: it is quota, not health.
  - timeout -> move on (never retry a slow model while the user waits)
  - 400-class -> the request is bad; remember the error and try the next model, which may accept it
Streaming fails over transparently until the first content/tool-call chunk has been forwarded. After that the
stream is committed to one provider and a failure is surfaced as an SSE error event.
"""
from __future__ import annotations

import asyncio
import logging
import math
import random
import time
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

from tomato.common.catalog import ModelSpec
from tomato.common.config import get_settings
from tomato.gateway.chaos import Chaos
from tomato.gateway.errors import GatewayError
from tomato.gateway.metrics import PROVIDER_ERRORS, PROVIDER_LATENCY
from tomato.gateway.providers.base import Provider, ProviderError
from tomato.gateway.routing.breaker import CircuitBreaker
from tomato.gateway.routing.latency import LatencyTracker

log = logging.getLogger("tomato.executor")
MAX_COOLDOWN_S = 900.0  # a used-up daily quota of 100 requests frees one every 864 s, and Groq asks us to wait that long

BodyTransform = Callable[[ModelSpec, dict[str, Any]], dict[str, Any]]


@dataclass
class Attempt:
    model: str
    provider: str
    outcome: str  # ok | error | skipped
    ms: float = 0.0
    error: str | None = None
    status: int | None = None
    kind: str | None = None
    probe: bool = False
    retry: int = 0
    client_error: bool = False

    def to_dict(self) -> dict[str, Any]:
        d = {"model": self.model, "provider": self.provider, "outcome": self.outcome, "ms": round(self.ms, 1)}
        for k in ("error", "status", "kind"):
            if getattr(self, k) is not None:
                d[k] = getattr(self, k)
        if self.probe:
            d["probe"] = True
        if self.retry:
            d["retry"] = self.retry
        return d


@dataclass
class ExecContext:
    request_id: str
    chaos: Chaos
    deadline: float
    attempts: list[Attempt] = field(default_factory=list)
    wait_ms: float = 0.0  # time spent waiting on providers, backoff and injected chaos latency
    ttft_wait_ms: float | None = None
    provider_ttft_ms: float | None = None
    served: ModelSpec | None = None
    dead_providers: set[str] = field(default_factory=set)
    first_client_error: ProviderError | None = None
    deadline_hit: bool = False

    @property
    def errors(self) -> list[Attempt]:
        return [a for a in self.attempts if a.outcome == "error"]

    def fallback_used(self, primary: ModelSpec) -> bool:
        return self.served is not None and self.served.id != primary.id


class MidStreamError(Exception):
    def __init__(self, err: ProviderError):
        super().__init__(err.message)
        self.err = err


def _meaningful(chunk: dict[str, Any]) -> bool:
    for ch in chunk.get("choices") or []:
        d = ch.get("delta") or {}
        if d.get("content") or d.get("tool_calls") or d.get("refusal") or ch.get("finish_reason"):
            return True
    return False


class Executor:
    def __init__(self, providers: dict[str, Provider], breaker: CircuitBreaker, latency: LatencyTracker):
        self.providers = providers
        self.breaker = breaker
        self.latency = latency
        self.s = get_settings()
        self._bg: set[asyncio.Task] = set()
        # Per-model rate-limit cooldown (monotonic deadline): a 429 parks that model briefly, other models of the
        # same provider keep serving.
        self.cooldown_until: dict[str, float] = {}

    # ---- background bookkeeping (off the hot path) -------------------------------------------------
    def _spawn(self, coro) -> None:
        t = asyncio.create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    def _record(self, provider: str, ok: bool) -> None:
        self._spawn(self._safe_record(provider, ok))

    async def _safe_record(self, provider: str, ok: bool) -> None:
        try:
            new = await self.breaker.record(provider, ok)
            if new == "open":
                log.warning("circuit OPEN for provider %s", provider)
        except Exception as e:  # pragma: no cover
            log.warning("breaker record failed: %s", e)

    def _on_failure(self, ctx: ExecContext, model: ModelSpec, e: ProviderError, ms: float, probe: bool, retry: int) -> None:
        PROVIDER_ERRORS.labels(model.provider, e.label()).inc()
        ctx.attempts.append(Attempt(model.id, model.provider, "error", ms, e.message[:300], e.status, e.kind, probe,
                                    retry, e.is_client_error))
        if e.is_client_error:
            ctx.first_client_error = ctx.first_client_error or e
            self._record(model.provider, True)  # the provider answered; it is healthy
        elif e.counts_for_breaker or (e.kind == "chaos" and (ctx.chaos.trip_breaker or self.s.chaos_trips_breaker)):
            self._record(model.provider, False)
        if e.kind == "timeout":
            self.latency.observe(model.id, "total", ms)
        if e.status == 429:
            pause = min(max(e.retry_after or self.s.rate_limit_cooldown_s, 0.5), MAX_COOLDOWN_S)
            self.cooldown_until[model.id] = time.monotonic() + pause
        if e.provider_wide:
            ctx.dead_providers.add(model.provider)

    def _on_success(self, ctx: ExecContext, model: ModelSpec, ms: float, probe: bool, retry: int, kind: str = "total") -> None:
        ctx.attempts.append(Attempt(model.id, model.provider, "ok", ms, probe=probe, retry=retry))
        ctx.served = model
        PROVIDER_LATENCY.labels(model.provider, model.id).observe(ms / 1000)
        self.latency.observe(model.id, kind, ms)
        self._record(model.provider, True)

    # ---- gating ----------------------------------------------------------------------------------
    async def _gate(self, ctx: ExecContext, model: ModelSpec, is_last: bool) -> str | None:
        """Returns 'allow' / 'probe', or None to skip this candidate."""
        p = model.provider
        if p not in self.providers:
            ctx.attempts.append(Attempt(model.id, p, "skipped", error="provider_not_configured"))
            return None
        if p in ctx.dead_providers:
            ctx.attempts.append(Attempt(model.id, p, "skipped", error="provider_failed_earlier_in_request"))
            return None
        if p in ctx.chaos.fail_providers:
            e = ProviderError(p, model.id, "chaos", f"chaos: provider '{p}' forced to fail", 503)
            self._on_failure(ctx, model, e, 0.0, False, 0)
            return None
        tried = any(a.outcome != "skipped" for a in ctx.attempts)
        if self.cooldown_until.get(model.id, 0.0) > time.monotonic() and not (is_last and not tried):
            ctx.attempts.append(Attempt(model.id, p, "skipped", error="rate_limited_cooldown"))
            return None
        decision = await self.breaker.acquire(p)
        if decision == "deny":
            if is_last and not tried:
                ctx.attempts.append(Attempt(model.id, p, "skipped", error="circuit_open_forced_attempt"))
                return "allow"
            ctx.attempts.append(Attempt(model.id, p, "skipped", error="circuit_open"))
            return None
        return decision

    def _remaining(self, ctx: ExecContext) -> float:
        return ctx.deadline - time.monotonic()

    async def _backoff(self, ctx: ExecContext, retry: int, e: ProviderError) -> bool:
        """Sleep before retrying the same model. Returns False if we should move on instead."""
        if e.status == 429:
            if e.retry_after is None or e.retry_after > self.s.max_retry_after_s:
                return False
            delay = e.retry_after
        else:
            delay = random.uniform(0, min(self.s.backoff_cap_s, self.s.backoff_base_s * (2 ** retry)))
        if delay >= self._remaining(ctx) - 1.0:
            return False
        t0 = time.perf_counter()
        await asyncio.sleep(delay)
        ctx.wait_ms += (time.perf_counter() - t0) * 1000
        return True

    @staticmethod
    def _should_retry_same(e: ProviderError) -> bool:
        if e.kind in ("timeout", "chaos") or e.is_client_error:
            return False
        return e.retryable

    async def _chaos_latency(self, ctx: ExecContext) -> None:
        if ctx.chaos.latency_ms:
            await asyncio.sleep(ctx.chaos.latency_ms / 1000)
            ctx.wait_ms += ctx.chaos.latency_ms

    # ---- non-streaming -----------------------------------------------------------------------------
    async def run(self, candidates: list[ModelSpec], body: dict[str, Any], ctx: ExecContext,
                  transform: BodyTransform | None = None) -> tuple[dict[str, Any], ModelSpec]:
        await self._chaos_latency(ctx)
        for idx, model in enumerate(candidates):
            gate = await self._gate(ctx, model, idx == len(candidates) - 1)
            if gate is None:
                continue
            probe = gate == "probe"
            provider = self.providers[model.provider]
            req = transform(model, body) if transform else body
            max_retries = 0 if probe else self.s.retries_per_model
            retry = 0
            while True:
                remaining = self._remaining(ctx)
                if remaining <= 0.25:
                    ctx.deadline_hit = True
                    raise self._exhausted(ctx)
                timeout = min(self.s.attempt_timeout_s, remaining)
                t0 = time.perf_counter()
                try:
                    resp = await provider.chat(model, req, timeout)
                except ProviderError as e:
                    ms = (time.perf_counter() - t0) * 1000
                    ctx.wait_ms += ms
                    self._on_failure(ctx, model, e, ms, probe, retry)
                    if retry < max_retries and self._should_retry_same(e) and await self._backoff(ctx, retry, e):
                        retry += 1
                        continue
                    break
                ms = (time.perf_counter() - t0) * 1000
                ctx.wait_ms += ms
                self._on_success(ctx, model, ms, probe, retry)
                return resp, model
        raise self._exhausted(ctx)

    # ---- streaming ---------------------------------------------------------------------------------
    async def stream(self, candidates: list[ModelSpec], body: dict[str, Any], ctx: ExecContext,
                     transform: BodyTransform | None = None) -> AsyncIterator[dict[str, Any]]:
        await self._chaos_latency(ctx)
        for idx, model in enumerate(candidates):
            gate = await self._gate(ctx, model, idx == len(candidates) - 1)
            if gate is None:
                continue
            probe = gate == "probe"
            provider = self.providers[model.provider]
            req = transform(model, body) if transform else body
            max_retries = 0 if probe else self.s.retries_per_model
            retry = 0
            while True:
                remaining = self._remaining(ctx)
                if remaining <= 0.25:
                    ctx.deadline_hit = True
                    raise self._exhausted(ctx)
                ttft_timeout = min(self.s.ttft_timeout_s, remaining)
                t0 = time.perf_counter()
                started = False
                buffered: list[dict[str, Any]] = []
                try:
                    async with aclosing(provider.stream(model, req, ttft_timeout, self.s.attempt_timeout_s)) as agen:
                        async for chunk in agen:
                            if started:
                                yield chunk
                                continue
                            if not _meaningful(chunk):
                                buffered.append(chunk)
                                continue
                            started = True
                            ttft = (time.perf_counter() - t0) * 1000
                            ctx.wait_ms += ttft
                            ctx.ttft_wait_ms = ctx.wait_ms
                            ctx.provider_ttft_ms = ttft
                            ctx.served = model
                            for b in buffered:
                                yield b
                            yield chunk
                except ProviderError as e:
                    ms = (time.perf_counter() - t0) * 1000
                    if started:
                        self._on_failure(ctx, model, e, ms, probe, retry)
                        raise MidStreamError(e) from None
                    ctx.wait_ms += ms
                    self._on_failure(ctx, model, e, ms, probe, retry)
                    if retry < max_retries and self._should_retry_same(e) and await self._backoff(ctx, retry, e):
                        retry += 1
                        continue
                    break
                total = (time.perf_counter() - t0) * 1000
                if not started:  # provider finished without content (e.g. empty answer): still a success
                    ctx.wait_ms += total
                    ctx.ttft_wait_ms = ctx.wait_ms
                    ctx.provider_ttft_ms = total
                    for b in buffered:
                        yield b
                self._on_success(ctx, model, ctx.provider_ttft_ms or total, probe, retry, kind="ttft")
                self.latency.observe(model.id, "total", total)
                return
        raise self._exhausted(ctx)

    # ---- give up -----------------------------------------------------------------------------------
    def _exhausted(self, ctx: ExecContext) -> GatewayError:
        errs = ctx.errors
        attempts = [a.to_dict() for a in ctx.attempts]
        if ctx.deadline_hit:
            return GatewayError(504, f"Request deadline of {self.s.request_deadline_s:.0f}s exceeded before any provider answered.",
                                "server_error", "deadline_exceeded", extra={"attempts": attempts})
        if errs and all(a.client_error for a in errs) and ctx.first_client_error is not None:
            e = ctx.first_client_error
            return GatewayError(e.status or 400, f"Upstream provider rejected the request: {e.message}",
                                "invalid_request_error", "upstream_bad_request", extra={"attempts": attempts})
        if errs and all(a.status == 429 for a in errs):
            first_free = min(self.cooldown_until.get(a.model, 0.0) for a in errs)
            wait = max(1, math.ceil(first_free - time.monotonic()))
            return GatewayError(429, f"All upstream providers are rate limiting this request. Retry after {wait}s.",
                                "rate_limit_error", "upstream_rate_limited", headers={"Retry-After": str(wait)},
                                extra={"attempts": attempts})
        if errs and all(a.kind == "timeout" for a in errs):
            return GatewayError(504, "All upstream providers timed out.", "server_error", "upstream_timeout",
                                extra={"attempts": attempts})
        msg = "All providers failed or are unavailable (circuit open)." if errs or attempts else "No provider available."
        return GatewayError(503, msg, "server_error", "all_providers_failed", headers={"Retry-After": "5"},
                            extra={"attempts": attempts})

    async def close(self) -> None:
        for t in list(self._bg):
            t.cancel()
