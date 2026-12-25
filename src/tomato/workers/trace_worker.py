"""Trace worker: Redis Streams (consumer group) -> ClickHouse ``traces``/``feedback`` + Postgres ``usage_daily``.

Delivery is at-least-once (XREADGROUP, XACK after both sinks commit, XAUTOCLAIM for entries a dead consumer left
pending). Duplicates are neutralised on both sinks:
  * ClickHouse: ``insert_deduplication_token`` = hash of the stream entry ids in the batch
  * Postgres usage rollup: a ``trace_batches`` ledger row is inserted in the same transaction as the usage upsert
Run: ``python -m tomato.workers.trace_worker``
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import signal
import socket
import uuid
from collections import defaultdict
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import asyncpg
import orjson
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from tomato.common.clickhouse import ClickHouse
from tomato.common.config import ROOT, get_settings
from tomato.common.db import create_pool, migrate
from tomato.common.pii import redact_text, setup_logging
from tomato.common.redis import create_redis

log = logging.getLogger("tomato.trace_worker")
IST = timezone(timedelta(hours=5, minutes=30))
GROUP = "trace-writers"
BATCH = 1000


def ch_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def _s(v: Any, limit: int = 4000) -> str:
    if v is None:
        return ""
    return (v if isinstance(v, str) else str(v))[:limit]


def _j(v: Any) -> str:
    return orjson.dumps(v if v is not None else []).decode()


def trace_row(ev: dict[str, Any]) -> dict[str, Any]:
    attempts = ev.get("attempts") or []
    pii = ev.get("pii_counts") or {}
    return {
        "request_id": _s(ev.get("request_id")), "ts": ch_ts(float(ev.get("ts") or 0)),
        "team_id": _s(ev.get("team_id")), "team_name": _s(ev.get("team_name")),
        "key_id": _s(ev.get("key_id")), "key_prefix": _s(ev.get("key_prefix")),
        "route": _s(ev.get("route")), "strategy": _s(ev.get("strategy")),
        "requested_model": _s(ev.get("requested_model")), "primary_model": _s(ev.get("primary_model")),
        "model": _s(ev.get("model")), "provider": _s(ev.get("provider")),
        "status": _s(ev.get("status")), "http_status": int(ev.get("http_status") or 0),
        "error_code": _s(ev.get("error_code")),
        # defence in depth: the gateway already redacts, the worker redacts free text again before storage
        "error_message": redact_text(_s(ev.get("error_message"))),
        "stream": int(bool(ev.get("stream"))), "cache": _s(ev.get("cache")), "cache_reason": _s(ev.get("cache_reason")),
        "cache_similarity": ev.get("cache_similarity"), "cached_tokens": int(ev.get("cached_tokens") or 0),
        "fallback": int(bool(ev.get("fallback"))), "attempts": _j(attempts),
        "attempt_count": sum(1 for a in attempts if a.get("outcome") != "skipped"),
        "tokens_in": int(ev.get("tokens_in") or 0), "tokens_out": int(ev.get("tokens_out") or 0),
        "cost_micro": int(ev.get("cost_micro") or 0), "latency_ms": float(ev.get("latency_ms") or 0),
        "ttft_ms": ev.get("ttft_ms"), "provider_ms": float(ev.get("provider_ms") or 0),
        "overhead_ms": ev.get("overhead_ms"), "pii_counts": _j(pii or {}), "pii_total": sum(pii.values()) if pii else 0,
        "blocked_reason": _s(ev.get("blocked_reason")), "prompt_ref": _s(ev.get("prompt_ref")),
        "ab_variant": _s(ev.get("ab_variant")), "schema_status": _s(ev.get("schema")),
        "schema_errors": _j(ev.get("schema_errors")), "tool_errors": _j(ev.get("tool_errors")),
        "session_id": _s(ev.get("session_id")), "tags": [str(t) for t in ev.get("tags") or []],
        "input_preview": redact_text(_s(ev.get("input_preview"), 500)),
        "output_preview": redact_text(_s(ev.get("output_preview"), 1000)),
        "tool_calls": _j(ev.get("tool_calls")), "finish_reason": _s(ev.get("finish_reason")),
        "is_shadow": int(bool(ev.get("is_shadow"))), "usage_estimated": int(bool(ev.get("usage_estimated"))),
        "chaos": _s(ev.get("chaos"), 200), "spans": _j(ev.get("spans") or {}),
    }


def feedback_row(ev: dict[str, Any]) -> dict[str, Any]:
    return {"request_id": _s(ev.get("request_id")), "team_id": _s(ev.get("team_id")), "ts": ch_ts(float(ev.get("ts") or 0)),
            "score": float(ev.get("score") or 0), "label": _s(ev.get("label")), "comment": redact_text(_s(ev.get("comment")))}


def usage_rollup(events: list[dict[str, Any]]) -> dict[tuple[str, Any, str], list[int]]:
    agg: dict[tuple[str, Any, str], list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for ev in events:
        if not ev.get("team_id") or ev.get("is_shadow"):
            continue
        tin, tout, cost = int(ev.get("tokens_in") or 0), int(ev.get("tokens_out") or 0), int(ev.get("cost_micro") or 0)
        if ev.get("status") != "ok" and not (tin or tout or cost):
            continue
        day = datetime.fromtimestamp(float(ev.get("ts") or 0), IST).date()
        a = agg[(ev["team_id"], day, ev.get("model") or "-")]
        a[0] += 1
        a[1] += tin
        a[2] += tout
        a[3] += cost
    return agg


async def ensure_clickhouse(ch: ClickHouse) -> None:
    for _ in range(60):
        if await ch.ping():
            break
        log.info("waiting for clickhouse...")
        await asyncio.sleep(2)
    await ch.client.post("/", content=f"CREATE DATABASE IF NOT EXISTS {ch.db}".encode())
    for f in sorted((Path(ROOT) / "migrations" / "clickhouse").glob("*.sql")):
        for stmt in f.read_text(encoding="utf-8").split(";"):
            if stmt.strip():
                await ch.command(stmt)


class TraceWorker:
    def __init__(self, r: Redis, ch: ClickHouse, pool: asyncpg.Pool):
        self.s = get_settings()
        self.r, self.ch, self.pool = r, ch, pool
        self.consumer = f"{socket.gethostname()}-{os.getpid()}"
        self.streams = {self.s.trace_stream: "traces", self.s.feedback_stream: "feedback"}
        self.stop = asyncio.Event()
        self.written = 0

    async def setup(self) -> None:
        for stream in self.streams:
            try:
                await self.r.xgroup_create(stream, GROUP, id="0", mkstream=True)
            except ResponseError as e:
                if "BUSYGROUP" not in str(e):
                    raise

    async def _claim_stale(self) -> list[tuple[str, list]]:
        out = []
        for stream in self.streams:
            try:
                res = await self.r.xautoclaim(stream, GROUP, self.consumer, min_idle_time=60_000, start_id="0-0", count=BATCH)
                entries = res[1] if res else []
                if entries:
                    out.append((stream, entries))
            except ResponseError:
                pass
        return out

    async def process(self, stream: str, entries: list[tuple[str, dict[str, str]]]) -> None:
        ids = [eid for eid, _ in entries]
        events = []
        for _, fields in entries:
            try:
                events.append(orjson.loads(fields.get("d") or "{}"))
            except orjson.JSONDecodeError:
                log.warning("dropping malformed trace entry")
        token = hashlib.sha256((stream + "|" + ",".join(ids)).encode()).hexdigest()
        kind = self.streams[stream]
        if kind == "traces":
            rows = [trace_row(e) for e in events if e.get("request_id")]
            await self._insert("traces", rows, token)
            await self._rollup(events, token)
        else:
            await self._insert("feedback", [feedback_row(e) for e in events], token)
        await self.r.xack(stream, GROUP, *ids)
        self.written += len(events)

    async def _insert(self, table: str, rows: list[dict[str, Any]], token: str) -> None:
        if not rows:
            return
        body = b"\n".join(orjson.dumps(r) for r in rows)
        resp = await self.ch.client.post("/", params={
            "database": self.ch.db, "query": f"INSERT INTO {table} FORMAT JSONEachRow",
            "input_format_skip_unknown_fields": 1, "date_time_input_format": "best_effort",
            "insert_deduplication_token": token,
        }, content=body)
        if resp.status_code != 200:
            raise RuntimeError(f"clickhouse insert failed {resp.status_code}: {resp.text[:300]}")

    async def _rollup(self, events: list[dict[str, Any]], token: str) -> None:
        agg = usage_rollup(events)
        key_ids = list({e["key_id"] for e in events if e.get("key_id")})
        async with self.pool.acquire() as conn, conn.transaction():
            fresh = await conn.fetchval("INSERT INTO trace_batches(token) VALUES ($1) ON CONFLICT DO NOTHING RETURNING 1", token)
            if not fresh:
                return
            if agg:
                await conn.executemany(
                    "INSERT INTO usage_daily (team_id, day, model, requests, tokens_in, tokens_out, cost_micro) "
                    "VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (team_id, day, model) DO UPDATE SET "
                    "requests = usage_daily.requests + EXCLUDED.requests, tokens_in = usage_daily.tokens_in + EXCLUDED.tokens_in, "
                    "tokens_out = usage_daily.tokens_out + EXCLUDED.tokens_out, cost_micro = usage_daily.cost_micro + EXCLUDED.cost_micro",
                    [(uuid.UUID(t), d, m, *v) for (t, d, m), v in agg.items()],
                )
            if key_ids:
                await conn.execute("UPDATE api_keys SET last_used_at = now() WHERE id = ANY($1::uuid[])",
                                   [uuid.UUID(k) for k in key_ids])

    async def run(self) -> None:
        await self.setup()
        log.info("trace worker %s consuming %s", self.consumer, list(self.streams))
        last_claim = 0.0
        last_gc = 0.0
        loop = asyncio.get_running_loop()
        while not self.stop.is_set():
            try:
                batches: list[tuple[str, list]] = []
                if loop.time() - last_claim > 30:
                    batches += await self._claim_stale()
                    last_claim = loop.time()
                res = await self.r.xreadgroup(GROUP, self.consumer, {s: ">" for s in self.streams}, count=BATCH, block=1000)
                batches += [(s, e) for s, e in (res or []) if e]
                for stream, entries in batches:
                    await self.process(stream, entries)
                if loop.time() - last_gc > 3600:
                    await self.pool.execute("DELETE FROM trace_batches WHERE at < now() - interval '2 days'")
                    last_gc = loop.time()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("trace batch failed, will retry (entries stay pending): %s", e)
                await asyncio.sleep(2)


async def main() -> None:
    s = get_settings()
    setup_logging(s.log_level)
    pool = await create_pool(min_size=1, max_size=4)
    await migrate(pool)
    r = create_redis(max_connections=10)
    ch = ClickHouse()
    await ensure_clickhouse(ch)
    w = TraceWorker(r, ch, pool)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, w.stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        await w.run()
    finally:
        await ch.close()
        await r.aclose()
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
