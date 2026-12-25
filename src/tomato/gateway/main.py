"""Gateway (data plane) ASGI app: ``uvicorn tomato.gateway.main:app``."""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from tomato.common.config import get_settings
from tomato.common.pii import setup_logging
from tomato.gateway.api import chat, hooks, misc
from tomato.gateway.errors import GatewayError
from tomato.gateway.state import AppState

log = logging.getLogger("tomato.gateway")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    st = AppState()
    await st.start()
    app.state.tomato = st
    try:
        yield
    finally:
        await st.close()


def create_app() -> FastAPI:
    s = get_settings()
    setup_logging(s.log_level)
    app = FastAPI(title="Tomato AI Gateway", version="0.1.0", lifespan=lifespan,
                  description="OpenAI-compatible LLM gateway: routing, fallbacks, cache, guardrails, budgets, traces.")
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
                       expose_headers=["*"])

    @app.exception_handler(GatewayError)
    async def _gateway_error(_: Request, e: GatewayError) -> JSONResponse:
        return e.response()

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, e: RequestValidationError) -> JSONResponse:
        return GatewayError(400, f"Invalid request: {e.errors()[:3]}").response()

    app.include_router(chat.router)
    app.include_router(misc.router)
    if s.tomato_eval_hooks:
        app.include_router(hooks.router)
        log.warning("TOMATO_EVAL_HOOKS enabled: /api/eval/* test hooks are mounted")
    return app


app = create_app()
