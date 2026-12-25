"""EWMA latency per model (TTFT for streams, total latency otherwise), shared across replicas via Redis."""
from __future__ import annotations

import asyncio
import logging

from redis.asyncio import Redis

from tomato.common.catalog import Catalog

log = logging.getLogger("tomato.latency")
KEY = "tomato:latency"


class LatencyTracker:
    def __init__(self, redis: Redis | None, catalog: Catalog, alpha: float = 0.2):
        self.r = redis
        self.alpha = alpha
        self.values: dict[str, float] = {}
        self.samples: dict[str, int] = {}
        for m in catalog.models.values():
            self.values[f"{m.id}|ttft"] = m.ttft_ms_prior
            self.values[f"{m.id}|total"] = m.ttft_ms_prior * 3
        self._dirty: set[str] = set()
        self._task: asyncio.Task | None = None

    def get(self, model_id: str, stream: bool) -> float:
        return self.values.get(f"{model_id}|{'ttft' if stream else 'total'}", 5000.0)

    def observe(self, model_id: str, kind: str, ms: float) -> None:
        k = f"{model_id}|{kind}"
        prev = self.values.get(k)
        n = self.samples.get(k, 0)
        # Faster convergence for the first few samples, then a regular EWMA.
        a = max(self.alpha, 1.0 / (n + 2))
        self.values[k] = ms if prev is None else (1 - a) * prev + a * ms
        self.samples[k] = n + 1
        self._dirty.add(k)

    async def sync(self) -> None:
        if self.r is None:
            return
        dirty, self._dirty = self._dirty, set()
        if dirty:
            await self.r.hset(KEY, mapping={k: round(self.values[k], 2) for k in dirty})
        remote = await self.r.hgetall(KEY)
        for k, v in remote.items():
            if k in dirty:
                continue
            try:
                rv = float(v)
            except ValueError:
                continue
            lv = self.values.get(k)
            self.values[k] = rv if lv is None else 0.5 * lv + 0.5 * rv

    async def run(self, interval: float = 5.0) -> None:
        while True:
            try:
                await self.sync()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # pragma: no cover
                log.debug("latency sync failed: %s", e)
            await asyncio.sleep(interval)

    def start(self) -> None:
        self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    def snapshot(self) -> dict[str, float]:
        return {k: round(v, 1) for k, v in sorted(self.values.items())}
