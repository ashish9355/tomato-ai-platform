"""Reference app: Tomato refund-resolution agent (FastAPI + a single-page chat UI).

Run: ``uvicorn tomato.agent.main:app --port 8002`` (served under /agent/ behind Caddy).
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from tomato.agent.agent import RefundAgent
from tomato.agent.db import OrdersDB
from tomato.agent.tools import Toolbox
from tomato.common.config import ROOT, get_settings
from tomato.common.pii import setup_logging

UI = Path(__file__).with_name("ui.html")
IDLE_RESET_S = 30 * 60
log = logging.getLogger("tomato.agent")


def reset_if_idle(db: OrdersDB, agent: RefundAgent, now: float) -> bool:
    """Start the mock orders afresh after 30 idle minutes. Order times are relative to the last reset, so otherwise a
    long-running agent ends up with only old orders (no refund possible) and earlier visitors' refunds."""
    last_used = max([db.seeded_at, *(s.updated for s in agent.sessions.values())])
    if now - last_used < IDLE_RESET_S:
        return False
    db.reset()
    agent.sessions.clear()
    return True


async def _idle_reset_loop(db: OrdersDB, agent: RefundAgent) -> None:
    while True:
        await asyncio.sleep(60)
        try:
            reset_if_idle(db, agent, time.time())
        except Exception as e:
            log.warning("idle reset failed: %s", e)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    s = get_settings()
    db = OrdersDB(s.agent_db_path or str(ROOT / "data" / "orders.db"))
    app.state.db = db
    app.state.agent = RefundAgent(Toolbox(db))
    idle_reset = asyncio.create_task(_idle_reset_loop(db, app.state.agent))
    yield
    idle_reset.cancel()


setup_logging(get_settings().log_level)
app = FastAPI(title="Tomato refund agent", lifespan=lifespan)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = None
    customer_name: str | None = None
    chaos: str | None = None


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    return UI.read_text(encoding="utf-8").replace("__ADMIN_UI__", get_settings().admin_ui_url or "")


@app.post("/api/chat")
async def chat(body: ChatIn, request: Request) -> dict[str, Any]:
    agent: RefundAgent = request.app.state.agent
    sess = agent.session(body.session_id, body.customer_name)
    return await agent.turn(sess, body.message, body.chaos)


@app.get("/api/orders")
async def orders(request: Request) -> dict[str, Any]:
    db: OrdersDB = request.app.state.db
    return {"orders": db.query("SELECT o.id, c.name AS customer, c.phone, o.restaurant, o.value_inr, o.status, o.delivered_at, "
                               "o.promised_at FROM orders o JOIN customers c ON c.id = o.customer_id ORDER BY o.id"),
            "refunds": db.query("SELECT * FROM refunds WHERE source = 'agent' ORDER BY created_at DESC"),
            "escalations": db.query("SELECT * FROM escalations ORDER BY created_at DESC")}


@app.post("/api/reset")
async def reset(request: Request) -> dict[str, bool]:
    request.app.state.db.reset()
    request.app.state.agent.sessions.clear()
    return {"ok": True}


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
