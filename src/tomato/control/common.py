"""Shared control-plane state and helpers."""
from __future__ import annotations

import hmac
import json
import uuid
from typing import Any

import asyncpg
import httpx
from fastapi import Header, Request
from redis.asyncio import Redis

from tomato.common.catalog import Catalog
from tomato.common.clickhouse import ClickHouse
from tomato.common.config import get_settings
from tomato.common.redis import publish_invalidation
from tomato.gateway.errors import GatewayError


class CPState:
    pool: asyncpg.Pool
    redis: Redis
    ch: ClickHouse
    catalog: Catalog
    gw: httpx.AsyncClient


def st(request: Request) -> CPState:
    return request.app.state.cp


async def require_admin(x_admin_token: str | None = Header(None), authorization: str | None = Header(None)) -> str:
    if get_settings().admin_auth_disabled:
        return "admin"
    token = x_admin_token
    if not token and authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token or not hmac.compare_digest(token, get_settings().admin_token):
        raise GatewayError(401, "Admin token required (X-Admin-Token header).", "authentication_error", "invalid_admin_token")
    return "admin"


def not_found(what: str) -> GatewayError:
    return GatewayError(404, f"{what} not found.", "invalid_request_error", "not_found")


def as_uuid(v: str, what: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(str(v))
    except ValueError:
        raise GatewayError(400, f"Invalid {what}.", "invalid_request_error", "invalid_id") from None


def row_dict(r: asyncpg.Record | None) -> dict[str, Any] | None:
    if r is None:
        return None
    d = dict(r)
    for k, v in d.items():
        if isinstance(v, uuid.UUID):
            d[k] = str(v)
        elif hasattr(v, "isoformat"):
            d[k] = v.isoformat()
        elif type(v).__name__ == "Decimal":
            d[k] = float(v)
    return d


async def audit(s: CPState, action: str, target: str, details: dict[str, Any] | None = None, actor: str = "admin") -> None:
    await s.pool.execute("INSERT INTO audit_log (actor, action, target, details) VALUES ($1, $2, $3, $4)",
                         actor, action, target, json.loads(json.dumps(details or {}, default=str)))


async def invalidate(s: CPState, what: str) -> None:
    await publish_invalidation(s.redis, what)
