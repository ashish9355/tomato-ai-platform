"""Teams, API keys, routing policies, models, providers and audit endpoints."""
from __future__ import annotations

import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, field_validator

from tomato.common.catalog import MICRO_PAISE_PER_INR
from tomato.common.config import get_settings
from tomato.common.teamstore import TEAM_COLUMNS, TEAM_MUTABLE, create_key, create_team, team_to_dict
from tomato.control.common import as_uuid, audit, invalidate, not_found, require_admin, row_dict, st
from tomato.gateway.errors import GatewayError, bad_request
from tomato.gateway.limits import period_id, period_start, spend_key
from tomato.gateway.routing.policy import STRATEGIES

router = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])
NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9 _.\-]{0,63}$")
KEY_COLUMNS = "id, team_id, name, key_prefix, rpm_limit, status, created_at, last_used_at"


# ---- validation -------------------------------------------------------------------------------------------
class TeamFields(BaseModel):
    name: str | None = None
    budget_inr: float | None = Field(None, ge=0)
    token_budget: int | None = Field(None, ge=0)
    budget_period: Literal["daily", "monthly", "total"] | None = None
    blocked_topics: list[Any] | None = None
    default_route: str | None = None
    allowed_models: list[str] | None = None
    cache_enabled: bool | None = None
    cache_threshold: float | None = Field(None, ge=0.5, le=1.0)
    cache_ttl_s: int | None = Field(None, ge=1, le=30 * 86400)
    cache_max_temperature: float | None = Field(None, ge=0, le=2)
    pii_restore: bool | None = None
    pii_redact_output: bool | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        if v is not None and not NAME_RE.match(v):
            raise ValueError("name must be 1-64 chars of letters, digits, space, _ . -")
        return v

    @field_validator("blocked_topics")
    @classmethod
    def _topics(cls, v: list[Any] | None) -> list[Any] | None:
        for t in v or []:
            if not (isinstance(t, str) and t.strip()) and not (isinstance(t, dict) and t.get("name")):
                raise ValueError("blocked_topics items must be strings or {name, description?, keywords?, examples?}")
        return v


class TeamCreate(TeamFields):
    name: str
    rpm: int | None = Field(None, ge=1, le=1_000_000)


class KeyCreate(BaseModel):
    name: str = "default"
    rpm_limit: int | None = Field(None, ge=1, le=1_000_000)


class KeyPatch(BaseModel):
    name: str | None = None
    rpm_limit: int | None = Field(None, ge=1, le=1_000_000)
    status: Literal["active", "revoked"] | None = None


class RouteBody(BaseModel):
    team_id: str | None = None
    name: str | None = None
    strategy: str | None = None
    candidates: list[str] | None = None
    config: dict[str, Any] | None = None


def _check_models(request: Request, ids: list[str] | None, field: str) -> None:
    cat = st(request).catalog
    bad = [m for m in ids or [] if cat.get(m) is None]
    if bad:
        raise bad_request(f"Unknown model(s) in {field}: {bad}. Known: {sorted(cat.models)}", field)


def _check_route(request: Request, body: RouteBody, partial: bool) -> None:
    if not partial or body.name is not None:
        if not body.name or not NAME_RE.match(body.name) or body.name.startswith("route:"):
            raise bad_request("Route name must be 1-64 chars of letters, digits, _ . -", "name")
    if body.strategy is not None and body.strategy not in STRATEGIES:
        raise bad_request(f"strategy must be one of {STRATEGIES}", "strategy")
    _check_models(request, body.candidates, "candidates")
    cfg = body.config or {}
    if body.strategy == "ab":
        variants = cfg.get("variants")
        if not isinstance(variants, list) or not variants:
            raise bad_request("An 'ab' route needs config.variants = [{name, model, weight}]", "config.variants")
        _check_models(request, [v.get("model") for v in variants if isinstance(v, dict) and v.get("model")], "config.variants")
    sh = cfg.get("shadow")
    if sh is not None:
        if not isinstance(sh, dict) or not sh.get("model"):
            raise bad_request("config.shadow must be {model, sample_rate}", "config.shadow")
        _check_models(request, [sh["model"]], "config.shadow.model")
        rate = sh.get("sample_rate", 0.1)
        if not isinstance(rate, (int, float)) or not 0 <= rate <= 1:
            raise bad_request("config.shadow.sample_rate must be between 0 and 1", "config.shadow.sample_rate")


# ---- teams ----------------------------------------------------------------------------------------------------
async def _usage_for(request: Request, teams: list[dict[str, Any]]) -> None:
    s = st(request)
    pipe = s.redis.pipeline(transaction=False)
    for t in teams:
        pipe.hgetall(spend_key(t["id"], t["budget_period"]))
    results = await pipe.execute()
    for t, h in zip(teams, results):
        if h:
            cost, tokens = int(h.get("cost", 0)), int(h.get("tokens", 0))
        else:  # not hydrated in redis yet: fall back to the durable rollup
            start = period_start(t["budget_period"])
            row = await s.pool.fetchrow(
                "SELECT COALESCE(SUM(cost_micro),0) c, COALESCE(SUM(tokens_in+tokens_out),0) t FROM usage_daily "
                "WHERE team_id = $1 AND ($2::date IS NULL OR day >= $2::date)",
                as_uuid(t["id"]), start.date() if start else None)
            cost, tokens = int(row["c"]), int(row["t"])
        t["usage"] = {"spent_inr": cost / MICRO_PAISE_PER_INR, "tokens": tokens, "period": t["budget_period"],
                      "period_id": period_id(t["budget_period"]), "budget_inr": t.get("budget_inr"),
                      "token_budget": t.get("token_budget")}


@router.get("/teams")
async def list_teams(request: Request, include_eval: bool = False) -> list[dict[str, Any]]:
    s = st(request)
    rows = await s.pool.fetch(
        f"SELECT {TEAM_COLUMNS}, (SELECT count(*) FROM api_keys k WHERE k.team_id = t.id AND k.status = 'active') AS key_count "
        f"FROM teams t WHERE ($1 OR NOT is_eval) ORDER BY name", include_eval)
    teams = [team_to_dict(r) for r in rows]
    await _usage_for(request, teams)
    return teams


@router.post("/teams")
async def new_team(body: TeamCreate, request: Request) -> dict[str, Any]:
    s = st(request)
    if await s.pool.fetchval("SELECT 1 FROM teams WHERE name = $1", body.name):
        raise GatewayError(409, f"Team '{body.name}' already exists.", "invalid_request_error", "conflict")
    _check_models(request, body.allowed_models, "allowed_models")
    extra = body.model_dump(exclude={"name", "rpm", "budget_inr", "token_budget", "blocked_topics"}, exclude_none=True)
    team, key, krow = await create_team(s.pool, body.name, rpm=body.rpm, budget_inr=body.budget_inr,
                                        token_budget=body.token_budget, blocked_topics=body.blocked_topics, **extra)
    await audit(s, "team.create", team["name"], body.model_dump(exclude_none=True))
    await invalidate(s, "teams")
    return {"team": team, "api_key": key, "key": krow}


async def _get_team(request: Request, team_id: str) -> dict[str, Any]:
    row = await st(request).pool.fetchrow(f"SELECT {TEAM_COLUMNS} FROM teams WHERE id = $1", as_uuid(team_id))
    if row is None:
        raise not_found("Team")
    return team_to_dict(row)


@router.get("/teams/{team_id}")
async def get_team(team_id: str, request: Request) -> dict[str, Any]:
    t = await _get_team(request, team_id)
    await _usage_for(request, [t])
    t["keys"] = await list_keys(team_id, request)
    return t


@router.patch("/teams/{team_id}")
async def patch_team(team_id: str, body: TeamFields, request: Request) -> dict[str, Any]:
    s = st(request)
    await _get_team(request, team_id)
    changes = body.model_dump(exclude_unset=True)
    for k in ("cache_enabled", "cache_threshold", "cache_ttl_s", "cache_max_temperature", "pii_restore",
              "pii_redact_output", "budget_period", "name", "default_route"):
        if k in changes and changes[k] is None:
            raise bad_request(f"'{k}' cannot be null.", k)
    _check_models(request, changes.get("allowed_models"), "allowed_models")
    changes = {k: v for k, v in changes.items() if k in TEAM_MUTABLE}
    if not changes:
        return await get_team(team_id, request)
    cols = list(changes)
    sets = ", ".join(f"{c} = ${i + 2}" for i, c in enumerate(cols))
    await s.pool.execute(f"UPDATE teams SET {sets}, updated_at = now() WHERE id = $1", as_uuid(team_id), *[changes[c] for c in cols])
    await audit(s, "team.update", team_id, changes)
    await invalidate(s, "teams")
    return await get_team(team_id, request)


@router.delete("/teams/{team_id}")
async def delete_team(team_id: str, request: Request) -> dict[str, Any]:
    s = st(request)
    name = await s.pool.fetchval("DELETE FROM teams WHERE id = $1 AND name <> 'platform' RETURNING name", as_uuid(team_id))
    if name is None:
        raise not_found("Team (or it is the protected platform team)")
    await audit(s, "team.delete", name)
    await invalidate(s, "teams")
    return {"ok": True}


@router.post("/teams/{team_id}/cache/purge")
async def purge_team_cache(team_id: str, request: Request) -> dict[str, Any]:
    s = st(request)
    await _get_team(request, team_id)
    n = await s.pool.fetchval(
        "WITH d AS (DELETE FROM semantic_cache WHERE team_id = $1 RETURNING 1) SELECT count(*) FROM d", as_uuid(team_id))
    cursor = 0
    while True:
        cursor, keys = await s.redis.scan(cursor, match=f"tomato:xc:{team_id}:*", count=500)
        if keys:
            await s.redis.delete(*keys)
        if cursor == 0:
            break
    await audit(s, "cache.purge", team_id, {"entries": int(n or 0)})
    return {"purged": int(n or 0)}


# ---- keys -----------------------------------------------------------------------------------------------------
@router.get("/teams/{team_id}/keys")
async def list_keys(team_id: str, request: Request) -> list[dict[str, Any]]:
    rows = await st(request).pool.fetch(f"SELECT {KEY_COLUMNS} FROM api_keys WHERE team_id = $1 ORDER BY created_at",
                                        as_uuid(team_id))
    return [row_dict(r) for r in rows]


@router.post("/teams/{team_id}/keys")
async def new_key(team_id: str, body: KeyCreate, request: Request) -> dict[str, Any]:
    s = st(request)
    await _get_team(request, team_id)
    key, krow = await create_key(s.pool, team_id, body.name, body.rpm_limit)
    await audit(s, "key.create", team_id, {"name": body.name, "prefix": krow["key_prefix"]})
    return {"api_key": key, "key": krow}


@router.patch("/keys/{key_id}")
async def patch_key(key_id: str, body: KeyPatch, request: Request) -> dict[str, Any]:
    s = st(request)
    changes = body.model_dump(exclude_unset=True)
    if "status" in changes and changes["status"] is None:
        raise bad_request("'status' cannot be null.", "status")
    if changes:
        cols = list(changes)
        sets = ", ".join(f"{c} = ${i + 2}" for i, c in enumerate(cols))
        await s.pool.execute(f"UPDATE api_keys SET {sets} WHERE id = $1", as_uuid(key_id), *[changes[c] for c in cols])
        await audit(s, "key.update", key_id, changes)
        await invalidate(s, "keys")
    row = await s.pool.fetchrow(f"SELECT {KEY_COLUMNS} FROM api_keys WHERE id = $1", as_uuid(key_id))
    if row is None:
        raise not_found("Key")
    return row_dict(row)


@router.delete("/keys/{key_id}")
async def revoke_key(key_id: str, request: Request) -> dict[str, Any]:
    s = st(request)
    n = await s.pool.fetchval("UPDATE api_keys SET status = 'revoked' WHERE id = $1 RETURNING 1", as_uuid(key_id))
    if not n:
        raise not_found("Key")
    await audit(s, "key.revoke", key_id)
    await invalidate(s, "keys")
    return {"ok": True}


# ---- routes ---------------------------------------------------------------------------------------------------
ROUTE_SQL = ("SELECT r.id, r.team_id, t.name AS team_name, r.name, r.strategy, r.candidates, r.config, r.created_at, r.updated_at "
             "FROM routes r LEFT JOIN teams t ON t.id = r.team_id")


@router.get("/routes")
async def list_routes(request: Request) -> list[dict[str, Any]]:
    rows = await st(request).pool.fetch(ROUTE_SQL + " ORDER BY r.team_id NULLS FIRST, r.name")
    return [row_dict(r) for r in rows]


@router.post("/routes")
async def new_route(body: RouteBody, request: Request) -> dict[str, Any]:
    s = st(request)
    body.strategy = body.strategy or "best_quality"
    _check_route(request, body, partial=False)
    team = as_uuid(body.team_id, "team_id") if body.team_id else None
    try:
        rid = await s.pool.fetchval(
            "INSERT INTO routes (team_id, name, strategy, candidates, config) VALUES ($1,$2,$3,$4,$5) RETURNING id",
            team, body.name, body.strategy, body.candidates or [], body.config or {})
    except Exception as e:
        if "unique" in str(e).lower():
            raise GatewayError(409, f"Route '{body.name}' already exists for this scope.", "invalid_request_error", "conflict") from None
        raise
    await audit(s, "route.create", body.name or "", body.model_dump(exclude_none=True))
    await invalidate(s, "routes")
    return row_dict(await s.pool.fetchrow(ROUTE_SQL + " WHERE r.id = $1", rid))


@router.patch("/routes/{route_id}")
async def patch_route(route_id: str, body: RouteBody, request: Request) -> dict[str, Any]:
    s = st(request)
    cur = await s.pool.fetchrow("SELECT * FROM routes WHERE id = $1", as_uuid(route_id))
    if cur is None:
        raise not_found("Route")
    merged = RouteBody(name=body.name if body.name is not None else cur["name"],
                       strategy=body.strategy or cur["strategy"],
                       candidates=body.candidates if body.candidates is not None else list(cur["candidates"]),
                       config=body.config if body.config is not None else dict(cur["config"]))
    _check_route(request, merged, partial=False)
    await s.pool.execute("UPDATE routes SET name=$2, strategy=$3, candidates=$4, config=$5, updated_at=now() WHERE id=$1",
                         as_uuid(route_id), merged.name, merged.strategy, merged.candidates, merged.config)
    await audit(s, "route.update", route_id, body.model_dump(exclude_unset=True))
    await invalidate(s, "routes")
    return row_dict(await s.pool.fetchrow(ROUTE_SQL + " WHERE r.id = $1", as_uuid(route_id)))


@router.delete("/routes/{route_id}")
async def delete_route(route_id: str, request: Request) -> dict[str, Any]:
    s = st(request)
    name = await s.pool.fetchval("DELETE FROM routes WHERE id = $1 RETURNING name", as_uuid(route_id))
    if name is None:
        raise not_found("Route")
    await audit(s, "route.delete", name)
    await invalidate(s, "routes")
    return {"ok": True}


# ---- models / providers -----------------------------------------------------------------------------------------
@router.get("/models")
async def list_models(request: Request) -> list[dict[str, Any]]:
    cat = st(request).catalog
    return [{"id": m.id, "provider": m.provider, "upstream": m.upstream, "enabled": cat.provider_enabled(m.provider),
             "price_in_inr_per_m": round(m.price_in_inr_per_m, 4), "price_out_inr_per_m": round(m.price_out_inr_per_m, 4),
             "quality": m.quality, "tools": m.tools, "json_schema": m.json_schema, "context": m.context,
             "last_resort": m.last_resort} for m in cat.models.values()]


def _admin_headers() -> dict[str, str]:
    return {"X-Admin-Token": get_settings().admin_token}


@router.get("/providers")
async def providers(request: Request) -> dict[str, Any]:
    r = await st(request).gw.get("/admin/breakers", headers=_admin_headers())
    if r.status_code != 200:
        raise GatewayError(502, f"Gateway returned {r.status_code}: {r.text[:200]}", "server_error", "gateway_unavailable")
    return r.json()


class BreakerBody(BaseModel):
    state: Literal["open", "closed", "half_open"]
    cooldown_s: float | None = Field(None, gt=0, le=3600)


@router.post("/providers/{name}/breaker")
async def force_breaker(name: str, body: BreakerBody, request: Request) -> dict[str, Any]:
    s = st(request)
    payload = body.model_dump(exclude_none=True)
    r = await s.gw.post(f"/admin/breakers/{name}", json=payload, headers=_admin_headers())
    if r.status_code != 200:
        raise GatewayError(r.status_code, r.text[:300], "invalid_request_error", "breaker_update_failed")
    await audit(s, "breaker.force", name, payload)
    return await providers(request)


@router.get("/audit")
async def audit_log(request: Request, limit: int = 100) -> list[dict[str, Any]]:
    rows = await st(request).pool.fetch("SELECT * FROM audit_log ORDER BY id DESC LIMIT $1", min(max(limit, 1), 1000))
    return [row_dict(r) for r in rows]
