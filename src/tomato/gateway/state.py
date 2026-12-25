"""Process-wide gateway state: wiring of all components plus config invalidation over Redis pub/sub."""
from __future__ import annotations

import asyncio
import inspect
import logging
import time
from contextvars import ContextVar
from typing import Any

import asyncpg
from redis.asyncio import Redis

from tomato.common.catalog import Catalog, ModelSpec, get_catalog
from tomato.common.config import get_settings
from tomato.common.db import create_pool, migrate
from tomato.common.embeddings import Embedder
from tomato.common.redis import INVALIDATE_CHANNEL, create_redis, warm_redis
from tomato.common.teamstore import ensure_platform_team, fetch_routes
from tomato.gateway.auth import KeyAuth
from tomato.gateway.cache import ResponseCache
from tomato.gateway.chaos import parse_chaos
from tomato.gateway.executor import ExecContext, Executor
from tomato.gateway.guardrails.topics import TopicGuard, TopicSpec, classifier_messages, parse_classifier_reply
from tomato.gateway.limits import Limiter
from tomato.gateway.prompts import PromptStore
from tomato.gateway.providers import Provider, build_providers
from tomato.gateway.routing.breaker import CircuitBreaker
from tomato.gateway.routing.latency import LatencyTracker
from tomato.gateway.routing.policy import Router, RouteTable
from tomato.gateway.tracing import TraceEmitter

log = logging.getLogger("tomato.state")

# Provider time spent in auxiliary calls (e.g. the topic classifier) for the current request, so it can be
# excluded from the "gateway overhead" metric.
aux_wait_ms: ContextVar[list[float] | None] = ContextVar("aux_wait_ms", default=None)


class AppState:
    pool: asyncpg.Pool
    redis: Redis
    catalog: Catalog
    providers: dict[str, Provider]
    breaker: CircuitBreaker
    latency: LatencyTracker
    routes: RouteTable
    router: Router
    executor: Executor
    limiter: Limiter
    embedder: Embedder
    cache: ResponseCache
    topics: TopicGuard
    prompts: PromptStore
    tracer: TraceEmitter
    auth: KeyAuth

    def __init__(self) -> None:
        self.s = get_settings()
        self._bg: set[asyncio.Task] = set()
        self._listener: asyncio.Task | None = None
        self.platform_team_id: str | None = None

    def spawn(self, coro: Any) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        return t

    # ---- lifecycle -----------------------------------------------------------------------------
    async def start(self) -> None:
        self.pool = await create_pool(min_size=2, max_size=30)
        await migrate(self.pool)
        self.redis = create_redis()
        await warm_redis(self.redis, self.s.redis_warm_connections)
        self.catalog = get_catalog()
        self.providers = build_providers(self.catalog)
        self.breaker = CircuitBreaker(self.redis, list(self.providers))
        self.latency = LatencyTracker(self.redis, self.catalog)
        self.routes = RouteTable()
        self.routes.load(await fetch_routes(self.pool))
        self.router = Router(self.catalog, self.routes, self.breaker, self.latency)
        self.executor = Executor(self.providers, self.breaker, self.latency)
        self.limiter = Limiter(self.redis, self.pool)
        self.embedder = Embedder()
        await self.embedder.start()
        self.cache = ResponseCache(self.pool, self.redis, self.embedder)
        self.topics = TopicGuard(self.embedder, self._classify_topic)
        self.prompts = PromptStore(self.pool)
        self.tracer = TraceEmitter(self.redis)
        self.auth = KeyAuth(self.pool)
        self.platform_team_id = await ensure_platform_team(self.pool)
        await self.breaker.refresh()
        self.breaker.start()
        self.latency.start()
        self.tracer.start()
        self._listener = asyncio.create_task(self._listen(), name="invalidation-listener")
        log.info("gateway ready: providers=%s models=%d", list(self.providers), len(self.catalog.enabled_models()))

    async def close(self) -> None:
        if self._listener:
            self._listener.cancel()
        await self.tracer.close(drain_timeout=3.0)
        for t in list(self._bg):
            t.cancel()
        await self.breaker.stop()
        await self.latency.stop()
        await self.executor.close()
        for p in self.providers.values():
            closer = getattr(p, "close", None) or getattr(p, "aclose", None)
            if closer:
                res = closer()
                if inspect.isawaitable(res):
                    await res
        await self.embedder.close()
        await self.redis.aclose()
        await self.pool.close()

    # ---- invalidation --------------------------------------------------------------------------
    async def reload(self, what: str) -> None:
        if what in ("routes", "all"):
            self.routes.load(await fetch_routes(self.pool))
        if what in ("keys", "teams", "all"):
            self.auth.invalidate()
        if what in ("prompts", "all"):
            self.prompts.invalidate()
        log.info("config invalidated: %s", what)

    async def _listen(self) -> None:
        while True:
            try:
                ps = self.redis.pubsub()
                await ps.subscribe(INVALIDATE_CHANNEL)
                async for msg in ps.listen():
                    if msg.get("type") == "message":
                        await self.reload(str(msg.get("data") or "all"))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("invalidation listener error, reconnecting: %s", e)
                await asyncio.sleep(2)

    # ---- helpers -------------------------------------------------------------------------------
    def known_providers(self) -> list[str]:
        return [p for p in self.catalog.enabled_providers() if p in self.providers]

    def cheapest_models(self, limit: int = 2) -> list[ModelSpec]:
        ms = [m for m in self.catalog.enabled_models() if m.provider in self.providers and not m.last_resort]
        ms.sort(key=lambda m: m.price_in_inr_per_m + m.price_out_inr_per_m)
        return ms[:limit]

    async def _classify_topic(self, text: str, specs: list[TopicSpec]) -> str | None:
        """Small-LLM second opinion for borderline blocked-topic scores (fails open on any error)."""
        from tomato.gateway.chaos import current_chaos

        cands: list[ModelSpec] = []
        m = self.catalog.resolve(self.s.topic_llm_model)
        if m and m.provider in self.providers and self.catalog.provider_enabled(m.provider):
            cands.append(m)
        cands += [c for c in self.cheapest_models(3) if c.id not in {x.id for x in cands}]
        if not cands:
            return None
        chaos = current_chaos.get() or parse_chaos(None, self.known_providers())
        ctx = ExecContext("topic", chaos, time.monotonic() + self.s.topic_llm_timeout_s)
        body = {"messages": classifier_messages(text, specs), "temperature": 0, "max_tokens": 32}
        try:
            resp, _ = await self.executor.run(cands[:2], body, ctx)
        finally:
            holder = aux_wait_ms.get()
            if holder is not None:
                holder[0] += ctx.wait_ms
        reply = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        return parse_classifier_reply(reply, specs)
