"""Load test: N concurrent SSE streams through the gateway (OpenAI-compatible), mock providers upstream.

    python loadtest/sse_load.py --base http://127.0.0.1:8010 --concurrency 50 --requests 1000

Client side: TTFT / total latency / errors. Server side: the gateway's own overhead per request (time to first
byte minus time spent waiting on the provider), read back from the trace store for this run's tag.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time
import uuid
from pathlib import Path

import httpx

MODEL = "auto"


def pct(xs: list[float], q: float) -> float:
    if not xs:
        return float("nan")
    s = sorted(xs)
    return round(s[min(len(s) - 1, int(q * (len(s) - 1) + 0.5))], 2)


async def one(client: httpx.AsyncClient, key: str, tag: str, i: int, cache: bool, out: dict) -> None:
    body = {"model": MODEL, "stream": True, "stream_options": {"include_usage": True},
            "messages": [{"role": "user", "content": f"Load test question #{i % 200 if cache else i}: summarise Tomato's refund policy."}]}
    headers = {"Authorization": f"Bearer {key}", "X-Tomato-Tags": tag}
    if not cache:
        headers["X-Tomato-Cache"] = "bypass"
    t0 = time.perf_counter()
    ttft = None
    chunks = 0
    try:
        async with client.stream("POST", "/v1/chat/completions", json=body, headers=headers) as r:
            if r.status_code != 200:
                await r.aread()
                out["errors"].append(r.status_code)
                return
            async for line in r.aiter_lines():
                if line.startswith("data: ") and line != "data: [DONE]":
                    if ttft is None and '"content"' in line:
                        ttft = time.perf_counter() - t0
                    chunks += 1
        out["ttft"].append(ttft * 1000 if ttft else float("nan"))
        out["total"].append((time.perf_counter() - t0) * 1000)
        out["chunks"].append(chunks)
    except Exception as e:  # noqa: BLE001
        out["errors"].append(type(e).__name__)


async def run(args: argparse.Namespace) -> dict:
    tag = f"loadtest-{uuid.uuid4().hex[:8]}"
    limits = httpx.Limits(max_connections=args.concurrency * 2, max_keepalive_connections=args.concurrency * 2)
    async with httpx.AsyncClient(base_url=args.base, timeout=120, limits=limits) as client:
        key = (await client.post("/api/eval/team", json={"rpm": 1_000_000})).json()["api_key"]
        out: dict = {"ttft": [], "total": [], "chunks": [], "errors": []}
        sem = asyncio.Semaphore(args.concurrency)
        peak = {"now": 0, "max": 0}

        async def guarded(i: int) -> None:
            async with sem:
                peak["now"] += 1
                peak["max"] = max(peak["max"], peak["now"])
                try:
                    await one(client, key, tag, i, args.cache, out)
                finally:
                    peak["now"] -= 1

        # warm-up (connections, embedding model, JIT paths) - not measured
        await asyncio.gather(*(one(client, key, "warmup", -i - 1, False, {"ttft": [], "total": [], "chunks": [], "errors": []})
                               for i in range(min(10, args.concurrency))))
        t0 = time.perf_counter()
        await asyncio.gather(*(guarded(i) for i in range(args.requests)))
        wall = time.perf_counter() - t0

    await asyncio.sleep(4)  # let the async trace pipeline flush into ClickHouse
    server = await server_overhead(tag)
    ok = len(out["total"])
    return {
        "tag": tag, "concurrency": args.concurrency, "peak_in_flight": peak["max"], "requests": args.requests,
        "ok": ok, "errors": len(out["errors"]), "error_codes": sorted(set(map(str, out["errors"]))),
        "wall_s": round(wall, 2), "throughput_rps": round(ok / wall, 1),
        "client_ttft_ms": {"p50": pct(out["ttft"], 0.5), "p95": pct(out["ttft"], 0.95), "p99": pct(out["ttft"], 0.99)},
        "client_total_ms": {"p50": pct(out["total"], 0.5), "p95": pct(out["total"], 0.95)},
        "avg_chunks": round(statistics.fmean(out["chunks"]), 1) if out["chunks"] else 0,
        "gateway_overhead_ms": server,
        "cache": "on" if args.cache else "bypass", "model": MODEL,
    }


async def server_overhead(tag: str) -> dict:
    url = os.environ.get("CLICKHOUSE_URL", "http://127.0.0.1:8123")
    auth = (os.environ.get("CLICKHOUSE_USER", "tomato"), os.environ.get("CLICKHOUSE_PASSWORD", "tomato"))
    q = ("SELECT count() n, quantile(0.5)(overhead_ms) p50, quantile(0.95)(overhead_ms) p95, quantile(0.99)(overhead_ms) p99, "
         "max(overhead_ms) max, quantile(0.5)(ttft_ms - overhead_ms) provider_ttft_p50 "
         f"FROM traces WHERE has(tags, '{tag}') AND status = 'ok' FORMAT JSON")
    try:
        async with httpx.AsyncClient(timeout=30, auth=auth) as c:
            r = await c.post(url, params={"database": "tomato"}, content=q)
            d = r.json()["data"][0]
            return {k: (round(float(v), 2) if k != "n" else int(v)) for k, v in d.items()}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--concurrency", type=int, default=50)
    ap.add_argument("--requests", type=int, default=1000)
    ap.add_argument("--cache", action="store_true", help="allow cache hits (200 distinct prompts, repeated)")
    ap.add_argument("--model", default="auto")
    args = ap.parse_args()
    global MODEL
    MODEL = args.model
    res = asyncio.run(run(args))
    print(json.dumps(res, indent=2))
    d = Path(__file__).parent / "results"
    d.mkdir(exist_ok=True)
    (d / f"{res['tag']}.json").write_text(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
