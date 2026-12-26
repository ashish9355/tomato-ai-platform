"""MCP server over the Tomato AI platform: ask "which team spent the most yesterday?" from any MCP client.

stdio (Claude Desktop / Copilot CLI / VS Code):  python -m tomato.mcp_server
streamable HTTP (behind Caddy at /mcp):           python -m tomato.mcp_server --http --port 8003
The HTTP transport requires ``Authorization: Bearer <ADMIN_TOKEN>``. All tools are read-only.
No token is needed when ADMIN_AUTH_DISABLED=true, which opens the admin API as well.
"""
from __future__ import annotations

import argparse
import hmac
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import asyncpg
import httpx
from mcp.server.mcpserver import MCPServer

from tomato.common.catalog import MICRO_PAISE_PER_INR
from tomato.common.clickhouse import ClickHouse
from tomato.common.config import get_settings
from tomato.common.db import create_pool
from tomato.common.redis import create_redis
from tomato.gateway.limits import spend_key

IST = timezone(timedelta(hours=5, minutes=30))
mcp = MCPServer(
    name="tomato-ai-platform",
    instructions="Read-only analytics over Tomato's LLM gateway: spend and usage by team, latency, errors, cache, "
                 "provider health, prompt registry and eval results. Money is in INR; days are IST calendar days.",
)


class _Deps:
    pool: asyncpg.Pool | None = None
    ch: ClickHouse | None = None

    async def get(self) -> tuple[asyncpg.Pool, ClickHouse]:
        if self.pool is None:
            self.pool = await create_pool(min_size=1, max_size=4)
            self.ch = ClickHouse()
        assert self.ch is not None
        return self.pool, self.ch


deps = _Deps()


def _window(period: str) -> tuple[datetime, datetime, str]:
    now = datetime.now(IST)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    p = period.lower().strip().replace(" ", "_")
    if p == "today":
        return today, now, "today (IST)"
    if p == "yesterday":
        return today - timedelta(days=1), today, f"yesterday ({(today - timedelta(days=1)).date()} IST)"
    if p in ("this_month", "month"):
        return today.replace(day=1), now, "this month (IST)"
    if p.endswith("d") and p[:-1].isdigit():
        return now - timedelta(days=int(p[:-1])), now, f"last {p[:-1]} days"
    if p.endswith("h") and p[:-1].isdigit():
        return now - timedelta(hours=int(p[:-1])), now, f"last {p[:-1]} hours"
    raise ValueError("period must be today, yesterday, this_month, <N>d or <N>h")


def _ch_ts(d: datetime) -> str:
    return d.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


def _f(v: Any, nd: int = 2) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if x != x else round(x, nd)


@mcp.tool()
async def spend_by_team(period: str = "yesterday", top: int = 10) -> dict[str, Any]:
    """Rank teams by LLM spend (INR) for a period: today, yesterday, this_month, 7d, 24h ... Answers questions like
    'which team spent the most yesterday?'."""
    start, end, label = _window(period)
    _, ch = await deps.get()
    rows = await ch.query(
        "SELECT any(team_name) AS team, team_id, sum(cost_micro) / 1e8 AS spend_inr, count() AS requests, "
        "sum(tokens_in + tokens_out) AS tokens, countIf(status = 'error') AS errors, countIf(startsWith(cache, 'hit')) AS cache_hits "
        "FROM traces WHERE ts >= {s:DateTime} AND ts < {e:DateTime} AND is_shadow = 0 GROUP BY team_id "
        "ORDER BY spend_inr DESC LIMIT {n:UInt32}", {"s": _ch_ts(start), "e": _ch_ts(end), "n": max(1, min(top, 100))})
    teams = [{"team": r["team"], "spend_inr": _f(r["spend_inr"], 6), "requests": r["requests"], "tokens": r["tokens"],
              "errors": r["errors"], "cache_hits": r["cache_hits"]} for r in rows]
    return {"period": label, "teams": teams, "top_team": teams[0]["team"] if teams else None,
            "total_spend_inr": round(sum(t["spend_inr"] for t in teams), 6)}


@mcp.tool()
async def team_usage(team_name: str) -> dict[str, Any]:
    """Budget status of one team: budget, spend in the current budget period, remaining, keys and last-24h traffic."""
    pool, ch = await deps.get()
    t = await pool.fetchrow("SELECT id, name, budget_inr, token_budget, budget_period, default_route, blocked_topics, "
                            "(SELECT count(*) FROM api_keys k WHERE k.team_id = teams.id AND status = 'active') AS keys "
                            "FROM teams WHERE lower(name) = lower($1)", team_name)
    if t is None:
        names = [r["name"] for r in await pool.fetch("SELECT name FROM teams WHERE NOT is_eval ORDER BY name")]
        return {"error": f"team '{team_name}' not found", "teams": names}
    r = create_redis(max_connections=2)
    try:
        h = await r.hgetall(spend_key(str(t["id"]), t["budget_period"]))
    finally:
        await r.aclose()
    spent = int(h.get("cost", 0)) / MICRO_PAISE_PER_INR if h else None
    if spent is None:
        spent = float(await pool.fetchval("SELECT COALESCE(sum(cost_micro),0) FROM usage_daily WHERE team_id = $1", t["id"])) / MICRO_PAISE_PER_INR
    day = await ch.query(
        "SELECT count() AS requests, countIf(status = 'error') AS errors, quantileTDigestIf(0.95)(latency_ms, status='ok') AS p95_ms "
        "FROM traces WHERE team_id = {t:String} AND ts >= now64() - toIntervalHour(24) AND is_shadow = 0", {"t": str(t["id"])})
    budget = float(t["budget_inr"]) if t["budget_inr"] is not None else None
    return {"team": t["name"], "budget_period": t["budget_period"], "budget_inr": budget, "spent_inr": round(spent, 6),
            "remaining_inr": None if budget is None else round(budget - spent, 6), "default_route": t["default_route"],
            "blocked_topics": t["blocked_topics"], "active_keys": t["keys"],
            "last_24h": {"requests": day[0]["requests"], "errors": day[0]["errors"], "p95_ms": _f(day[0]["p95_ms"])} if day else {}}


@mcp.tool()
async def latency_report(hours: int = 24, team_name: str | None = None) -> dict[str, Any]:
    """p50/p95 latency, error rate, fallback rate and gateway overhead per model (optionally for one team)."""
    _, ch = await deps.get()
    cond = "ts >= now64() - toIntervalHour({h:UInt32}) AND is_shadow = 0"
    params: dict[str, Any] = {"h": max(1, min(hours, 24 * 90))}
    if team_name:
        cond += " AND team_name = {team:String}"
        params["team"] = team_name
    rows = await ch.query(
        "SELECT model, count() AS requests, countIf(status = 'error') / count() AS error_rate, countIf(fallback = 1) AS fallbacks, "
        "quantileTDigestIf(0.5)(latency_ms, status='ok') AS p50_ms, quantileTDigestIf(0.95)(latency_ms, status='ok') AS p95_ms, "
        "quantileTDigestIf(0.95)(overhead_ms, status='ok' AND overhead_ms IS NOT NULL) AS p95_overhead_ms "
        f"FROM traces WHERE {cond} AND model != '' GROUP BY model ORDER BY requests DESC", params)
    return {"window_hours": params["h"], "team": team_name, "models": [
        {"model": r["model"], "requests": r["requests"], "error_rate": _f(r["error_rate"], 4), "fallbacks": r["fallbacks"],
         "p50_ms": _f(r["p50_ms"]), "p95_ms": _f(r["p95_ms"]), "p95_gateway_overhead_ms": _f(r["p95_overhead_ms"], 3)} for r in rows]}


@mcp.tool()
async def recent_errors(hours: int = 1, limit: int = 10) -> list[dict[str, Any]]:
    """Most recent failed requests (status error / rate limited / budget exceeded / blocked) with their error codes."""
    _, ch = await deps.get()
    rows = await ch.query(
        "SELECT request_id, formatDateTime(ts, '%Y-%m-%d %H:%i:%S') AS at_utc, team_name, status, error_code, error_message, "
        "model, provider FROM traces WHERE ts >= now64() - toIntervalHour({h:UInt32}) AND status != 'ok' "
        "ORDER BY ts DESC LIMIT {n:UInt32}", {"h": max(1, min(hours, 24 * 30)), "n": max(1, min(limit, 100))})
    return rows


@mcp.tool()
async def provider_health() -> dict[str, Any]:
    """Circuit-breaker state per provider (closed / half_open / open) and live latency estimates."""
    s = get_settings()
    async with httpx.AsyncClient(base_url=s.gateway_url, timeout=5) as c:
        r = await c.get("/admin/breakers", headers={"X-Admin-Token": s.admin_token})
        return r.json() if r.status_code == 200 else {"error": f"gateway returned {r.status_code}"}


@mcp.tool()
async def cache_stats(hours: int = 24) -> list[dict[str, Any]]:
    """Semantic-cache hit rate per team."""
    _, ch = await deps.get()
    rows = await ch.query(
        "SELECT any(team_name) AS team, countIf(cache IN ('hit_exact','hit_semantic','miss')) AS lookups, "
        "countIf(cache = 'hit_exact') AS exact_hits, countIf(cache = 'hit_semantic') AS semantic_hits "
        "FROM traces WHERE ts >= now64() - toIntervalHour({h:UInt32}) AND is_shadow = 0 GROUP BY team_id HAVING lookups > 0 "
        "ORDER BY lookups DESC", {"h": max(1, min(hours, 24 * 90))})
    for r in rows:
        r["hit_rate"] = round((r["exact_hits"] + r["semantic_hits"]) / r["lookups"], 4) if r["lookups"] else 0.0
    return rows


@mcp.tool()
async def prompts() -> list[dict[str, Any]]:
    """Prompt registry: every prompt with its latest version and which version each label (production, ...) points to."""
    pool, _ = await deps.get()
    rows = await pool.fetch(
        "SELECT p.name, (SELECT max(version) FROM prompt_versions v WHERE v.prompt_id = p.id) AS latest, "
        "(SELECT jsonb_object_agg(label, version) FROM prompt_labels l WHERE l.prompt_id = p.id) AS labels FROM prompts p ORDER BY name")
    return [{"name": r["name"], "latest_version": r["latest"], "labels": r["labels"] or {}} for r in rows]


@mcp.tool()
async def latest_eval(prompt_name: str | None = None) -> dict[str, Any]:
    """Summary of the most recent eval run (accuracy, latency and cost per prompt version x model)."""
    pool, _ = await deps.get()
    r = await pool.fetchrow(
        "SELECT r.id, r.status, r.versions, r.models, r.summary, r.created_at, p.name AS prompt, d.name AS dataset "
        "FROM eval_runs r JOIN prompts p ON p.id = r.prompt_id JOIN datasets d ON d.id = r.dataset_id "
        "WHERE ($1::text IS NULL OR p.name = $1) ORDER BY r.created_at DESC LIMIT 1", prompt_name)
    if r is None:
        return {"error": "no eval runs yet"}
    return {"run_id": str(r["id"]), "prompt": r["prompt"], "dataset": r["dataset"], "status": r["status"],
            "created_at": r["created_at"].isoformat(), "summary": r["summary"]}


@mcp.tool()
async def get_trace(request_id: str) -> dict[str, Any]:
    """Full trace of one gateway request (route, attempts/fallbacks, tokens, cost, cache, PII counts)."""
    _, ch = await deps.get()
    rows = await ch.query("SELECT * EXCEPT (input_preview, output_preview) FROM traces WHERE request_id = {r:String} LIMIT 1",
                          {"r": request_id})
    return rows[0] if rows else {"error": "trace not found"}


def http_app() -> Any:
    s = get_settings()
    inner = mcp.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, host="0.0.0.0")

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope["path"].startswith("/mcp") and not s.admin_auth_disabled:
            headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            auth = headers.get("authorization", "")
            token = auth[7:] if auth.lower().startswith("bearer ") else headers.get("x-admin-token", "")
            if not token or not hmac.compare_digest(token, s.admin_token):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")]})
                await send({"type": "http.response.body", "body": b'{"error":"Authorization: Bearer <ADMIN_TOKEN> required"}'})
                return
        await inner(scope, receive, send)

    return app


def main() -> None:
    import logging

    logging.getLogger("httpx").setLevel(logging.WARNING)
    ap = argparse.ArgumentParser()
    ap.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
    ap.add_argument("--port", type=int, default=8003)
    args = ap.parse_args()
    if args.http:
        import uvicorn

        uvicorn.run(http_app(), host="0.0.0.0", port=args.port, log_level="info")
    else:
        mcp.run("stdio")


if __name__ == "__main__":
    main()
