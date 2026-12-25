"""Models list, feedback, health, metrics and small admin endpoints on the gateway."""
from __future__ import annotations

import hmac
import time
from typing import Any

import orjson
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse, Response

from tomato.gateway.errors import GatewayError, bad_request
from tomato.gateway.metrics import render_metrics
from tomato.gateway.state import AppState

router = APIRouter()


def _st(request: Request) -> AppState:
    return request.app.state.tomato


def _require_admin(st: AppState, token: str | None) -> None:
    if not token or not hmac.compare_digest(token, st.s.admin_token):
        raise GatewayError(401, "Admin token required (X-Admin-Token).", "authentication_error", "invalid_admin_token")


async def _json_body(request: Request) -> dict[str, Any]:
    try:
        data = orjson.loads(await request.body() or b"{}")
    except orjson.JSONDecodeError:
        raise bad_request("Body must be valid JSON.") from None
    if not isinstance(data, dict):
        raise bad_request("Body must be a JSON object.")
    return data


@router.get("/v1/models")
async def list_models(request: Request, authorization: str | None = Header(None)) -> dict[str, Any]:
    st = _st(request)
    ki = await st.auth.authenticate(authorization, request.headers.get("x-api-key"))
    allowed = ki.team.allowed_models
    data: list[dict[str, Any]] = [{"id": "auto", "object": "model", "created": 0, "owned_by": "tomato",
                                   "description": f"Routes by the team's default policy ({ki.team.default_route})."}]
    seen = set()
    for r in [*st.routes.global_routes.values(), *[v for (t, _), v in st.routes.team_routes.items() if t == ki.team.id]]:
        if r.name in seen:
            continue
        seen.add(r.name)
        data.append({"id": f"route:{r.name}", "object": "model", "created": 0, "owned_by": "tomato",
                     "description": f"Route '{r.name}' ({r.strategy})."})
    for m in st.catalog.enabled_models():
        if m.provider not in st.providers or (allowed is not None and m.id not in allowed):
            continue
        data.append({"id": m.id, "object": "model", "created": 0, "owned_by": m.provider,
                     "pricing_inr_per_m": {"input": round(m.price_in_inr_per_m, 4), "output": round(m.price_out_inr_per_m, 4)},
                     "tools": m.tools, "json_schema": m.json_schema, "context": m.context})
    return {"object": "list", "data": data}


@router.post("/v1/feedback")
async def feedback(request: Request) -> dict[str, Any]:
    """Online quality signal for A/B routing: {"request_id": "...", "score": 1 | 0 | -1, "comment": "..."}"""
    st = _st(request)
    ki = await st.auth.authenticate(request.headers.get("authorization"), request.headers.get("x-api-key"))
    try:
        data = orjson.loads(await request.body())
    except orjson.JSONDecodeError:
        raise bad_request("Body must be JSON.") from None
    if not isinstance(data, dict) or not data.get("request_id"):
        raise bad_request("'request_id' is required.", "request_id")
    score = data.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not -1 <= score <= 1:
        raise bad_request("'score' must be a number between -1 and 1.", "score")
    st.tracer.emit({"request_id": str(data["request_id"])[:100], "team_id": ki.team.id, "score": float(score),
                    "label": str(data.get("label") or "")[:50], "comment": str(data.get("comment") or "")[:500],
                    "ts": time.time()}, stream=st.s.feedback_stream)
    purged = None
    if score < 0:  # a bad answer must never be served again from the cache
        purged = await st.cache.purge_for_request(str(data["request_id"])[:100])
    return {"ok": True, "cache_entry_purged": purged}


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    st = _st(request)
    checks: dict[str, Any] = {}
    try:
        await st.redis.ping()
        checks["redis"] = "ok"
    except Exception as e:
        checks["redis"] = f"error: {e}"
    try:
        await st.pool.fetchval("SELECT 1")
        checks["postgres"] = "ok"
    except Exception as e:
        checks["postgres"] = f"error: {e}"
    checks["providers"] = st.known_providers()
    checks["breakers"] = {p: v.get("state") for p, v in st.breaker.snapshot().items()}
    checks["trace_buffer"] = st.tracer.stats()
    ok = checks["redis"] == "ok" and checks["postgres"] == "ok"
    return JSONResponse({"status": "ok" if ok else "degraded", **checks}, status_code=200 if ok else 503)


@router.get("/metrics")
async def metrics() -> Response:
    data, ctype = render_metrics()
    return Response(data, media_type=ctype)


# ---- admin (used by the control plane / admin UI) ----------------------------------------------------------
@router.get("/admin/breakers")
async def breakers(request: Request, x_admin_token: str | None = Header(None)) -> dict[str, Any]:
    st = _st(request)
    _require_admin(st, x_admin_token)
    return {"breakers": st.breaker.snapshot(), "latency_ms": st.latency.snapshot()}


@router.post("/admin/breakers/{provider}")
async def force_breaker(provider: str, request: Request, x_admin_token: str | None = Header(None)) -> dict[str, Any]:
    st = _st(request)
    _require_admin(st, x_admin_token)
    data = await _json_body(request)
    state = str(data.get("state", "closed"))
    if provider not in st.providers or state not in ("open", "closed", "half_open"):
        raise bad_request("Unknown provider or state (open | closed | half_open).")
    await st.breaker.force(provider, state, data.get("cooldown_s"))
    return {"ok": True, "breakers": st.breaker.snapshot()}


@router.post("/admin/reload")
async def reload(request: Request, x_admin_token: str | None = Header(None)) -> dict[str, Any]:
    st = _st(request)
    _require_admin(st, x_admin_token)
    await st.reload("all")
    return {"ok": True}


@router.post("/admin/cache/purge")
async def purge_cache(request: Request, x_admin_token: str | None = Header(None)) -> dict[str, Any]:
    st = _st(request)
    _require_admin(st, x_admin_token)
    data = await _json_body(request)
    if data.get("entry_id"):
        return {"purged": int(await st.cache.purge_entry(int(data["entry_id"])))}
    if data.get("team_id"):
        return {"purged": await st.cache.purge_team(str(data["team_id"]))}
    raise bad_request("Provide 'entry_id' or 'team_id'.")
