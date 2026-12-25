"""Test hooks for automated grading. Mounted only when TOMATO_EVAL_HOOKS=true."""
from __future__ import annotations

import uuid
from typing import Any

import orjson
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from tomato.common.teamstore import create_team
from tomato.gateway.errors import bad_request
from tomato.gateway.state import AppState

router = APIRouter()


def _num(data: dict[str, Any], key: str, kind: type) -> Any:
    v = data.get(key)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
        raise bad_request(f"'{key}' must be a non-negative number.", key)
    return kind(v)


@router.post("/api/eval/team")
async def eval_team(request: Request) -> JSONResponse:
    st: AppState = request.app.state.tomato
    raw = await request.body()
    try:
        data = orjson.loads(raw) if raw and raw.strip() else {}
    except orjson.JSONDecodeError:
        raise bad_request("Body must be JSON.") from None
    if not isinstance(data, dict):
        raise bad_request("Body must be a JSON object.")
    rpm = _num(data, "rpm", int)
    budget = _num(data, "budget_inr", float)
    topics = data.get("blocked_topics") or []
    if not isinstance(topics, list):
        raise bad_request("'blocked_topics' must be an array.", "blocked_topics")
    name = str(data.get("name") or f"eval-{uuid.uuid4().hex[:10]}")
    team, key, krow = await create_team(st.pool, name, rpm=rpm, budget_inr=budget, blocked_topics=topics, is_eval=True)
    return JSONResponse({
        "api_key": key, "team_id": team["id"], "team_name": team["name"], "key_id": krow["id"],
        "rpm": krow.get("rpm_limit") or st.s.default_rpm, "budget_inr": team.get("budget_inr"),
        "blocked_topics": team.get("blocked_topics"),
    }, status_code=200)


@router.get("/api/eval/providers")
async def eval_providers(request: Request) -> dict[str, list[str]]:
    st: AppState = request.app.state.tomato
    return {"providers": st.known_providers()}
