"""Control plane API (teams, keys, budgets, routing policies, prompt registry, evals, analytics).

Run: ``uvicorn tomato.control.main:app --port 8001``. Never on the request hot path: the gateway reads the same
Postgres tables (cached in-process) and is told about changes through Redis pub/sub invalidations.
"""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from tomato.common.catalog import get_catalog
from tomato.common.clickhouse import ClickHouse
from tomato.common.config import get_settings
from tomato.common.db import create_pool, migrate
from tomato.common.pii import setup_logging
from tomato.common.redis import create_redis
from tomato.common.teamstore import ensure_platform_team
from tomato.control import admin, analytics, registry
from tomato.control.common import CPState
from tomato.gateway.errors import GatewayError


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    s = get_settings()
    cp = CPState()
    cp.pool = await create_pool(min_size=1, max_size=10)
    await migrate(cp.pool)
    await ensure_platform_team(cp.pool)
    cp.redis = create_redis(max_connections=20)
    cp.ch = ClickHouse()
    cp.catalog = get_catalog()
    cp.gw = httpx.AsyncClient(base_url=s.gateway_url, timeout=10)
    if s.seed_demo:
        from tomato.common.redis import publish_invalidation
        from tomato.control.seed import seed

        new_keys = await seed(cp.pool)
        for name, key in new_keys.items():
            logging.getLogger("tomato.seed").warning("demo team '%s' created; API key (shown once): %s", name, key)
        await publish_invalidation(cp.redis, "all")
    app.state.cp = cp
    try:
        yield
    finally:
        await cp.gw.aclose()
        await cp.ch.close()
        await cp.redis.aclose()
        await cp.pool.close()


def create_app() -> FastAPI:
    setup_logging(get_settings().log_level)
    app = FastAPI(title="Tomato AI Platform — control plane", version="0.1.0", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    @app.exception_handler(GatewayError)
    async def _err(_: Request, e: GatewayError) -> JSONResponse:
        return e.response()

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, e: RequestValidationError) -> JSONResponse:
        msgs = "; ".join(f"{'.'.join(str(x) for x in err['loc'][1:])}: {err['msg']}" for err in e.errors()[:5])
        return GatewayError(400, f"Invalid request: {msgs}", "invalid_request_error", "validation_error").response()

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/auth-mode")
    async def auth_mode() -> dict[str, bool]:
        return {"login_required": not get_settings().admin_auth_disabled}

    app.include_router(admin.router)
    app.include_router(registry.router)
    app.include_router(analytics.router)
    return app


app = create_app()
