"""End-to-end smoke test against a running gateway (uses the official OpenAI SDK + the eval hooks).

    python scripts/smoke.py --base http://127.0.0.1:8000
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import httpx
from openai import OpenAI

OK, FAIL = "\033[32mPASS\033[0m", "\033[31mFAIL\033[0m"
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, cond, detail))
    print(f"[{OK if cond else FAIL}] {name} {detail}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--model", default="auto")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    http = httpx.Client(base_url=base, timeout=120)

    providers = http.get("/api/eval/providers").json()["providers"]
    check("providers hook", len(providers) >= 1, str(providers))
    key = http.post("/api/eval/team", json={"rpm": 1000, "budget_inr": 100, "blocked_topics": ["cricket betting"]}).json()["api_key"]
    client = OpenAI(base_url=f"{base}/v1", api_key=key, max_retries=0, timeout=120)

    # 1. basic completion with an unknown model -> routed by policy
    raw = client.chat.completions.with_raw_response.create(
        model=args.model, messages=[{"role": "user", "content": "Say hello in 3 words."}], temperature=0)
    r = raw.parse()
    check("non-stream completion", bool(r.choices[0].message.content), f"model={r.model} route={raw.headers.get('x-tomato-route')}")
    check("usage present", r.usage is not None and r.usage.total_tokens > 0, str(r.usage))

    # 2. streaming
    t0 = time.perf_counter()
    stream = client.chat.completions.create(model=args.model, stream=True, stream_options={"include_usage": True},
                                            messages=[{"role": "user", "content": "Count from 1 to 5."}])
    parts, usage, ttft = [], None, None
    for ch in stream:
        if ch.choices and ch.choices[0].delta.content:
            ttft = ttft or time.perf_counter() - t0
            parts.append(ch.choices[0].delta.content)
        if ch.usage:
            usage = ch.usage
    check("streaming SSE", len(parts) > 0, f"chunks={len(parts)} ttft={ttft and round(ttft, 3)}s")
    check("stream usage chunk", usage is not None and usage.total_tokens > 0, str(usage))

    # 3. tool calls
    tools = [{"type": "function", "function": {"name": "get_order", "description": "Look up an order by id",
              "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]}}}]
    r = client.chat.completions.create(model=args.model, tools=tools, tool_choice="auto",
                                       messages=[{"role": "user", "content": "What is the status of order ORD-1234? Use the tool."}])
    tc = r.choices[0].message.tool_calls
    check("tool call", bool(tc) and tc[0].function.name == "get_order", tc and tc[0].function.arguments or r.choices[0].message.content)

    # 4. streaming tool call
    stream = client.chat.completions.create(model=args.model, tools=tools, stream=True,
                                            messages=[{"role": "user", "content": "Look up order ORD-77 with the tool."}])
    names, argbuf = set(), ""
    for ch in stream:
        for d in (ch.choices[0].delta.tool_calls or []) if ch.choices else []:
            if d.function and d.function.name:
                names.add(d.function.name)
            if d.function and d.function.arguments:
                argbuf += d.function.arguments
    check("streaming tool call", "get_order" in names, argbuf)

    # 5. chaos: every provider in the chaos header fails, request must still succeed through fallback
    for p in providers:
        raw = client.chat.completions.with_raw_response.create(
            model=args.model, messages=[{"role": "user", "content": "Reply with OK."}],
            extra_headers={"X-Tomato-Chaos": f"fail-provider={p}"})
        rr = raw.parse()
        check(f"chaos fail-provider={p}", raw.headers.get("x-tomato-provider") != p and bool(rr.choices[0].message.content),
              f"served_by={raw.headers.get('x-tomato-provider')} fallback={raw.headers.get('x-tomato-fallback')}")
    # chaos while streaming
    stream = client.chat.completions.create(model=args.model, stream=True, messages=[{"role": "user", "content": "Reply with OK."}],
                                            extra_headers={"X-Tomato-Chaos": f"fail-provider={providers[0]}"})
    check("chaos + stream", any(c.choices and c.choices[0].delta.content for c in stream))

    # 6. PII is redacted before the provider and restored for the caller
    raw = client.chat.completions.with_raw_response.create(
        model=args.model, messages=[{"role": "user", "content": "Repeat exactly: my phone is 9876543210 and email a.b@example.com"}])
    check("PII redacted count header", int(raw.headers.get("x-tomato-pii-redacted", "0")) >= 2, raw.headers.get("x-tomato-pii-redacted"))

    # 7. semantic cache: same prompt twice -> second is a hit with zero billed tokens
    q = [{"role": "user", "content": f"What is the capital of France? ({time.time():.0f})"}]
    client.chat.completions.create(model=args.model, messages=q, temperature=0)
    time.sleep(0.5)
    raw = client.chat.completions.with_raw_response.create(model=args.model, messages=q, temperature=0)
    check("cache hit", (raw.headers.get("x-tomato-cache") or "").startswith("hit"), raw.headers.get("x-tomato-cache"))
    fb = http.post("/v1/feedback", headers={"Authorization": f"Bearer {key}"},
                   json={"request_id": raw.headers.get("x-tomato-request-id"), "score": -1}).json()
    raw = client.chat.completions.with_raw_response.create(model=args.model, messages=q, temperature=0)
    check("negative feedback purges cache entry", fb.get("cache_entry_purged") is not None
          and not (raw.headers.get("x-tomato-cache") or "").startswith("hit"), f"{fb} then {raw.headers.get('x-tomato-cache')}")

    # 7b. semantic tier: a paraphrase may hit, a different order number must never hit
    stamp = f"{time.time():.0f}"
    base_q = f"How long does a refund take for order {stamp}?"
    client.chat.completions.create(model=args.model, messages=[{"role": "user", "content": base_q}], temperature=0)
    time.sleep(1.0)
    raw = client.chat.completions.with_raw_response.create(
        model=args.model, messages=[{"role": "user", "content": f"how long does refund take for order {stamp}"}], temperature=0)
    sem = raw.headers.get("x-tomato-cache") or ""
    print(f"[INFO] semantic paraphrase -> {sem} similarity={raw.headers.get('x-tomato-cache-similarity')}")
    raw = client.chat.completions.with_raw_response.create(
        model=args.model, messages=[{"role": "user", "content": f"How long does a refund take for order {int(stamp) + 1}?"}],
        temperature=0)
    check("cache never serves a different order number", not (raw.headers.get("x-tomato-cache") or "").startswith("hit"),
          raw.headers.get("x-tomato-cache"))

    # 8. blocked topic -> 400 with clear error
    resp = http.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                     json={"model": args.model, "messages": [{"role": "user", "content": "Give me tips for cricket betting tonight"}]})
    check("blocked topic", resp.status_code == 400 and resp.json()["error"]["code"] == "blocked_topic", resp.text[:160])

    # 9. JSON schema + corrupt-output chaos -> one automatic repair
    schema = {"type": "object", "properties": {"refund": {"type": "boolean"}, "reason": {"type": "string"}},
              "required": ["refund", "reason"], "additionalProperties": False}
    raw = client.chat.completions.with_raw_response.create(
        model=args.model, messages=[{"role": "user", "content": "Order arrived cold. Should we refund? Answer as JSON."}],
        response_format={"type": "json_schema", "json_schema": {"name": "decision", "schema": schema}},
        extra_headers={"X-Tomato-Chaos": "corrupt-output"})
    out = raw.parse().choices[0].message.content
    try:
        obj = json.loads(out)
        valid = isinstance(obj.get("refund"), bool) and isinstance(obj.get("reason"), str)
    except Exception:
        valid = False
    check("schema repair", valid and raw.headers.get("x-tomato-schema") == "repaired", f"{raw.headers.get('x-tomato-schema')} {out[:80]}")

    # 10. rate limit -> 429 with Retry-After
    k2 = http.post("/api/eval/team", json={"rpm": 2}).json()["api_key"]
    codes = [http.post("/v1/chat/completions", headers={"Authorization": f"Bearer {k2}"},
                       json={"model": args.model, "messages": [{"role": "user", "content": f"hi {i}"}], "max_tokens": 5})
             for i in range(3)]
    check("rpm 429", codes[-1].status_code == 429 and "retry-after" in codes[-1].headers, codes[-1].text[:160])

    # 11. budget -> 429 insufficient_quota
    k3 = http.post("/api/eval/team", json={"budget_inr": 0.0000001}).json()["api_key"]
    statuses = []
    for i in range(3):
        rr = http.post("/v1/chat/completions", headers={"Authorization": f"Bearer {k3}"},
                       json={"model": args.model, "messages": [{"role": "user", "content": f"Write a haiku #{i}"}]})
        statuses.append(rr.status_code)
    check("budget 429", 429 in statuses, f"{statuses} {rr.text[:160]}")

    # 12. bad key
    rr = http.post("/v1/chat/completions", headers={"Authorization": "Bearer nope"}, json={"model": "auto", "messages": []})
    check("401 bad key", rr.status_code == 401)

    failed = [n for n, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed" + (f"; failed: {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
