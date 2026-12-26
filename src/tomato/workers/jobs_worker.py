"""Background jobs: eval runs, shadow-traffic comparison and cache housekeeping.

* Evals: claims queued ``eval_runs`` (FOR UPDATE SKIP LOCKED, so several workers can share the load), replays every
  dataset item x prompt version x model through the gateway with the platform key (``X-Tomato-No-Fallback`` so the
  named model is really the one measured, cache bypassed), scores outputs and writes a comparison summary.
* Shadow: consumes ``tomato:shadow`` (consumer group). Replays the primary request against the candidate model
  (``X-Tomato-Shadow: 1``: traced but excluded from budgets/dashboards) and stores similarity + an LLM-judge verdict.
Run: ``python -m tomato.workers.jobs_worker``
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import signal
import socket
import statistics
import time
import uuid
from collections import defaultdict
from typing import Any

import asyncpg
import httpx
import numpy as np
import orjson
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from tomato.common.config import get_settings
from tomato.common.db import create_pool, migrate
from tomato.common.embeddings import Embedder
from tomato.common.pii import setup_logging
from tomato.common.redis import create_redis
from tomato.gateway.guardrails.schema import extract_json

log = logging.getLogger("tomato.jobs")
SHADOW_GROUP = "shadow-runners"


def _norm(v: Any) -> str:
    if isinstance(v, str):
        return " ".join(v.strip().lower().split())
    return orjson.dumps(v, option=orjson.OPT_SORT_KEYS).decode().lower()


def score(output: str | None, expected: Any, scorer: dict[str, Any]) -> tuple[float, bool]:
    kind = scorer.get("type", "exact")
    out = output or ""
    if kind == "contains":
        exp = expected if isinstance(expected, str) else str(expected)
        ok = _norm(exp) in _norm(out)
        return float(ok), ok
    if kind == "json_match":
        obj, err = extract_json(out)
        if err or not isinstance(obj, dict):
            return 0.0, False
        field = scorer.get("field")
        if field:
            exp = expected.get(field) if isinstance(expected, dict) else expected
            ok = _norm(obj.get(field)) == _norm(exp)
            return float(ok), ok
        if isinstance(expected, dict) and expected:
            hits = sum(1 for k, v in expected.items() if _norm(obj.get(k)) == _norm(v))
            return hits / len(expected), hits == len(expected)
        return 0.0, False
    obj, err = extract_json(out)
    ok = _norm(obj if not err and not isinstance(expected, str) else out) == _norm(expected)
    return float(ok), ok


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    vs = sorted(values)
    idx = min(len(vs) - 1, max(0, int(round(q * (len(vs) - 1)))))
    return round(vs[idx], 1)


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    cells: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for r in results:
        cells[(r["prompt_version"], r["model"])].append(r)
    out = []
    for (ver, model), rs in sorted(cells.items()):
        ok = [r for r in rs if not r.get("error")]
        lat = [float(r["latency_ms"]) for r in ok if r.get("latency_ms") is not None]
        costs = [float(r["cost_inr"] or 0) for r in rs]
        passed = sum(1 for r in rs if r["passed"])
        out.append({
            "prompt_version": ver, "model": model, "n": len(rs), "passed": passed,
            "accuracy": round(passed / len(rs), 4) if rs else 0.0, "errors": len(rs) - len(ok),
            "p50_ms": pct(lat, 0.5), "p95_ms": pct(lat, 0.95),
            "avg_latency_ms": round(statistics.fmean(lat), 1) if lat else None,
            "avg_cost_inr": round(statistics.fmean(costs), 8) if costs else 0.0, "total_cost_inr": round(sum(costs), 8),
            "tokens_in": sum(int(r.get("tokens_in") or 0) for r in rs), "tokens_out": sum(int(r.get("tokens_out") or 0) for r in rs),
        })
    best = None
    if out:
        b = max(out, key=lambda c: (c["accuracy"], -c["total_cost_inr"], -(c["p50_ms"] or 1e9)))
        best = {"prompt_version": b["prompt_version"], "model": b["model"]}
    return {"cells": out, "best": best}


class Pace:
    """Spacing between calls to one model: none until the provider rate limits us, then its own retry delay. Without it
    an eval on a free-tier model keeps running into the limit and fills the dashboard with errors."""

    MAX_GAP_S = 15.0

    def __init__(self) -> None:
        self.gap = 0.0
        self.next_at = 0.0

    async def wait(self) -> None:
        now = time.monotonic()
        start = max(now, self.next_at)
        self.next_at = start + self.gap
        await asyncio.sleep(start - now)

    def rate_limited(self, retry_after: float) -> None:
        self.gap = max(self.gap, min(retry_after * 1.1, self.MAX_GAP_S))
        self.next_at = max(self.next_at, time.monotonic() + self.gap)


class JobsWorker:
    def __init__(self, pool: asyncpg.Pool, r: Redis, embedder: Embedder):
        self.s = get_settings()
        self.pool, self.r, self.embedder = pool, r, embedder
        self.gw = httpx.AsyncClient(base_url=self.s.gateway_url, timeout=httpx.Timeout(150, connect=10),
                                    headers={"Authorization": f"Bearer {self.s.platform_api_key}"})
        self.consumer = f"{socket.gethostname()}-{os.getpid()}"
        self.stop = asyncio.Event()

    async def close(self) -> None:
        await self.gw.aclose()

    async def _call(self, body: dict[str, Any], headers: dict[str, str], attempts: int = 4, max_backoff: float = 20.0,
                    pace: Pace | None = None) -> tuple[httpx.Response | None, float, str | None]:
        """POST to the gateway, retrying provider rate limits (free tiers) with backoff."""
        err = None
        for i in range(attempts):
            if pace:
                await pace.wait()
            t0 = time.perf_counter()
            try:
                resp = await self.gw.post("/v1/chat/completions", json=body, headers=headers)
            except httpx.HTTPError as e:
                err = f"gateway unreachable: {e!r}"
                await asyncio.sleep(2 + i * 2)
                continue
            ms = (time.perf_counter() - t0) * 1000
            retry_after = float(resp.headers.get("retry-after") or 2)
            # A longer wait means a used-up daily quota or budget: fail now instead of blocking the queue for hours.
            if resp.status_code in (429, 502, 503, 504) and i < attempts - 1 and retry_after <= 60:
                err = resp.text[:300]
                if pace and resp.status_code == 429:
                    pace.rate_limited(retry_after)
                else:
                    await asyncio.sleep(min(max_backoff, 2.0 * (2 ** i)) + random.random() * 2)
                continue
            return resp, ms, None if resp.status_code == 200 else resp.text[:500]
        return None, 0.0, err

    # ---- evals ------------------------------------------------------------------------------------------
    async def recover_runs(self) -> None:
        async with self.pool.acquire() as conn, conn.transaction():
            ids = [r["id"] for r in await conn.fetch(
                "UPDATE eval_runs SET status = 'queued', progress = 0 WHERE status = 'running' RETURNING id")]
            if ids:
                await conn.execute("DELETE FROM eval_results WHERE run_id = ANY($1::uuid[])", ids)
                log.info("re-queued %d interrupted eval runs", len(ids))

    async def eval_loop(self) -> None:
        await self.recover_runs()
        while not self.stop.is_set():
            try:
                run = await self.pool.fetchrow(
                    "UPDATE eval_runs SET status = 'running', started_at = now() WHERE id = ("
                    "SELECT id FROM eval_runs WHERE status = 'queued' ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED) "
                    "RETURNING *")
                if run is None:
                    try:
                        await self.r.xread({self.s.eval_stream: "$"}, block=3000, count=1)
                    except Exception:
                        await asyncio.sleep(3)
                    continue
                await self.run_eval(run)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("eval loop error: %s", e)
                await asyncio.sleep(3)

    async def run_eval(self, run: asyncpg.Record) -> None:
        rid = run["id"]
        log.info("eval run %s started", rid)
        try:
            prompt_name = await self.pool.fetchval("SELECT name FROM prompts WHERE id = $1", run["prompt_id"])
            scorer = await self.pool.fetchval("SELECT scorer FROM datasets WHERE id = $1", run["dataset_id"]) or {}
            items = await self.pool.fetch("SELECT id, variables, expected FROM dataset_items WHERE dataset_id = $1", run["dataset_id"])
            jobs = [(it, v, m) for it in items for v in run["versions"] for m in run["models"]]
            random.shuffle(jobs)  # spread load across providers
            # At most 2 in flight per model: free-tier provider quotas are per model, and a rate-limited eval item
            # measures the quota, not the prompt.
            sems = {m: asyncio.Semaphore(2) for m in run["models"]}
            paces = {m: Pace() for m in run["models"]}
            results: list[dict[str, Any]] = []

            async def one(it: asyncpg.Record, version: int, model: str) -> None:
                async with sems[model]:
                    body = {"model": model, "messages": [],
                            "prompt": {"name": prompt_name, "version": version, "variables": it["variables"]}}
                    headers = {"X-Tomato-No-Fallback": "1", "X-Tomato-Cache": "bypass",
                               "X-Tomato-Tags": f"eval,run:{str(rid)[:8]},v{version}"}
                    resp, ms, err = await self._call(body, headers, attempts=7, max_backoff=30.0, pace=paces[model])
                    output, tin, tout, cost, served, trace = None, 0, 0, 0.0, None, None
                    if resp is not None:
                        trace = resp.headers.get("x-tomato-request-id")
                        served = resp.headers.get("x-tomato-model")
                        cost = float(resp.headers.get("x-tomato-cost-inr") or 0)
                        if resp.status_code == 200:
                            data = resp.json()
                            msg = data["choices"][0]["message"]
                            output = msg.get("content") or orjson.dumps(msg.get("tool_calls") or []).decode()
                            u = data.get("usage") or {}
                            tin, tout = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
                    sc, passed = score(output, it["expected"], scorer) if output is not None else (0.0, False)
                    row = {"item_id": it["id"], "prompt_version": version, "model": model, "output": output, "score": sc,
                           "passed": passed, "latency_ms": int(ms) if output is not None else None, "cost_inr": cost,
                           "tokens_in": tin, "tokens_out": tout, "served_by": served, "error": err, "trace_id": trace}
                    results.append(row)
                    await self.pool.execute(
                        "INSERT INTO eval_results (run_id, item_id, prompt_version, model, output, score, passed, latency_ms, "
                        "cost_inr, tokens_in, tokens_out, served_by, error, trace_id) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)",
                        rid, it["id"], version, model, output, sc, passed, row["latency_ms"], cost, tin, tout, served, err, trace)
                    await self.pool.execute("UPDATE eval_runs SET progress = progress + 1 WHERE id = $1", rid)

            await asyncio.gather(*(one(*j) for j in jobs))
            summary = summarize(results)
            await self.pool.execute("UPDATE eval_runs SET status = 'done', summary = $2, finished_at = now() WHERE id = $1",
                                    rid, summary)
            log.info("eval run %s done: best=%s", rid, summary.get("best"))
        except Exception as e:
            log.exception("eval run %s failed", rid)
            await self.pool.execute("UPDATE eval_runs SET status = 'failed', error = $2, finished_at = now() WHERE id = $1",
                                    rid, str(e)[:1000])

    # ---- shadow -----------------------------------------------------------------------------------------
    async def shadow_loop(self) -> None:
        stream = self.s.shadow_stream
        try:
            await self.r.xgroup_create(stream, SHADOW_GROUP, id="0", mkstream=True)
        except ResponseError as e:
            if "BUSYGROUP" not in str(e):
                raise
        sem = asyncio.Semaphore(3)
        while not self.stop.is_set():
            try:
                res = await self.r.xreadgroup(SHADOW_GROUP, self.consumer, {stream: ">"}, count=10, block=2000)
                for _, entries in res or []:
                    async def handle(eid: str, fields: dict[str, str]) -> None:
                        async with sem:
                            try:
                                await self.compare(orjson.loads(fields["d"]))
                            except Exception as e:
                                log.warning("shadow compare failed: %s", e)
                            await self.r.xack(stream, SHADOW_GROUP, eid)
                    await asyncio.gather(*(handle(eid, f) for eid, f in entries))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("shadow loop error: %s", e)
                await asyncio.sleep(2)

    async def compare(self, ev: dict[str, Any]) -> None:
        body = dict(ev["body"])
        body["model"] = ev["shadow_model"]
        headers = {"X-Tomato-Shadow": "1", "X-Tomato-No-Fallback": "1", "X-Tomato-Cache": "bypass",
                   "X-Tomato-Tags": f"shadow,of:{ev['request_id']}"}
        resp, ms, err = await self._call(body, headers, attempts=2)
        cand_out, cand_cost, similarity, judge = None, None, None, "n/a"
        primary_out = ev.get("primary_output") or ""
        if resp is not None and resp.status_code == 200:
            msg = resp.json()["choices"][0]["message"]
            cand_out = msg.get("content") or ""
            if msg.get("tool_calls"):
                cand_out = cand_out or orjson.dumps([{"name": t["function"]["name"], "arguments": t["function"]["arguments"]}
                                                     for t in msg["tool_calls"]]).decode()
            if not primary_out and ev.get("primary_tool_calls"):
                primary_out = orjson.dumps(ev["primary_tool_calls"]).decode()
            cand_cost = float(resp.headers.get("x-tomato-cost-inr") or 0)
            similarity = await self._similarity(primary_out, cand_out)
            judge = await self._judge(body, primary_out, cand_out, similarity)
        await self.pool.execute(
            "INSERT INTO shadow_results (route, team_id, trace_id, primary_model, candidate_model, primary_latency_ms, "
            "candidate_latency_ms, primary_cost_inr, candidate_cost_inr, similarity, judge, candidate_error) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)",
            ev.get("route") or "", uuid.UUID(ev["team_id"]) if ev.get("team_id") else None, ev.get("request_id"),
            ev.get("primary_model") or "", ev["shadow_model"], int(ev.get("primary_latency_ms") or 0),
            int(ms) if cand_out is not None else None, (ev.get("primary_cost_micro") or 0) / 1e8, cand_cost,
            similarity, judge, None if cand_out is not None else (err or "failed"))

    async def _similarity(self, a: str, b: str) -> float | None:
        if not a or not b:
            return None
        va, vb = await self.embedder.embed(a[:2000]), await self.embedder.embed(b[:2000])
        return round(float(np.dot(va, vb) / ((np.linalg.norm(va) * np.linalg.norm(vb)) or 1.0)), 4)

    async def _judge(self, body: dict[str, Any], primary: str, candidate: str, similarity: float | None) -> str:
        if similarity is not None and similarity >= 0.97:
            return "tie"
        if not self.s.shadow_judge:
            return "n/a"
        question = next((m.get("content") for m in reversed(body.get("messages") or [])
                         if m.get("role") == "user" and isinstance(m.get("content"), str)), "")
        flip = random.random() < 0.5  # randomise position to cancel the judge's position bias
        a, b = (candidate, primary) if flip else (primary, candidate)
        jb = {"model": "route:cheap", "temperature": 0, "max_tokens": 5, "messages": [
            {"role": "system", "content": "You compare two assistant answers to the same request. Reply with exactly one "
                                          "token: A, B or TIE (TIE if equally good)."},
            {"role": "user", "content": f"REQUEST:\n{question[:3000]}\n\nANSWER A:\n{a[:3000]}\n\nANSWER B:\n{b[:3000]}"}]}
        resp, _, _ = await self._call(jb, {"X-Tomato-Shadow": "1", "X-Tomato-Cache": "bypass", "X-Tomato-Tags": "shadow-judge"},
                                      attempts=2)
        if resp is None or resp.status_code != 200:
            return "n/a"
        verdict = (resp.json()["choices"][0]["message"].get("content") or "").strip().upper()
        if verdict.startswith("TIE"):
            return "tie"
        if verdict.startswith("A"):
            return "candidate" if flip else "primary"
        if verdict.startswith("B"):
            return "primary" if flip else "candidate"
        return "n/a"

    # ---- housekeeping -----------------------------------------------------------------------------------
    async def sweeper_loop(self) -> None:
        while not self.stop.is_set():
            try:
                n = await self.pool.fetchval(
                    "WITH d AS (DELETE FROM semantic_cache WHERE expires_at < now() RETURNING 1) SELECT count(*) FROM d")
                if n:
                    log.info("swept %d expired cache entries", n)
            except Exception as e:
                log.warning("cache sweep failed: %s", e)
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=600)
            except TimeoutError:
                pass

    async def run(self) -> None:
        log.info("jobs worker %s started (gateway %s)", self.consumer, self.s.gateway_url)
        await asyncio.gather(self.eval_loop(), self.shadow_loop(), self.sweeper_loop())


async def main() -> None:
    s = get_settings()
    setup_logging(s.log_level)
    pool = await create_pool(min_size=1, max_size=6)
    await migrate(pool)
    r = create_redis(max_connections=20)
    emb = Embedder()
    await emb.start()
    w = JobsWorker(pool, r, emb)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, w.stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        await w.run()
    finally:
        await w.close()
        await emb.close()
        await r.aclose()
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
