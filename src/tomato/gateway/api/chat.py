"""POST /v1/chat/completions: the hot path.

Order of operations (everything before the provider call is the gateway's own overhead):
  auth -> chaos -> prompt registry -> PII redaction -> blocked topics -> routing plan -> rate limit + budget
  -> semantic cache -> executor (fallback/retries/breaker) -> JSON-schema validation + one repair
  -> PII restore -> response.  Accounting, metrics, the trace event, cache writes and shadow traffic happen
after the response is decided and never block it (fire-and-forget tasks + an in-process trace buffer).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import orjson
from fastapi import APIRouter, Request
from fastapi.responses import Response, StreamingResponse

from tomato.common.catalog import MICRO_PAISE_PER_INR, ModelSpec
from tomato.common.pii import PIIVault, StreamRestorer, redact_text
from tomato.common.teamstore import KeyInfo, Team
from tomato.gateway.cache import CacheHit, CacheKey, ResponseCache, hit_response
from tomato.gateway.chaos import Chaos, current_chaos, parse_chaos
from tomato.gateway.errors import GatewayError, bad_request
from tomato.gateway.executor import ExecContext, MidStreamError
from tomato.gateway.guardrails.pii_guard import redact_messages, redact_response, restore_response, user_texts
from tomato.gateway.guardrails.schema import (
    OutputSpec,
    adapt_body_for_model,
    check_output,
    check_schema,
    output_spec,
    repair_messages,
    validate_tool_calls,
)
from tomato.gateway.limits import Reservation
from tomato.gateway.metrics import (
    BLOCKED,
    CACHE,
    FALLBACKS,
    LATENCY,
    OVERHEAD,
    PII,
    REQUESTS,
    SCHEMA,
    SHADOW,
    SPEND,
    TOKENS,
    TTFT,
)
from tomato.gateway.prompts import apply as apply_prompt
from tomato.gateway.prompts import parse_prompt_ref
from tomato.gateway.routing.policy import Features, Plan
from tomato.gateway.state import AppState, aux_wait_ms

log = logging.getLogger("tomato.chat")
router = APIRouter()

TRUTHY = {"1", "true", "yes", "on"}
VALID_ROLES = {"system", "developer", "user", "assistant", "tool", "function"}
DEFAULT_MAX_OUT = 512
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"}


def _sse(obj: Any) -> bytes:
    return b"data: " + orjson.dumps(obj) + b"\n\n"


SSE_DONE = b"data: [DONE]\n\n"


# ---------------------------------------------------------------------------------------------------------
# Per-request record: drives response headers, metrics and the trace event
# ---------------------------------------------------------------------------------------------------------
@dataclass
class ReqCtx:
    request_id: str
    t0: float
    ts: float
    ki: KeyInfo | None = None
    res: Reservation | None = None
    ctx: ExecContext | None = None
    stream: bool = False
    route: str = ""
    strategy: str = ""
    requested_model: str = ""
    primary_model: str = ""
    primary_provider: str = ""
    model: str = ""
    provider: str = ""
    status: str = "ok"
    http_status: int = 200
    error_code: str | None = None
    error_message: str | None = None
    cache: str = "none"  # none | ineligible | bypass | miss | hit_exact | hit_semantic
    cache_reason: str | None = None
    cache_similarity: float | None = None
    cached_tokens: int = 0
    fallback: bool = False
    attempts: list[dict[str, Any]] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_micro: int = 0
    latency_ms: float = 0.0
    ttft_ms: float | None = None
    overhead_ms: float | None = None
    aux_wait: list[float] = field(default_factory=lambda: [0.0])
    pii_counts: dict[str, int] = field(default_factory=dict)
    blocked_reason: str | None = None
    prompt_ref: str | None = None
    ab_variant: str | None = None
    schema: str | None = None
    schema_errors: list[str] = field(default_factory=list)
    tool_errors: list[str] = field(default_factory=list)
    session_id: str | None = None
    tags: list[str] = field(default_factory=list)
    input_preview: str = ""
    output_preview: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    finish_reason: str | None = None
    is_shadow: bool = False
    usage_estimated: bool = False
    chaos: str | None = None
    finalized: bool = False
    spans: dict[str, float] = field(default_factory=dict)
    _mark: float = 0.0

    def mark(self, name: str) -> None:
        """Record the wall time since the previous mark under ``name`` (per-stage timing for the trace)."""
        now = time.perf_counter()
        self.spans[name] = round((now - (self._mark or self.t0)) * 1000, 2)
        self._mark = now

    @property
    def provider_ms(self) -> float:
        return (self.ctx.wait_ms if self.ctx else 0.0) + self.aux_wait[0]

    def headers(self) -> dict[str, str]:
        h = {"X-Tomato-Request-Id": self.request_id}
        if self.route:
            h["X-Tomato-Route"] = self.route
        if self.model:
            h["X-Tomato-Model"] = self.model
            h["X-Tomato-Provider"] = self.provider
            h["X-Tomato-Fallback"] = "true" if self.fallback else "false"
        cache = {"hit_exact": "hit-exact", "hit_semantic": "hit-semantic"}.get(self.cache, self.cache)
        if self.cache == "ineligible" and self.cache_reason:
            cache = f"skip-{self.cache_reason}"
        if self.cache != "none":
            h["X-Tomato-Cache"] = cache
        if self.cache_similarity is not None:
            h["X-Tomato-Cache-Similarity"] = f"{self.cache_similarity:.4f}"
        if self.cached_tokens:
            h["X-Tomato-Cached-Tokens"] = str(self.cached_tokens)
        h["X-Tomato-Cost-INR"] = f"{self.cost_micro / MICRO_PAISE_PER_INR:.6f}"
        h["X-Tomato-Latency-Ms"] = f"{(time.perf_counter() - self.t0) * 1000:.1f}"
        if self.prompt_ref:
            h["X-Tomato-Prompt"] = self.prompt_ref
        if self.ab_variant:
            h["X-Tomato-AB-Variant"] = self.ab_variant
        if self.pii_counts:
            h["X-Tomato-PII-Redacted"] = str(sum(self.pii_counts.values()))
        if self.ctx is not None:
            h["X-Tomato-Attempts"] = str(sum(1 for a in self.ctx.attempts if a.outcome != "skipped"))
        if self.schema:
            h["X-Tomato-Schema"] = self.schema
        if self.res is not None:
            h.update(self.res.headers())
        return h

    def event(self) -> dict[str, Any]:
        team = self.ki.team if self.ki else None
        return {
            "request_id": self.request_id, "ts": self.ts,
            "team_id": team.id if team else "", "team_name": team.name if team else "",
            "key_id": self.ki.key_id if self.ki else "", "key_prefix": self.ki.key_prefix if self.ki else "",
            "route": self.route, "strategy": self.strategy, "requested_model": self.requested_model,
            "primary_model": self.primary_model, "model": self.model, "provider": self.provider,
            "status": self.status, "http_status": self.http_status, "error_code": self.error_code,
            "error_message": self.error_message, "stream": self.stream, "cache": self.cache,
            "cache_reason": self.cache_reason, "cache_similarity": self.cache_similarity,
            "cached_tokens": self.cached_tokens, "fallback": self.fallback, "attempts": self.attempts,
            "tokens_in": self.tokens_in, "tokens_out": self.tokens_out, "cost_micro": self.cost_micro,
            "latency_ms": round(self.latency_ms, 2), "ttft_ms": None if self.ttft_ms is None else round(self.ttft_ms, 2),
            "provider_ms": round(self.provider_ms, 2),
            "overhead_ms": None if self.overhead_ms is None else round(self.overhead_ms, 3),
            "pii_counts": self.pii_counts, "blocked_reason": self.blocked_reason, "prompt_ref": self.prompt_ref,
            "ab_variant": self.ab_variant, "schema": self.schema, "schema_errors": self.schema_errors[:8],
            "tool_errors": self.tool_errors[:8], "session_id": self.session_id, "tags": self.tags,
            "input_preview": self.input_preview, "output_preview": self.output_preview,
            "tool_calls": self.tool_calls, "finish_reason": self.finish_reason, "is_shadow": self.is_shadow,
            "usage_estimated": self.usage_estimated, "chaos": self.chaos, "spans": self.spans,
        }


# ---------------------------------------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------------------------------------
def _estimate_tokens(messages: list[dict[str, Any]], tools: Any) -> int:
    n = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            n += len(c)
        elif isinstance(c, list):
            n += sum(len(p.get("text") or "") for p in c if isinstance(p, dict))
        for tc in m.get("tool_calls") or []:
            n += len(str((tc.get("function") or {}).get("arguments") or "")) + 16
        n += 16
    if tools:
        n += len(orjson.dumps(tools))
    return n // 4 + 8


def _int_param(body: dict[str, Any], *names: str) -> int | None:
    for n in names:
        v = body.get(n)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
            raise bad_request(f"'{n}' must be a positive integer.", n)
        return int(v)
    return None


def _first_message(resp: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    ch = (resp.get("choices") or [{}])[0]
    return ch.get("message") or {}, ch.get("finish_reason")


def _summarize_tool_calls(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for tc in calls[:16]:
        fn = tc.get("function") or {}
        out.append({"id": tc.get("id"), "name": fn.get("name"), "arguments": redact_text(str(fn.get("arguments") or ""))[:500]})
    return out


def _corrupt(text: str | None) -> str:
    t = text or ""
    return "Sure! Here is the data you asked for: " + t[: max(1, len(t) // 2)]


def _usage_of(resp: dict[str, Any], est_in: int) -> tuple[int, int, bool]:
    u = resp.get("usage") or {}
    tin, tout = u.get("prompt_tokens"), u.get("completion_tokens")
    if isinstance(tin, int) and isinstance(tout, int):
        return tin, tout, False
    chars = 0
    for ch in resp.get("choices") or []:
        msg = ch.get("message") or {}
        chars += len(msg.get("content") or "")
        chars += sum(len(str((tc.get("function") or {}).get("arguments") or "")) for tc in msg.get("tool_calls") or [])
    return est_in, max(1, chars // 4), True


def _account(rc: ReqCtx, model: ModelSpec, tin: int, tout: int, estimated: bool) -> None:
    rc.tokens_in += tin
    rc.tokens_out += tout
    rc.cost_micro += model.cost_micro_paise(tin, tout)
    rc.usage_estimated = rc.usage_estimated or estimated


def _shadow_body(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k not in ("prompt", "tomato", "stream", "stream_options", "model", "metadata")}


# ---------------------------------------------------------------------------------------------------------
# Finalisation (metrics + settle + trace): synchronous, spawns the only awaitable work
# ---------------------------------------------------------------------------------------------------------
def _finalize(st: AppState, rc: ReqCtx) -> None:
    if rc.finalized:
        return
    rc.finalized = True
    if not rc.latency_ms:
        rc.latency_ms = (time.perf_counter() - rc.t0) * 1000
    if rc.ctx is not None:
        rc.attempts = [a.to_dict() for a in rc.ctx.attempts]
    team = rc.ki.team.name if rc.ki else "-"
    if rc.res is not None and not rc.res.settled:
        st.spawn(st.limiter.settle(rc.res, rc.cost_micro, rc.tokens_in + rc.tokens_out))
    stream = "true" if rc.stream else "false"
    REQUESTS.labels(team, rc.route or "-", rc.model or "-", rc.provider or "-", rc.status, rc.cache).inc()
    LATENCY.labels(team, stream).observe(rc.latency_ms / 1000)
    if rc.ttft_ms is not None:
        TTFT.labels(team).observe(rc.ttft_ms / 1000)
    if rc.overhead_ms is not None and rc.status == "ok":
        OVERHEAD.labels(stream, "hit" if rc.cache.startswith("hit") else "miss").observe(max(0.0, rc.overhead_ms) / 1000)
    if rc.model and rc.provider != "cache":
        if rc.cost_micro:
            SPEND.labels(team, rc.model).inc(rc.cost_micro / MICRO_PAISE_PER_INR)
        TOKENS.labels(team, rc.model, "in").inc(rc.tokens_in)
        TOKENS.labels(team, rc.model, "out").inc(rc.tokens_out)
    if rc.fallback:
        FALLBACKS.labels(rc.route or "-", rc.primary_provider or "-", rc.provider or "-").inc()
    if rc.ki is not None:
        st.tracer.emit(rc.event())


def _fail(st: AppState, rc: ReqCtx, e: GatewayError) -> Response:
    rc.http_status = e.status
    rc.error_code = e.code
    rc.error_message = redact_text(e.message)[:500]
    rc.status = {"blocked_topic": "blocked", "rate_limit_exceeded": "rate_limited",
                 "budget_exceeded": "budget_exceeded"}.get(e.code or "", "error")
    if rc.ctx is not None and rc.ctx.served is None:
        rc.model = rc.provider = ""
    _finalize(st, rc)
    return e.response(rc.headers())


def _maybe_shadow(st: AppState, rc: ReqCtx, plan: Plan, body: dict[str, Any], output: str | None) -> None:
    if not plan.shadow or rc.status != "ok" or rc.cache.startswith("hit") or rc.is_shadow:
        return
    SHADOW.labels(plan.route).inc()
    st.tracer.emit({
        "request_id": rc.request_id, "ts": rc.ts, "team_id": rc.ki.team.id if rc.ki else "",
        "team_name": rc.ki.team.name if rc.ki else "", "route": plan.route,
        "primary_model": rc.model, "shadow_model": plan.shadow["model"], "body": _shadow_body(body),
        "primary_output": output or "", "primary_tool_calls": rc.tool_calls, "primary_latency_ms": rc.latency_ms,
        "primary_cost_micro": rc.cost_micro, "primary_tokens_in": rc.tokens_in, "primary_tokens_out": rc.tokens_out,
    }, stream=st.s.shadow_stream)


async def _store_cache(st: AppState, key: CacheKey, resp: dict[str, Any], model: str, request_id: str) -> None:
    try:
        entry_id = await st.cache.store(key, resp, model)
        await st.cache.link_request(request_id, entry_id)
    except Exception as e:  # cache writes are best effort
        log.warning("cache store failed: %s", e)


class _SemanticHit(Exception):
    """Raised from the provider path when the hedged semantic lookup won the race."""

    def __init__(self, hit: CacheHit):
        self.hit = hit


def _hit_or_none(task: asyncio.Task | None) -> CacheHit | None:
    if task is None or not task.done() or task.cancelled():
        return None
    if task.exception() is not None:
        log.warning("semantic cache lookup failed: %s", task.exception())
        return None
    return task.result()


async def _race(work: asyncio.Future, sem: asyncio.Task | None) -> Any:
    """Await provider ``work``; if the semantic lookup returns a safe hit first, cancel the provider and raise."""
    if sem is not None and not sem.done():
        await asyncio.wait({work, sem}, return_when=asyncio.FIRST_COMPLETED)
    hit = _hit_or_none(sem) if not work.done() else None
    if hit is not None:
        work.cancel()
        with contextlib.suppress(BaseException):
            await work
        raise _SemanticHit(hit)
    return await work


# ---------------------------------------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------------------------------------
@router.post("/v1/chat/completions")
async def chat_completions(request: Request) -> Response:
    st: AppState = request.app.state.tomato
    rc = ReqCtx(request_id=f"chatcmpl-{uuid.uuid4().hex}", t0=time.perf_counter(), ts=time.time())
    aux_wait_ms.set(rc.aux_wait)
    try:
        return await _handle(st, request, rc)
    except GatewayError as e:
        return _fail(st, rc, e)
    except Exception:
        log.exception("unhandled error in chat pipeline (request %s)", rc.request_id)
        return _fail(st, rc, GatewayError(500, "Internal gateway error.", "server_error", "internal_error"))


async def _handle(st: AppState, request: Request, rc: ReqCtx) -> Response:
    h = request.headers
    ki = await st.auth.authenticate(h.get("authorization"), h.get("x-api-key"))
    rc.ki = ki
    team = ki.team

    raw = await request.body()
    rc.mark("auth")
    try:
        body = orjson.loads(raw) if raw else None
    except orjson.JSONDecodeError:
        raise bad_request("Request body is not valid JSON.") from None
    if not isinstance(body, dict):
        raise bad_request("Request body must be a JSON object.")
    rc.stream = bool(body.get("stream"))
    rc.requested_model = str(body.get("model") or "")
    ext = body.get("tomato") if isinstance(body.get("tomato"), dict) else {}
    rc.session_id = h.get("x-tomato-session") or (str(ext["session_id"]) if ext.get("session_id") else None)
    tags = [t.strip() for t in (h.get("x-tomato-tags") or "").split(",") if t.strip()]
    tags += [str(t) for t in (ext.get("tags") or []) if isinstance(t, (str, int))]
    rc.tags = tags[:10]

    # Chaos (per request only) --------------------------------------------------------------------------
    rc.chaos = h.get("x-tomato-chaos")
    chaos = parse_chaos(rc.chaos, st.known_providers())
    current_chaos.set(chaos)
    rc.is_shadow = h.get("x-tomato-shadow") == "1" and team.id == st.platform_team_id
    no_fallback = (h.get("x-tomato-no-fallback") or "").lower() in TRUTHY

    # Prompt registry -----------------------------------------------------------------------------------
    pref = parse_prompt_ref(body.get("prompt"), h.get("x-tomato-prompt"))
    if pref is not None:
        pv = await st.prompts.resolve(team.id, pref)
        body = apply_prompt(pv, body, pref.variables)
        rc.prompt_ref = pv.ref

    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs:
        raise bad_request("'messages' must be a non-empty array.", "messages")
    for i, m in enumerate(msgs):
        if not isinstance(m, dict) or m.get("role") not in VALID_ROLES:
            raise bad_request(f"messages[{i}] must be an object with a valid 'role'.", f"messages[{i}]")
    tools = body.get("tools") or None
    if tools is not None and not isinstance(tools, list):
        raise bad_request("'tools' must be an array.", "tools")
    rc.mark("parse_prompt")

    # PII: redact before anything leaves the process (provider, cache, traces) --------------------------
    vault = PIIVault()
    body = {**body, "messages": redact_messages(msgs, vault)}
    if vault.counts:
        rc.pii_counts = dict(vault.counts)
        for kind, n in vault.counts.items():
            PII.labels(kind).inc(n)
    utexts = user_texts(body["messages"])
    last_text = utexts[-1].strip() if utexts else None
    rc.input_preview = (last_text or "")[:500]
    rc.mark("pii")

    # Blocked topics ------------------------------------------------------------------------------------
    last_emb = None
    if team.blocked_topics and utexts:
        if last_text and st.embedder.backend != "hash":
            last_emb = await st.embedder.embed(last_text)
        verdict = await st.topics.check(team.blocked_topics, utexts, last_emb, last_text)
        if verdict.blocked:
            rc.blocked_reason = f"topic:{verdict.topic} ({verdict.method}, score={verdict.score:.2f})"
            BLOCKED.labels(team.name, "topic").inc()
            raise GatewayError(400, f"Request blocked by team policy: topic '{verdict.topic}' is not allowed.",
                               "invalid_request_error", "blocked_topic",
                               extra={"topic": verdict.topic, "detection": verdict.method})
        rc.mark("topics")

    # Output schema -------------------------------------------------------------------------------------
    spec = output_spec(body)
    if spec is not None and spec.schema is not None:
        err = check_schema(spec.schema)
        if err:
            raise bad_request(f"Invalid JSON schema in response_format: {err}", "response_format", "invalid_json_schema")

    # Routing plan --------------------------------------------------------------------------------------
    max_out = _int_param(body, "max_completion_tokens", "max_tokens") or DEFAULT_MAX_OUT
    est_in = _estimate_tokens(body["messages"], tools)
    feats = Features(needs_tools=bool(tools), needs_json_schema=bool(spec and spec.mode == "json_schema"),
                     est_input_tokens=est_in, max_output_tokens=max_out, stream=rc.stream)
    model_name = body.get("model") if isinstance(body.get("model"), str) else None
    route_name = h.get("x-tomato-route") or (str(ext["route"]) if ext.get("route") else None)
    if not route_name and model_name and st.catalog.resolve(model_name) is None:
        if model_name.startswith("route:"):
            route_name = model_name[6:]
        elif st.routes.get(team.id, model_name) is not None:
            route_name = model_name
    sticky = rc.session_id or (body.get("user") if isinstance(body.get("user"), str) else None) or ki.key_id
    plan = st.router.plan(team, model_name, route_name, feats, sticky, no_fallback, rc.is_shadow)
    rc.route, rc.strategy, rc.ab_variant = plan.route, plan.strategy, plan.ab_variant
    rc.primary_model, rc.primary_provider = plan.primary.id, plan.primary.provider
    rc.mark("plan")

    # Rate limit + budget (before the cache: RPM counts every request, budgets are a hard stop) -----------
    rc.res = await st.limiter.check_and_reserve(ki, plan.primary.cost_micro_paise(est_in, max_out), est_in + max_out)
    rc.mark("limits")

    # Semantic cache ------------------------------------------------------------------------------------
    include_usage = bool((body.get("stream_options") or {}).get("include_usage")) if rc.stream else False
    cache_hdr = (h.get("x-tomato-cache") or str(ext.get("cache") or "")).lower()
    bypass = (cache_hdr in ("bypass", "off", "no-cache", "skip") or "no-cache" in (h.get("cache-control") or "").lower()
              or chaos.active or rc.is_shadow)
    reason = ResponseCache.ineligible_reason(team, body, bypass)
    ckey: CacheKey | None = None
    sem_task: asyncio.Task | None = None
    if reason is None:
        route_key = f"model:{plan.primary.id}" if plan.pinned else f"route:{plan.route}:{plan.ab_variant or ''}"
        ckey = st.cache.build_key(team, route_key, body, rc.prompt_ref)
        if last_emb is not None and last_text == ckey.query:
            ckey.embedding = last_emb
        hit: CacheHit | None = None
        try:
            hit = await st.cache.exact_lookup(ckey)
            if hit is None:
                # Hedged semantic lookup: give it a few ms, then let the provider call race it.
                sem_task = asyncio.ensure_future(st.cache.semantic_lookup(ckey))
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(sem_task), st.s.cache_semantic_hedge_ms / 1000)
                if sem_task.done():
                    hit, sem_task = _hit_or_none(sem_task), None
        except Exception as e:
            log.warning("cache lookup failed, falling through to provider: %s", e)
            sem_task = None
        rc.mark("cache")
        if hit is not None:
            CACHE.labels(team.name, f"hit_{hit.kind}").inc()
            return _serve_hit(st, rc, team, hit, vault, include_usage)
        rc.cache, rc.cache_reason = "miss", ckey.skipped or ("semantic_hedged" if sem_task else None)
    elif reason == "bypass":
        rc.cache = "bypass"
    else:
        rc.cache, rc.cache_reason = "ineligible", reason

    # Provider call (racing the hedged semantic lookup, if one is still running) ------------------------
    try:
        if rc.stream and spec is None and not team.pii_redact_output:
            resp_stream = await _stream(st, rc, team, body, plan, chaos, vault, ckey, include_usage, est_in, sem_task)
            if ckey is not None:
                CACHE.labels(team.name, "miss").inc()
            return resp_stream
        resp = await _complete(st, rc, team, body, plan, spec, chaos, vault, ckey, est_in, sem_task)
    except _SemanticHit as sh:
        CACHE.labels(team.name, f"hit_{sh.hit.kind}").inc()
        rc.ctx = None
        rc.mark("semantic_hit_won_race")
        return _serve_hit(st, rc, team, sh.hit, vault, include_usage)
    if ckey is not None:
        CACHE.labels(team.name, "miss").inc()
    if rc.stream:  # json-schema / output-redaction streams: validated first, then replayed as SSE
        _finalize(st, rc)
        return StreamingResponse(_synth_sse(resp, include_usage), media_type="text/event-stream",
                                 headers={**rc.headers(), **SSE_HEADERS})
    _finalize(st, rc)
    return Response(orjson.dumps(resp), media_type="application/json", headers=rc.headers())


# ---------------------------------------------------------------------------------------------------------
# Cache hit
# ---------------------------------------------------------------------------------------------------------
def _serve_hit(st: AppState, rc: ReqCtx, team: Team, hit: CacheHit, vault: PIIVault, include_usage: bool) -> Response:
    resp = hit_response(hit, rc.request_id)
    resp["model"] = hit.model
    rc.cached_tokens = int((resp.get("usage") or {}).get("total_tokens") or 0)
    resp["usage"] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}  # nothing billed for a hit
    rc.cache = f"hit_{hit.kind}"
    rc.cache_similarity = round(hit.similarity, 4)
    rc.model, rc.provider = hit.model, "cache"
    msg, finish = _first_message(resp)
    rc.output_preview = redact_text(msg.get("content") or "")[:1000]
    rc.finish_reason = finish
    if team.pii_redact_output:
        redact_response(resp)
    elif team.pii_restore:
        restore_response(resp, vault)
    if hit.entry_id:
        st.spawn(st.cache.touch(hit.entry_id))
        st.spawn(st.cache.link_request(rc.request_id, hit.entry_id))
    rc.latency_ms = (time.perf_counter() - rc.t0) * 1000
    rc.overhead_ms = rc.latency_ms - rc.provider_ms
    if rc.stream:
        rc.ttft_ms = rc.latency_ms
        _finalize(st, rc)
        return StreamingResponse(_synth_sse(resp, include_usage), media_type="text/event-stream",
                                 headers={**rc.headers(), **SSE_HEADERS})
    _finalize(st, rc)
    return Response(orjson.dumps(resp), media_type="application/json", headers=rc.headers())


# ---------------------------------------------------------------------------------------------------------
# Non-streaming completion (+ JSON schema validation with one repair)
# ---------------------------------------------------------------------------------------------------------
async def _complete(st: AppState, rc: ReqCtx, team: Team, body: dict[str, Any], plan: Plan, spec: OutputSpec | None,
                    chaos: Chaos, vault: PIIVault, ckey: CacheKey | None, est_in: int,
                    sem_task: asyncio.Task | None = None) -> dict[str, Any]:
    ctx = ExecContext(rc.request_id, chaos, time.monotonic() + st.s.request_deadline_s)
    rc.ctx = ctx

    def transform(m: ModelSpec, b: dict[str, Any]) -> dict[str, Any]:
        return adapt_body_for_model(b, spec, m.json_schema)

    resp, served = await _race(asyncio.ensure_future(st.executor.run(plan.candidates, body, ctx, transform)), sem_task)
    rc.mark("provider")
    _account(rc, served, *_usage_of(resp, est_in))
    rc.model, rc.provider = served.id, served.provider
    msg, finish = _first_message(resp)

    if spec is not None and finish != "tool_calls" and not msg.get("tool_calls"):
        text = _corrupt(msg.get("content")) if chaos.corrupt_output else msg.get("content")
        obj, errors = check_output(text, spec)
        if not errors:
            msg["content"] = orjson.dumps(obj).decode()
            rc.schema = "valid"
            SCHEMA.labels("valid").inc()
        else:
            rc.schema_errors = errors
            SCHEMA.labels("invalid").inc()
            repair_body = {**body, "messages": repair_messages(body["messages"], text, errors, spec)}
            cands = [served, *[c for c in plan.candidates if c.id != served.id]]
            resp2, served2 = await st.executor.run(cands, repair_body, ctx, transform)
            _account(rc, served2, *_usage_of(resp2, est_in))
            rc.model, rc.provider = served2.id, served2.provider
            msg2, finish2 = _first_message(resp2)
            obj2, errors2 = check_output(msg2.get("content"), spec)
            if errors2:
                rc.schema = "failed"
                rc.schema_errors = errors + ["after repair: " + e for e in errors2]
                SCHEMA.labels("failed").inc()
                rc.output_preview = redact_text(msg2.get("content") or "")[:1000]
                raise GatewayError(502, "Model output failed JSON-schema validation after one automatic repair attempt.",
                                   "server_error", "schema_validation_failed", extra={"validation_errors": errors2[:8]})
            msg2["content"] = orjson.dumps(obj2).decode()
            rc.schema = "repaired"
            SCHEMA.labels("repaired").inc()
            resp, served, msg, finish = resp2, served2, msg2, finish2
        resp["usage"] = {"prompt_tokens": rc.tokens_in, "completion_tokens": rc.tokens_out,
                         "total_tokens": rc.tokens_in + rc.tokens_out}
    elif spec is not None:
        rc.schema = "skipped_tool_calls"

    if msg.get("tool_calls"):
        rc.tool_calls = _summarize_tool_calls(msg["tool_calls"])
        rc.tool_errors = validate_tool_calls(msg, body.get("tools"))
    rc.finish_reason = finish
    rc.fallback = ctx.fallback_used(plan.primary)
    content_pre = msg.get("content") if isinstance(msg.get("content"), str) else ""
    rc.output_preview = redact_text(content_pre or "")[:1000]

    if ckey is not None and finish == "stop" and content_pre and not msg.get("tool_calls"):
        st.spawn(_store_cache(st, ckey, orjson.loads(orjson.dumps(resp)), served.id, rc.request_id))

    if team.pii_redact_output:
        redact_response(resp)
    elif team.pii_restore:
        restore_response(resp, vault)
    resp["id"] = rc.request_id
    resp["model"] = served.id
    resp.setdefault("created", int(time.time()))
    if not resp.get("created"):
        resp["created"] = int(time.time())

    rc.latency_ms = (time.perf_counter() - rc.t0) * 1000
    rc.overhead_ms = rc.latency_ms - rc.provider_ms
    rc.mark("post")
    _maybe_shadow(st, rc, plan, body, content_pre)
    return resp


async def _synth_sse(resp: dict[str, Any], include_usage: bool) -> AsyncIterator[bytes]:
    base = {"id": resp.get("id"), "object": "chat.completion.chunk", "created": resp.get("created") or int(time.time()),
            "model": resp.get("model")}
    for ch in resp.get("choices") or []:
        i = ch.get("index", 0)
        msg = ch.get("message") or {}
        yield _sse({**base, "choices": [{"index": i, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]})
        content = msg.get("content") or ""
        for k in range(0, len(content), 48):
            yield _sse({**base, "choices": [{"index": i, "delta": {"content": content[k:k + 48]}, "finish_reason": None}]})
        if msg.get("tool_calls"):
            calls = [{"index": n, "id": tc.get("id"), "type": "function", "function": tc.get("function")}
                     for n, tc in enumerate(msg["tool_calls"])]
            yield _sse({**base, "choices": [{"index": i, "delta": {"tool_calls": calls}, "finish_reason": None}]})
        yield _sse({**base, "choices": [{"index": i, "delta": {}, "finish_reason": ch.get("finish_reason") or "stop"}]})
    if include_usage:
        yield _sse({**base, "choices": [], "usage": resp.get("usage")})
    yield SSE_DONE


# ---------------------------------------------------------------------------------------------------------
# Streaming
# ---------------------------------------------------------------------------------------------------------
async def _aclose(agen: Any) -> None:
    try:
        await agen.aclose()
    except BaseException:  # noqa: BLE001 - closing a broken stream must never raise
        pass


async def _next_or_none(agen: Any) -> dict[str, Any] | None:
    try:
        return await agen.__anext__()
    except StopAsyncIteration:
        return None


async def _stream(st: AppState, rc: ReqCtx, team: Team, body: dict[str, Any], plan: Plan, chaos: Chaos,
                  vault: PIIVault, ckey: CacheKey | None, include_usage: bool, est_in: int,
                  sem_task: asyncio.Task | None = None) -> Response:
    ctx = ExecContext(rc.request_id, chaos, time.monotonic() + st.s.request_deadline_s)
    rc.ctx = ctx
    agen = st.executor.stream(plan.candidates, body, ctx)
    # Pull the first chunk before sending headers: every failover happens here and a total failure is still a
    # proper HTTP error (429/503/504) instead of a 200 with an error event.
    first: dict[str, Any] | None
    try:
        first = await _race(asyncio.ensure_future(_next_or_none(agen)), sem_task)
    except _SemanticHit:
        st.spawn(_aclose(agen))
        raise
    rc.mark("provider_first_chunk")
    served = ctx.served or plan.primary
    rc.model, rc.provider = served.id, served.provider
    rc.fallback = ctx.fallback_used(plan.primary)

    restore = team.pii_restore and bool(vault.reverse)
    restorers: dict[tuple, StreamRestorer] = {}
    content_parts: dict[int, list[str]] = {}
    tool_acc: dict[tuple[int, int], dict[str, Any]] = {}
    finish: dict[int, str] = {}
    usage_box: list[dict[str, Any] | None] = [None]
    created = int(time.time())
    ttfb: list[float | None] = [None]

    def base() -> dict[str, Any]:
        return {"id": rc.request_id, "object": "chat.completion.chunk", "created": created, "model": served.id}

    def flush(choice: int | None) -> list[dict[str, Any]]:
        out = []
        for key in [k for k in restorers if choice is None or k[1] == choice]:
            text = restorers.pop(key).flush()
            if not text:
                continue
            if key[0] == "c":
                delta: dict[str, Any] = {"content": text}
            else:
                delta = {"tool_calls": [{"index": key[2], "function": {"arguments": text}}]}
            out.append({**base(), "choices": [{"index": key[1], "delta": delta, "finish_reason": None}]})
        return out

    def process(chunk: dict[str, Any]) -> list[dict[str, Any]]:
        u = chunk.pop("usage", None)
        if u:
            usage_box[0] = u
        chunk.pop("x_groq", None)
        choices = chunk.get("choices") or []
        if not choices:
            return []
        chunk.update(id=rc.request_id, object="chat.completion.chunk", model=served.id)
        chunk.setdefault("created", created)
        out: list[dict[str, Any]] = []
        for ch in choices:
            i = ch.get("index", 0)
            d = ch.get("delta") or {}
            c = d.get("content")
            if isinstance(c, str) and c:
                content_parts.setdefault(i, []).append(c)
                if restore:
                    d["content"] = restorers.setdefault(("c", i), StreamRestorer(vault)).feed(c)
            for tc in d.get("tool_calls") or []:
                ti = tc.get("index", 0)
                acc = tool_acc.setdefault((i, ti), {"id": None, "name": "", "arguments": []})
                acc["id"] = acc["id"] or tc.get("id")
                fn = tc.get("function") or {}
                acc["name"] = acc["name"] or fn.get("name") or ""
                a = fn.get("arguments")
                if isinstance(a, str) and a:
                    acc["arguments"].append(a)
                    if restore:
                        fn["arguments"] = restorers.setdefault(("t", i, ti), StreamRestorer(vault)).feed(a)
            if ch.get("finish_reason"):
                finish[i] = ch["finish_reason"]
                if restore:
                    out.extend(flush(i))
        out.append(chunk)
        return out

    def finish_up() -> None:
        now = time.perf_counter()
        rc.latency_ms = (now - rc.t0) * 1000
        if ttfb[0] is not None:
            rc.ttft_ms = (ttfb[0] - rc.t0) * 1000
            rc.overhead_ms = rc.ttft_ms - (ctx.ttft_wait_ms or 0.0) - rc.aux_wait[0]
        if ctx.served is not None:
            u = usage_box[0] or {}
            tin, tout = u.get("prompt_tokens"), u.get("completion_tokens")
            estimated = not (isinstance(tin, int) and isinstance(tout, int))
            if estimated:
                chars = sum(len("".join(p)) for p in content_parts.values())
                chars += sum(len("".join(a["arguments"])) for a in tool_acc.values())
                tin, tout = est_in, max(1, chars // 4)
            _account(rc, ctx.served, int(tin), int(tout), estimated)
        content_pre = "".join(content_parts.get(0, []))
        rc.output_preview = redact_text(content_pre)[:1000]
        calls = [{"id": a["id"], "function": {"name": a["name"], "arguments": "".join(a["arguments"])}}
                 for (ci, _), a in sorted(tool_acc.items()) if ci == 0]
        rc.tool_calls = _summarize_tool_calls(calls)
        if calls:
            rc.tool_errors = validate_tool_calls({"tool_calls": calls}, body.get("tools"))
        rc.finish_reason = finish.get(0)
        if (rc.status == "ok" and ckey is not None and rc.finish_reason == "stop" and content_pre and not calls
                and ctx.served is not None):
            resp = {"object": "chat.completion", "model": ctx.served.id,
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": content_pre}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": rc.tokens_in, "completion_tokens": rc.tokens_out,
                              "total_tokens": rc.tokens_in + rc.tokens_out}}
            st.spawn(_store_cache(st, ckey, resp, ctx.served.id, rc.request_id))
        _maybe_shadow(st, rc, plan, body, content_pre)
        _finalize(st, rc)

    async def gen() -> AsyncIterator[bytes]:
        exhausted = False
        try:
            if first is not None:
                for c in process(first):
                    if ttfb[0] is None:
                        ttfb[0] = time.perf_counter()
                    yield _sse(c)
            async for chunk in agen:
                for c in process(chunk):
                    if ttfb[0] is None:
                        ttfb[0] = time.perf_counter()
                    yield _sse(c)
            exhausted = True
            for c in flush(None):
                yield _sse(c)
            if include_usage:
                u = usage_box[0] or {}
                if not (isinstance(u.get("prompt_tokens"), int) and isinstance(u.get("completion_tokens"), int)):
                    chars = sum(len("".join(p)) for p in content_parts.values())
                    chars += sum(len("".join(a["arguments"])) for a in tool_acc.values())
                    u = {"prompt_tokens": est_in, "completion_tokens": max(1, chars // 4)}
                    u["total_tokens"] = u["prompt_tokens"] + u["completion_tokens"]
                yield _sse({**base(), "choices": [], "usage": u})
            yield SSE_DONE
        except MidStreamError as e:
            exhausted = True
            rc.status, rc.http_status, rc.error_code = "error", 502, "upstream_stream_error"
            rc.error_message = redact_text(e.err.message)[:500]
            yield _sse({"error": {"message": f"Upstream provider failed mid-stream: {rc.error_message}",
                                  "type": "server_error", "code": "upstream_stream_error", "param": None}})
            yield SSE_DONE
        except GeneratorExit:
            rc.status = "cancelled"
            raise
        except BaseException as e:
            if type(e).__name__ == "CancelledError":
                rc.status, rc.http_status = "cancelled", 499
                raise
            log.exception("stream failed (request %s)", rc.request_id)
            rc.status, rc.http_status, rc.error_code = "error", 500, "internal_error"
            rc.error_message = redact_text(str(e))[:500]
            yield _sse({"error": {"message": "Internal gateway error during streaming.", "type": "server_error",
                                  "code": "internal_error", "param": None}})
            yield SSE_DONE
        finally:
            if not exhausted:
                st.spawn(_aclose(agen))
            finish_up()

    return StreamingResponse(gen(), media_type="text/event-stream", headers={**rc.headers(), **SSE_HEADERS})
