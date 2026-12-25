"""Deterministic in-process mock provider for offline tests and load tests.

Behaviour hooks (in the last user message): ``MOCK_FAIL`` -> 503, ``MOCK_SLOW`` -> exceeds timeouts,
``MOCK_INVALID_JSON`` -> invalid JSON on the first attempt (exercises schema repair).
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import orjson

from tomato.common.catalog import ModelSpec, ProviderSpec
from tomato.common.config import get_settings
from tomato.gateway.providers.base import Provider, ProviderError

WORDS = ("Tomato platform mock answer: your request was processed successfully and here is a helpful, "
         "concise reply that keeps going for a while so streaming has something to send token by token").split()


def instance_from_schema(schema: dict[str, Any] | None, depth: int = 0) -> Any:
    if not isinstance(schema, dict) or depth > 8:
        return None
    if "const" in schema:
        return schema["const"]
    if schema.get("enum"):
        return schema["enum"][0]
    for k in ("anyOf", "oneOf", "allOf"):
        if schema.get(k):
            return instance_from_schema(schema[k][0], depth + 1)
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), t[0])
    if t == "object" or "properties" in schema:
        return {k: instance_from_schema(v, depth + 1) for k, v in (schema.get("properties") or {}).items()}
    if t == "array":
        n = max(1, int(schema.get("minItems", 1)))
        return [instance_from_schema(schema.get("items") or {"type": "string"}, depth + 1) for _ in range(n)]
    if t == "integer":
        return int(schema.get("minimum", 1))
    if t == "number":
        return float(schema.get("minimum", 1.0))
    if t == "boolean":
        return True
    if t == "null":
        return None
    return "mock"


def _approx_tokens(messages: list[dict[str, Any]]) -> int:
    n = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            n += len(c)
        elif isinstance(c, list):
            n += sum(len(p.get("text", "")) for p in c if isinstance(p, dict))
        for tc in m.get("tool_calls") or []:
            n += len((tc.get("function") or {}).get("arguments") or "")
    return max(1, n // 4) + 3 * len(messages)


class MockProvider(Provider):
    type = "mock"

    def __init__(self, spec: ProviderSpec):
        self.name = spec.name
        s = get_settings()
        self.ttft = s.mock_ttft_ms / 1000
        self.token_delay = s.mock_token_ms / 1000
        self.n_tokens = s.mock_tokens

    def _plan(self, body: dict[str, Any]) -> tuple[str | None, list[dict[str, Any]] | None]:
        msgs = body.get("messages") or []
        last = msgs[-1] if msgs else {}
        last_user = next((m for m in reversed(msgs) if m.get("role") == "user"), {})
        text = last_user.get("content") if isinstance(last_user.get("content"), str) else ""
        rf = body.get("response_format") or {}
        if rf.get("type") == "json_schema":
            if "MOCK_INVALID_JSON" in text and last.get("role") == "user" and not any(m.get("role") == "assistant" for m in msgs[-3:]):
                return "Sure! Here is the answer: {not valid json", None
            schema = (rf.get("json_schema") or {}).get("schema")
            return orjson.dumps(instance_from_schema(schema)).decode(), None
        if rf.get("type") == "json_object":
            return orjson.dumps({"answer": "mock"}).decode(), None
        tools = body.get("tools") or []
        if tools and last.get("role") == "user" and body.get("tool_choice") != "none":
            tool = tools[0]
            tc = body.get("tool_choice")
            if isinstance(tc, dict) and tc.get("function"):
                tool = next((t for t in tools if t["function"]["name"] == tc["function"]["name"]), tool)
            fn = tool["function"]
            args = instance_from_schema(fn.get("parameters") or {"type": "object"}) or {}
            return None, [{"id": f"call_{uuid.uuid4().hex[:24]}", "type": "function",
                           "function": {"name": fn["name"], "arguments": orjson.dumps(args).decode()}}]
        if last.get("role") == "tool":
            return f"Based on the tool result: {str(last.get('content'))[:120]}", None
        max_toks = int(body.get("max_tokens") or body.get("max_completion_tokens") or self.n_tokens)
        n = min(self.n_tokens, max_toks)
        return " ".join(WORDS[i % len(WORDS)] for i in range(n)), None

    def _check_failures(self, model: ModelSpec, body: dict[str, Any]) -> str:
        msgs = body.get("messages") or []
        text = next((m.get("content") for m in reversed(msgs) if m.get("role") == "user" and isinstance(m.get("content"), str)), "")
        if "MOCK_FAIL" in text:
            raise ProviderError(self.name, model.id, "http", "mock upstream failure", 503)
        return text

    async def chat(self, model: ModelSpec, body: dict[str, Any], timeout: float) -> dict[str, Any]:
        text = self._check_failures(model, body)
        delay = self.ttft + self.token_delay * 5
        if "MOCK_SLOW" in text:
            delay = timeout + 1
        if delay > timeout:
            await asyncio.sleep(timeout)
            raise ProviderError(self.name, model.id, "timeout", f"no response within {timeout:.1f}s")
        await asyncio.sleep(delay)
        content, tool_calls = self._plan(body)
        msg: dict[str, Any] = {"role": "assistant", "content": content}
        if tool_calls:
            msg["tool_calls"] = tool_calls
        p = _approx_tokens(body.get("messages") or [])
        c = max(1, len((content or "").split())) if content else 12
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex}", "object": "chat.completion", "created": int(time.time()),
            "model": model.upstream,
            "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if tool_calls else "stop"}],
            "usage": {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c},
        }

    async def stream(self, model: ModelSpec, body: dict[str, Any], ttft_timeout: float, idle_timeout: float) -> AsyncIterator[dict[str, Any]]:
        text = self._check_failures(model, body)
        if "MOCK_SLOW" in text:
            await asyncio.sleep(ttft_timeout)
            raise ProviderError(self.name, model.id, "timeout", f"first token not received within {ttft_timeout:.1f}s")
        content, tool_calls = self._plan(body)
        cid = f"chatcmpl-{uuid.uuid4().hex}"
        created = int(time.time())

        def chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
            return {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model.upstream,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

        await asyncio.sleep(self.ttft)
        yield chunk({"role": "assistant", "content": ""})
        n_out = 0
        if tool_calls:
            for i, tc in enumerate(tool_calls):
                args = tc["function"]["arguments"]
                yield chunk({"tool_calls": [{"index": i, "id": tc["id"], "type": "function",
                                             "function": {"name": tc["function"]["name"], "arguments": ""}}]})
                for j in range(0, len(args), 12):
                    await asyncio.sleep(self.token_delay)
                    yield chunk({"tool_calls": [{"index": i, "function": {"arguments": args[j:j + 12]}}]})
                    n_out += 1
            yield chunk({}, "tool_calls")
        else:
            parts = (content or "").split(" ")
            for i, w in enumerate(parts):
                if i:
                    await asyncio.sleep(self.token_delay)
                yield chunk({"content": w if i == 0 else " " + w})
                n_out += 1
            yield chunk({}, "stop")
        p = _approx_tokens(body.get("messages") or [])
        yield {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model.upstream, "choices": [],
               "usage": {"prompt_tokens": p, "completion_tokens": n_out, "total_tokens": p + n_out}}
