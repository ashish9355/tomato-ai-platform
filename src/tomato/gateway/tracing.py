"""Async trace pipeline, producer side.

``emit()`` is a non-blocking put into a bounded in-process buffer; a background task drains it in batches with a
pipelined XADD into a Redis Stream (approximate MAXLEN cap). If Redis is slow or down the buffer fills and events
are DROPPED and counted, never awaited: tracing can't add latency to, or fail, a user request.
The trace worker consumes the stream (consumer group, at-least-once) into ClickHouse.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import orjson
from redis.asyncio import Redis

from tomato.common.config import get_settings
from tomato.gateway.metrics import TRACE_DROPPED, TRACE_QUEUE

log = logging.getLogger("tomato.trace")


class TraceEmitter:
    def __init__(self, redis: Redis, stream: str | None = None, maxsize: int | None = None, batch: int = 256):
        s = get_settings()
        self.r = redis
        self.stream = stream or s.trace_stream
        self.maxlen = s.trace_stream_maxlen
        self.q: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(maxsize or s.trace_buffer_max)
        self.batch = batch
        self._task: asyncio.Task | None = None
        self.dropped = 0
        self.sent = 0

    def emit(self, event: dict[str, Any], stream: str | None = None) -> None:
        try:
            self.q.put_nowait((stream or self.stream, event))
        except asyncio.QueueFull:
            self.dropped += 1
            TRACE_DROPPED.inc()

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="trace-flusher")

    async def _run(self) -> None:
        while True:
            first = await self.q.get()
            items = [first]
            while len(items) < self.batch:
                try:
                    items.append(self.q.get_nowait())
                except asyncio.QueueEmpty:
                    break
            TRACE_QUEUE.set(self.q.qsize())
            await self._flush(items)

    async def _flush(self, items: list[tuple[str, dict[str, Any]]]) -> None:
        for attempt in range(3):
            try:
                pipe = self.r.pipeline(transaction=False)
                for stream, ev in items:
                    pipe.xadd(stream, {"d": orjson.dumps(ev, default=str)}, maxlen=self.maxlen, approximate=True)
                await pipe.execute()
                self.sent += len(items)
                return
            except Exception as e:
                log.warning("trace flush failed (attempt %d): %s", attempt + 1, e)
                await asyncio.sleep(0.5 * (attempt + 1))
        self.dropped += len(items)
        TRACE_DROPPED.inc(len(items))

    async def close(self, drain_timeout: float = 3.0) -> None:
        if self._task is None:
            return
        try:
            async with asyncio.timeout(drain_timeout):
                while not self.q.empty():
                    await asyncio.sleep(0.05)
        except TimeoutError:
            pass
        self._task.cancel()

    def stats(self) -> dict[str, int]:
        return {"buffered": self.q.qsize(), "sent": self.sent, "dropped": self.dropped}
