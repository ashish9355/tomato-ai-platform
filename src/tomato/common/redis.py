from __future__ import annotations

import asyncio

import redis.asyncio as aioredis

from tomato.common.config import get_settings

INVALIDATE_CHANNEL = "tomato:invalidate"


def create_redis(max_connections: int = 128) -> aioredis.Redis:
    """Bounded, blocking pool: under bursts requests wait briefly for a pooled connection instead of opening new
    TCP connections (new connects are where latency spikes come from: SYN backlog drops cost a 1s retransmit)."""
    pool = aioredis.BlockingConnectionPool.from_url(
        get_settings().redis_url,
        decode_responses=True,
        max_connections=max_connections,
        timeout=5,
        health_check_interval=30,
        socket_keepalive=True,
    )
    return aioredis.Redis(connection_pool=pool)


async def warm_redis(r: aioredis.Redis, n: int) -> None:
    """Open ``n`` pooled connections up front so the first traffic burst doesn't pay for TCP connects."""
    await asyncio.gather(*(r.ping() for _ in range(n)))


async def publish_invalidation(r: aioredis.Redis, what: str) -> None:
    """Tell every gateway process to drop cached config (keys, teams, routes, prompts)."""
    await r.publish(INVALIDATE_CHANNEL, what)
