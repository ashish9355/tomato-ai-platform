from __future__ import annotations

import redis.asyncio as aioredis

from tomato.common.config import get_settings

INVALIDATE_CHANNEL = "tomato:invalidate"


def create_redis(max_connections: int = 200) -> aioredis.Redis:
    return aioredis.from_url(
        get_settings().redis_url,
        decode_responses=True,
        max_connections=max_connections,
        health_check_interval=30,
        socket_keepalive=True,
    )


async def publish_invalidation(r: aioredis.Redis, what: str) -> None:
    """Tell every gateway process to drop cached config (keys, teams, routes, prompts)."""
    await r.publish(INVALIDATE_CHANNEL, what)
