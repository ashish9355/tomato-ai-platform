"""Dashboard analytics over the ClickHouse trace store (+ Postgres for shadow results and cache entries)."""
from __future__ import annotations

from datetime import datetime
from typing import Any

import orjson
from fastapi import APIRouter, Depends, Request

from tomato.control.common import not_found, require_admin, row_dict, st

router = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])

AGG = """
    count() AS requests,
    countIf(status = 'error') AS errors,
    countIf(status IN ('rate_limited', 'budget_exceeded', 'blocked')) AS rejected,
    quantileTDigestIf(0.5)(latency_ms, status = 'ok') AS p50_ms,
    quantileTDigestIf(0.95)(latency_ms, status = 'ok') AS p95_ms,
    sum(cost_micro) / 1e8 AS spend_inr,
    sum(tokens_in) AS tokens_in,
    sum(tokens_out) AS tokens_out,
    countIf(startsWith(cache, 'hit')) AS cache_hits,
    countIf(cache IN ('hit_exact', 'hit_semantic', 'miss')) AS cache_lookups,
    countIf(fallback = 1) AS fallbacks
"""


def _f(v: Any, nd: int = 2) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if x != x else round(x, nd)  # NaN -> 0


def _rates(d: dict[str, Any]) -> dict[str, Any]:
    req = int(d.get("requests") or 0)
    d["error_rate"] = round(int(d.get("errors") or 0) / req, 4) if req else 0.0
    looks = int(d.get("cache_lookups") or 0)
    d["cache_hit_rate"] = round(int(d.get("cache_hits") or 0) / looks, 4) if looks else 0.0
    d["fallback_rate"] = round(int(d.get("fallbacks") or 0) / req, 4) if req else 0.0
    for k in ("p50_ms", "p95_ms", "p50_overhead_ms", "p95_overhead_ms"):
        if k in d:
            d[k] = _f(d[k], 2 if "overhead" not in k else 3)
    if "spend_inr" in d:
        d["spend_inr"] = _f(d["spend_inr"], 6)
    return d


def _where(team_id: str | None, extra: str = "") -> str:
    w = "ts >= now64() - toIntervalHour({hours:UInt32}) AND is_shadow = 0"
    if team_id:
        w += " AND team_id = {team:String}"
    return w + extra


@router.get("/overview")
async def overview(request: Request, hours: int = 24, team_id: str | None = None) -> dict[str, Any]:
    ch = st(request).ch
    hours = min(max(hours, 1), 24 * 90)
    p = {"hours": hours, "team": team_id or ""}
    where = _where(team_id)
    totals = await ch.query(f"""
        SELECT {AGG},
            quantileTDigestIf(0.5)(overhead_ms, status = 'ok' AND overhead_ms IS NOT NULL) AS p50_overhead_ms,
            quantileTDigestIf(0.95)(overhead_ms, status = 'ok' AND overhead_ms IS NOT NULL) AS p95_overhead_ms,
            sum(pii_total) AS pii_redactions, countIf(status = 'blocked') AS blocked
        FROM traces WHERE {where}""", p)
    by_team = await ch.query(f"""
        SELECT team_id, any(team_name) AS team_name, {AGG}
        FROM traces WHERE {where} GROUP BY team_id ORDER BY spend_inr DESC, requests DESC""", p)
    by_model = await ch.query(f"""
        SELECT model, any(provider) AS provider, {AGG}
        FROM traces WHERE {where} AND model != '' GROUP BY model ORDER BY requests DESC""", p)
    step = "toStartOfFiveMinutes(ts)" if hours <= 6 else ("toStartOfHour(ts)" if hours <= 72 else "toStartOfDay(ts)")
    series = await ch.query(f"""
        SELECT formatDateTime({step}, '%Y-%m-%dT%H:%i:%SZ') AS bucket, {AGG}
        FROM traces WHERE {where} GROUP BY bucket ORDER BY bucket""", p)
    t = _rates(totals[0] if totals else {"requests": 0})
    return {"window_hours": hours, "totals": t, "by_team": [_rates(r) for r in by_team],
            "by_model": [_rates(r) for r in by_model], "timeseries": [_rates(r) for r in series]}


LIST_COLS = ("request_id, formatDateTime(ts, '%Y-%m-%dT%H:%i:%S.%fZ') AS ts_iso, team_id, team_name, route, strategy, model, provider, "
             "status, http_status, error_code, stream, cache, cache_similarity, fallback, attempt_count, tokens_in, "
             "tokens_out, cost_micro / 1e8 AS cost_inr, latency_ms, ttft_ms, overhead_ms, prompt_ref, ab_variant, pii_total, "
             "session_id, tags, is_shadow")


@router.get("/traces")
async def traces(request: Request, team_id: str | None = None, status: str | None = None, model: str | None = None,
                 route: str | None = None, cache: str | None = None, session_id: str | None = None, q: str | None = None,
                 limit: int = 100, before: str | None = None, hours: int = 24 * 7, include_shadow: bool = False) -> list[dict[str, Any]]:
    conds = ["ts >= now64() - toIntervalHour({hours:UInt32})"]
    p: dict[str, Any] = {"hours": min(max(hours, 1), 24 * 90), "limit": min(max(limit, 1), 500)}
    if not include_shadow:
        conds.append("is_shadow = 0")
    for name, val, col in (("team", team_id, "team_id"), ("status", status, "status"), ("model", model, "model"),
                           ("route", route, "route"), ("session", session_id, "session_id")):
        if val:
            conds.append(f"{col} = {{{name}:String}}")
            p[name] = val
    if cache:
        if cache == "hit":
            conds.append("startsWith(cache, 'hit')")
        else:
            conds.append("cache = {cache:String}")
            p["cache"] = cache.replace("-", "_")
    if q:
        conds.append("(request_id = {q:String} OR positionCaseInsensitive(input_preview, {q:String}) > 0 "
                     "OR positionCaseInsensitive(output_preview, {q:String}) > 0 OR positionCaseInsensitive(error_message, {q:String}) > 0)")
        p["q"] = q
    if before:
        try:
            p["before"] = datetime.fromisoformat(before.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M:%S.%f")
            conds.append("ts < parseDateTime64BestEffort({before:String}, 3, 'UTC')")
        except ValueError:
            pass
    rows = await st(request).ch.query(
        f"SELECT {LIST_COLS} FROM traces WHERE {' AND '.join(conds)} ORDER BY ts DESC LIMIT {{limit:UInt32}}", p)
    for r in rows:
        r["ts"] = r.pop("ts_iso", None)
        r["cost_inr"] = _f(r.get("cost_inr"), 8)
        r["stream"], r["fallback"], r["is_shadow"] = bool(r["stream"]), bool(r["fallback"]), bool(r["is_shadow"])
    return rows


@router.get("/traces/{request_id}")
async def trace(request_id: str, request: Request) -> dict[str, Any]:
    rows = await st(request).ch.query(
        f"SELECT {LIST_COLS}, requested_model, primary_model, error_message, attempts, pii_counts, blocked_reason, "
        "schema_status, schema_errors, tool_errors, input_preview, output_preview, tool_calls, finish_reason, "
        "usage_estimated, chaos, cache_reason, cached_tokens, provider_ms, spans "
        "FROM traces WHERE request_id = {rid:String} ORDER BY ts DESC LIMIT 1", {"rid": request_id})
    if not rows:
        raise not_found("Trace (it may still be in the async pipeline; retry in a second)")
    r = rows[0]
    r["ts"] = r.pop("ts_iso", None)
    for k in ("attempts", "pii_counts", "schema_errors", "tool_errors", "tool_calls", "spans"):
        try:
            r[k] = orjson.loads(r.get(k) or "null")
        except orjson.JSONDecodeError:
            pass
    r["cost_inr"] = _f(r.get("cost_inr"), 8)
    for k in ("stream", "fallback", "is_shadow", "usage_estimated"):
        r[k] = bool(r.get(k))
    return r


@router.get("/shadow")
async def shadow(request: Request, hours: int = 168) -> dict[str, Any]:
    pool = st(request).pool
    summary = await pool.fetch(
        "SELECT route, primary_model, candidate_model, count(*) AS n, avg(similarity) AS avg_similarity, "
        "count(*) FILTER (WHERE judge = 'candidate') AS candidate_wins, count(*) FILTER (WHERE judge = 'primary') AS primary_wins, "
        "count(*) FILTER (WHERE judge = 'tie') AS ties, count(*) FILTER (WHERE candidate_error IS NOT NULL) AS candidate_errors, "
        "percentile_cont(0.5) WITHIN GROUP (ORDER BY primary_latency_ms) AS primary_p50_ms, "
        "percentile_cont(0.5) WITHIN GROUP (ORDER BY candidate_latency_ms) AS candidate_p50_ms, "
        "sum(primary_cost_inr) AS primary_cost_inr, sum(candidate_cost_inr) AS candidate_cost_inr "
        "FROM shadow_results WHERE created_at >= now() - make_interval(hours => $1) "
        "GROUP BY route, primary_model, candidate_model ORDER BY n DESC", min(max(hours, 1), 24 * 90))
    recent = await pool.fetch(
        "SELECT id, created_at, route, primary_model, candidate_model, similarity, judge, primary_latency_ms, "
        "candidate_latency_ms, primary_cost_inr, candidate_cost_inr, candidate_error, trace_id FROM shadow_results "
        "ORDER BY id DESC LIMIT 50")
    out = []
    for r in summary:
        d = row_dict(r)
        for k in ("avg_similarity", "primary_p50_ms", "candidate_p50_ms"):
            d[k] = _f(d.get(k), 3)
        for k in ("primary_cost_inr", "candidate_cost_inr"):
            d[k] = _f(d.get(k), 6)
        out.append(d)
    return {"summary": out, "recent": [row_dict(r) for r in recent]}


@router.get("/ab")
async def ab(request: Request, hours: int = 168) -> list[dict[str, Any]]:
    rows = await st(request).ch.query("""
        SELECT t.route AS route, t.ab_variant AS ab_variant, t.model AS model, count() AS requests,
            countIf(t.status = 'error') AS errors,
            quantileTDigestIf(0.5)(t.latency_ms, t.status = 'ok') AS p50_ms,
            quantileTDigestIf(0.95)(t.latency_ms, t.status = 'ok') AS p95_ms,
            avg(t.cost_micro) / 1e8 AS avg_cost_inr,
            countIf(f.n > 0) AS feedback_n, avgIf(f.s, f.n > 0) AS feedback_avg
        FROM traces AS t
        LEFT JOIN (SELECT request_id, avg(score) AS s, count() AS n FROM feedback GROUP BY request_id) AS f
            ON f.request_id = t.request_id
        WHERE t.ts >= now64() - toIntervalHour({hours:UInt32}) AND t.ab_variant != '' AND t.is_shadow = 0
        GROUP BY route, ab_variant, model ORDER BY route, ab_variant, requests DESC""", {"hours": min(max(hours, 1), 24 * 90)})
    for r in rows:
        _rates(r)
        r["avg_cost_inr"] = _f(r.get("avg_cost_inr"), 8)
        r["feedback_avg"] = _f(r.get("feedback_avg"), 3) if int(r.get("feedback_n") or 0) else None
    return rows


@router.get("/cache")
async def cache_stats(request: Request, hours: int = 24) -> dict[str, Any]:
    s = st(request)
    rows = await s.ch.query("""
        SELECT any(team_name) AS team_name, team_id,
            countIf(cache IN ('hit_exact', 'hit_semantic', 'miss')) AS lookups,
            countIf(cache = 'hit_exact') AS hits_exact, countIf(cache = 'hit_semantic') AS hits_semantic
        FROM traces WHERE ts >= now64() - toIntervalHour({hours:UInt32}) AND is_shadow = 0
        GROUP BY team_id HAVING lookups > 0 ORDER BY lookups DESC""", {"hours": min(max(hours, 1), 24 * 90)})
    for r in rows:
        n = int(r["lookups"] or 0)
        r["hit_rate"] = round((int(r["hits_exact"]) + int(r["hits_semantic"])) / n, 4) if n else 0.0
    entries = await s.pool.fetchval("SELECT count(*) FROM semantic_cache WHERE expires_at > now()")
    return {"by_team": rows, "entries": int(entries or 0)}
