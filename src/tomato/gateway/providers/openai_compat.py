"""Any provider exposing an OpenAI-compatible /chat/completions (Groq, Gemini's OpenAI endpoint, Ollama, vLLM...)."""
from __future__ import annotations

import asyncio
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator
from typing import Any

import httpx
import orjson

from tomato.common.catalog import ModelSpec, ProviderSpec
from tomato.common.config import get_settings
from tomato.gateway.providers.base import Provider, ProviderError

COMMON_FIELDS = {
    "messages", "temperature", "top_p", "max_tokens", "max_completion_tokens", "stop", "tools", "tool_choice",
    "response_format", "seed", "frequency_penalty", "presence_penalty", "stream", "stream_options", "n", "user",
    "parallel_tool_calls", "logprobs", "top_logprobs", "reasoning_effort",
}
DROP_FIELDS = {
    "groq": {"logprobs", "top_logprobs", "n"},
    "gemini": {"parallel_tool_calls", "logprobs", "top_logprobs", "user", "seed", "max_completion_tokens"},
    "ollama": {"parallel_tool_calls", "logprobs", "top_logprobs", "n", "user", "reasoning_effort"},
}

# Gemini thought signatures seen in responses, keyed by tool_call id (bounded LRU, per process).
_SIGNATURES: OrderedDict[str, Any] = OrderedDict()
_SIGNATURES_MAX = 20_000
SKIP_SIGNATURE = {"google": {"thought_signature": "skip_thought_signature_validator"}}


def _remember_signature(tc: dict[str, Any]) -> None:
    ec = tc.get("extra_content")
    if ec and tc.get("id"):
        _SIGNATURES[tc["id"]] = ec
        _SIGNATURES.move_to_end(tc["id"])
        while len(_SIGNATURES) > _SIGNATURES_MAX:
            _SIGNATURES.popitem(last=False)


def _retry_after(h: httpx.Headers) -> float | None:
    v = h.get("retry-after")
    if not v:
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _error_message(raw: bytes) -> str:
    try:
        j = orjson.loads(raw)
        if isinstance(j, list) and j:
            j = j[0]
        e = j.get("error", j) if isinstance(j, dict) else j
        if isinstance(e, dict):
            return str(e.get("message") or e)[:500]
        return str(e)[:500]
    except Exception:
        return raw[:500].decode("utf-8", "replace")


class OpenAICompatProvider(Provider):
    type = "openai_compat"

    def __init__(self, spec: ProviderSpec):
        s = get_settings()
        self.name = spec.name
        self.spec = spec
        headers = {"Content-Type": "application/json"}
        if spec.api_key:
            headers["Authorization"] = f"Bearer {spec.api_key}"
        self.client = httpx.AsyncClient(
            base_url=spec.base_url.rstrip("/"),
            headers=headers,
            timeout=httpx.Timeout(s.attempt_timeout_s, connect=s.connect_timeout_s),
            limits=httpx.Limits(max_connections=400, max_keepalive_connections=100, keepalive_expiry=30),
        )
        self.drop = DROP_FIELDS.get(spec.name, set())
        self.gemini = "generativelanguage.googleapis.com" in spec.base_url

    async def close(self) -> None:
        await self.client.aclose()

    @staticmethod
    def _gemini_signatures(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Gemini 3 rejects multi-turn tool use unless each prior functionCall carries its ``thought_signature``.
        OpenAI-SDK clients drop the field, and histories produced by another provider (after a fallback) never had
        one. Re-attach the signature we saw, or Google's documented skip value for foreign/unknown calls."""
        out = []
        for m in messages:
            if m.get("role") == "assistant" and m.get("tool_calls"):
                calls = []
                for tc in m["tool_calls"]:
                    if not (tc.get("extra_content") or {}).get("google", {}).get("thought_signature"):
                        tc = {**tc, "extra_content": _SIGNATURES.get(tc.get("id") or "") or SKIP_SIGNATURE}
                    calls.append(tc)
                m = {**m, "tool_calls": calls}
            out.append(m)
        return out

    def build_payload(self, model: ModelSpec, body: dict[str, Any], stream: bool) -> dict[str, Any]:
        p = {k: v for k, v in body.items() if k in COMMON_FIELDS and k not in self.drop and v is not None}
        for k, v in model.extra_body.items():
            if k not in self.drop:
                p.setdefault(k, v)
        p["model"] = model.upstream
        p["messages"] = [self._clean_message(m) for m in body["messages"]]
        if self.gemini:
            p["messages"] = self._gemini_signatures(p["messages"])
        if "max_completion_tokens" in body and "max_completion_tokens" in self.drop and "max_tokens" not in p:
            p["max_tokens"] = body["max_completion_tokens"]
        if stream:
            p["stream"] = True
            p["stream_options"] = {"include_usage": True}
        else:
            p.pop("stream", None)
            p.pop("stream_options", None)
        return p

    @staticmethod
    def _clean_message(m: dict[str, Any]) -> dict[str, Any]:
        m = {k: v for k, v in m.items() if v is not None or k == "content"}
        if m.get("role") == "assistant" and m.get("tool_calls") and m.get("content") is None:
            m["content"] = ""
        return m

    @staticmethod
    def normalize_response(model: ModelSpec, data: dict[str, Any]) -> dict[str, Any]:
        data.setdefault("id", f"chatcmpl-{uuid.uuid4().hex}")
        data["object"] = "chat.completion"
        data.setdefault("created", 0)
        usage = data.get("usage") or (data.get("x_groq") or {}).get("usage")
        if usage:
            data["usage"] = usage
        for ch in data.get("choices") or []:
            msg = ch.get("message") or {}
            for tc in msg.get("tool_calls") or []:
                tc.setdefault("type", "function")
                if not tc.get("id"):
                    tc["id"] = f"call_{uuid.uuid4().hex[:24]}"
                _remember_signature(tc)
                fn = tc.get("function") or {}
                if isinstance(fn.get("arguments"), (dict, list)):
                    fn["arguments"] = orjson.dumps(fn["arguments"]).decode()
            if msg.get("tool_calls") and ch.get("finish_reason") in (None, "stop"):
                ch["finish_reason"] = "tool_calls"
        return data

    async def chat(self, model: ModelSpec, body: dict[str, Any], timeout: float) -> dict[str, Any]:
        payload = self.build_payload(model, body, stream=False)
        try:
            async with asyncio.timeout(timeout):
                r = await self.client.post("/chat/completions", content=orjson.dumps(payload))
        except TimeoutError:
            raise ProviderError(self.name, model.id, "timeout", f"no response within {timeout:.1f}s") from None
        except httpx.TimeoutException as e:
            raise ProviderError(self.name, model.id, "timeout", repr(e)) from None
        except httpx.HTTPError as e:
            raise ProviderError(self.name, model.id, "connect", repr(e)) from None
        if r.status_code >= 400:
            raise ProviderError(self.name, model.id, "http", _error_message(r.content), r.status_code, _retry_after(r.headers))
        try:
            data = orjson.loads(r.content)
        except orjson.JSONDecodeError:
            raise ProviderError(self.name, model.id, "protocol", "invalid JSON from provider") from None
        if not data.get("choices"):
            raise ProviderError(self.name, model.id, "protocol", f"no choices in response: {str(data)[:200]}")
        return self.normalize_response(model, data)

    async def stream(self, model: ModelSpec, body: dict[str, Any], ttft_timeout: float, idle_timeout: float) -> AsyncIterator[dict[str, Any]]:
        payload = self.build_payload(model, body, stream=True)
        req = self.client.build_request(
            "POST", "/chat/completions", content=orjson.dumps(payload),
            timeout=httpx.Timeout(idle_timeout, connect=get_settings().connect_timeout_s),
        )
        try:
            async with asyncio.timeout(ttft_timeout):
                resp = await self.client.send(req, stream=True)
        except TimeoutError:
            raise ProviderError(self.name, model.id, "timeout", f"no response headers within {ttft_timeout:.1f}s") from None
        except httpx.TimeoutException as e:
            raise ProviderError(self.name, model.id, "timeout", repr(e)) from None
        except httpx.HTTPError as e:
            raise ProviderError(self.name, model.id, "connect", repr(e)) from None

        try:
            if resp.status_code >= 400:
                raw = await resp.aread()
                raise ProviderError(self.name, model.id, "http", _error_message(raw), resp.status_code, _retry_after(resp.headers))
            lines = resp.aiter_lines()
            tc_ids: dict[tuple[int, int], str] = {}
            first = True
            while True:
                try:
                    if first:
                        async with asyncio.timeout(ttft_timeout):
                            line = await anext(lines)
                    else:
                        line = await anext(lines)
                except StopAsyncIteration:
                    break
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = orjson.loads(data)
                except orjson.JSONDecodeError:
                    continue
                if isinstance(chunk, dict) and chunk.get("error"):
                    e = chunk["error"]
                    msg = e.get("message", str(e)) if isinstance(e, dict) else str(e)
                    code = e.get("code") if isinstance(e, dict) else None
                    raise ProviderError(self.name, model.id, "http" if isinstance(code, int) else "protocol", msg,
                                        code if isinstance(code, int) else None)
                first = False
                self._normalize_chunk(chunk, tc_ids)
                yield chunk
        except TimeoutError:
            raise ProviderError(self.name, model.id, "timeout", f"first token not received within {ttft_timeout:.1f}s") from None
        except httpx.TimeoutException as e:
            raise ProviderError(self.name, model.id, "timeout", f"stream stalled: {e!r}") from None
        except httpx.HTTPError as e:
            raise ProviderError(self.name, model.id, "protocol", f"stream broken: {e!r}") from None
        finally:
            await resp.aclose()

    @staticmethod
    def _normalize_chunk(chunk: dict[str, Any], tc_ids: dict[tuple[int, int], str]) -> None:
        usage = chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage")
        if usage:
            chunk["usage"] = usage
        for ch in chunk.get("choices") or []:
            delta = ch.get("delta") or {}
            tcs = delta.get("tool_calls")
            if not tcs:
                continue
            ci = ch.get("index", 0)
            for pos, tc in enumerate(tcs):
                if tc.get("index") is None:
                    tc["index"] = pos
                key = (ci, tc["index"])
                if tc.get("id"):
                    tc_ids.setdefault(key, tc["id"])
                elif key not in tc_ids:
                    tc_ids[key] = f"call_{uuid.uuid4().hex[:24]}"
                    tc["id"] = tc_ids[key]
                if tc.get("extra_content") and key in tc_ids:
                    _remember_signature({"id": tc_ids[key], "extra_content": tc["extra_content"]})
                fn = tc.get("function")
                if fn is not None:
                    if isinstance(fn.get("arguments"), (dict, list)):
                        fn["arguments"] = orjson.dumps(fn["arguments"]).decode()
                    if key in tc_ids and "type" not in tc and tc.get("id"):
                        tc["type"] = "function"
