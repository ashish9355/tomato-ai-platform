"""Two-tier response cache, isolated per team.

1. Exact tier (Redis): key = team + namespace + conversation context + normalised query. Sub-millisecond.
2. Semantic tier (pgvector): cosine similarity of the (PII-redacted) last user message, restricted to the same
   team, namespace and conversation context. A candidate is served only if ALL of these hold:
     - cosine similarity >= the team's threshold (default 0.92)
     - identical guard signature: same numbers, order IDs, PII placeholders, and the same negation polarity
       ("cancel my order" never matches "don't cancel my order"; order 123 never matches order 124)
     - content-word sets differ by at most ``cache_max_token_diff`` (Jaccard distance), so "capital of France"
       never matches "capital of Germany" even though their embeddings are close.
   The namespace hashes everything else that changes the answer: system prompt, prompt version, route/model,
   response_format, sampling params. Requests with tools, n>1, high temperature or bypass headers skip the cache.
   Negative feedback (POST /v1/feedback with score < 0) on a response purges the cache entry behind it.

The semantic tier is *hedged*: the gateway waits at most ``cache_semantic_hedge_ms`` for it, then starts the provider
call in parallel. Whichever answers first wins: a safe semantic hit cancels the in-flight provider call, a provider
answer makes the lookup moot (its embedding is still reused to store the response). Under CPU pressure the embedder
sheds load (``overloaded``) and the semantic tier is skipped. The cache never makes a request meaningfully slower.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import numpy as np
import orjson
from redis.asyncio import Redis

from tomato.common.config import get_settings
from tomato.common.db import vec_literal
from tomato.common.embeddings import Embedder
from tomato.common.teamstore import Team
from tomato.common.textnorm import content_tokens, guard_signature, normalize_query, stable_hash, token_diff_ratio

log = logging.getLogger("tomato.cache")

NAMESPACE_PARAMS = ("temperature", "top_p", "max_tokens", "max_completion_tokens", "stop", "seed",
                    "frequency_penalty", "presence_penalty", "response_format", "logit_bias")


def message_text(m: dict[str, Any]) -> str | None:
    c = m.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts = []
        for p in c:
            if not isinstance(p, dict) or p.get("type") != "text":
                return None  # images/audio: never cache
            parts.append(p.get("text", ""))
        return "\n".join(parts)
    return None


@dataclass
class CacheKey:
    team_id: str
    namespace: str
    context_hash: str
    query: str
    query_norm: str
    guard_sig: str
    tokens: list[str]
    exact_key: str
    ttl_s: int
    threshold: float
    embedding: np.ndarray | None = None
    pending_embedding: asyncio.Future | None = None
    skipped: str | None = None


@dataclass
class CacheHit:
    kind: str
    response: dict[str, Any]
    model: str
    similarity: float
    entry_id: int | None = None
    matched_query: str = ""
    rejected: list[dict[str, Any]] = field(default_factory=list)


def exact_key(team_id: str, namespace: str, context_hash: str, query_norm: str) -> str:
    return f"tomato:xc:{team_id}:{stable_hash(namespace, context_hash, query_norm)}"


class ResponseCache:
    def __init__(self, pool: asyncpg.Pool, redis: Redis, embedder: Embedder):
        self.pool = pool
        self.r = redis
        self.embedder = embedder
        self.s = get_settings()

    @staticmethod
    def ineligible_reason(team: Team, body: dict[str, Any], bypass: bool) -> str | None:
        if not team.cache_enabled:
            return "disabled"
        if bypass:
            return "bypass"
        msgs = body.get("messages") or []
        if body.get("tools") or body.get("functions") or any(m.get("role") in ("tool", "function") for m in msgs):
            return "tools"
        if int(body.get("n") or 1) > 1 or body.get("logprobs"):
            return "n_or_logprobs"
        temp = body.get("temperature")
        if temp is not None and float(temp) > team.cache_max_temperature:
            return "temperature"
        if not msgs or msgs[-1].get("role") != "user" or message_text(msgs[-1]) is None:
            return "no_text_user_message"
        if not (message_text(msgs[-1]) or "").strip():
            return "empty_query"
        return None

    def build_key(self, team: Team, route_key: str, body: dict[str, Any], prompt_ref: str | None) -> CacheKey:
        msgs = body["messages"]
        system = [message_text(m) for m in msgs if m.get("role") in ("system", "developer")]
        params = {k: body.get(k) for k in NAMESPACE_PARAMS if body.get(k) is not None}
        ns = stable_hash("v1", team.id, route_key, system, prompt_ref, orjson.dumps(params, option=orjson.OPT_SORT_KEYS))
        ctx = stable_hash([(m.get("role"), message_text(m)) for m in msgs[:-1] if m.get("role") not in ("system", "developer")])
        query = (message_text(msgs[-1]) or "").strip()
        qn = normalize_query(query)
        return CacheKey(team_id=team.id, namespace=ns, context_hash=ctx, query=query, query_norm=qn,
                        guard_sig=guard_signature(query), tokens=content_tokens(query),
                        exact_key=exact_key(team.id, ns, ctx, qn), ttl_s=team.cache_ttl_s,
                        threshold=team.cache_threshold)

    async def _embedding(self, key: CacheKey) -> np.ndarray:
        if key.embedding is None:
            if key.pending_embedding is not None:
                key.embedding = await key.pending_embedding
            else:
                key.embedding = await self.embedder.embed(key.query)
        return key.embedding

    async def lookup(self, key: CacheKey) -> CacheHit | None:
        """Exact tier, then semantic tier (sequential; the gateway hot path uses the two halves separately)."""
        return await self.exact_lookup(key) or await self.semantic_lookup(key)

    async def exact_lookup(self, key: CacheKey) -> CacheHit | None:
        raw = await self.r.get(key.exact_key)
        if raw:
            v = orjson.loads(raw)
            return CacheHit("exact", v["response"], v["model"], 1.0, v.get("entry_id"), key.query)
        return None

    async def semantic_lookup(self, key: CacheKey) -> CacheHit | None:
        if key.embedding is None:
            if key.pending_embedding is None and self.embedder.overloaded:
                key.skipped = "embedder_overloaded"
                return None
            if key.pending_embedding is None:
                key.pending_embedding = asyncio.ensure_future(self.embedder.embed(key.query))
            key.embedding = await asyncio.shield(key.pending_embedding)
        rows = await self.pool.fetch(
            "SELECT id, response, model, query_norm, guard_sig, content_tokens, 1 - (embedding <=> $4::vector) AS sim "
            "FROM semantic_cache WHERE team_id = $1 AND namespace = $2 AND context_hash = $3 AND expires_at > now() "
            "ORDER BY embedding <=> $4::vector LIMIT $5",
            uuid.UUID(key.team_id), key.namespace, key.context_hash, vec_literal(key.embedding), self.s.cache_candidates,
        )
        rejected: list[dict[str, Any]] = []
        for r in rows:
            sim = float(r["sim"])
            if sim < key.threshold:
                break
            if r["guard_sig"] != key.guard_sig:
                rejected.append({"id": r["id"], "sim": round(sim, 4), "reason": "entities_or_negation_differ"})
                continue
            diff = token_diff_ratio(r["content_tokens"], key.tokens)
            if diff > self.s.cache_max_token_diff:
                rejected.append({"id": r["id"], "sim": round(sim, 4), "reason": f"content_words_differ:{diff:.2f}"})
                continue
            return CacheHit("semantic", r["response"], r["model"], sim, r["id"], r["query_norm"], rejected)
        if rejected:
            log.info("semantic cache rejected %d near-miss candidates: %s", len(rejected), rejected)
        return None

    async def store(self, key: CacheKey, response: dict[str, Any], model: str) -> int | None:
        if key.embedding is None and key.pending_embedding is None and self.embedder.overloaded:
            return None  # shed load: skipping one cache write is cheaper than queueing more CPU work
        embedding = await self._embedding(key)
        resp = {k: v for k, v in response.items() if k not in ("id", "created", "x_tomato")}
        expires = datetime.now(UTC) + timedelta(seconds=key.ttl_s)
        entry_id = await self.pool.fetchval(
            "INSERT INTO semantic_cache (team_id, namespace, context_hash, query_norm, guard_sig, content_tokens, "
            "embedding, response, model, expires_at) VALUES ($1,$2,$3,$4,$5,$6,$7::vector,$8,$9,$10) RETURNING id",
            uuid.UUID(key.team_id), key.namespace, key.context_hash, key.query_norm, key.guard_sig, key.tokens,
            vec_literal(embedding), resp, model, expires,
        )
        await self.r.set(key.exact_key, orjson.dumps({"response": resp, "model": model, "entry_id": entry_id}), ex=key.ttl_s)
        return entry_id

    # ---- feedback loop: a thumbs-down on a response purges the cache entry behind it ----------------------
    async def link_request(self, request_id: str, entry_id: int | None) -> None:
        if entry_id:
            await self.r.set(f"tomato:cachelink:{request_id}", entry_id, ex=7 * 86400)

    async def purge_for_request(self, request_id: str) -> int | None:
        entry = await self.r.get(f"tomato:cachelink:{request_id}")
        if not entry:
            return None
        await self.purge_entry(int(entry))
        return int(entry)

    async def touch(self, entry_id: int | None) -> None:
        if entry_id:
            await self.pool.execute("UPDATE semantic_cache SET hits = hits + 1 WHERE id = $1", entry_id)

    async def purge_entry(self, entry_id: int) -> bool:
        row = await self.pool.fetchrow(
            "DELETE FROM semantic_cache WHERE id = $1 RETURNING team_id, namespace, context_hash, query_norm", entry_id)
        if row is None:
            return False
        await self.r.delete(exact_key(str(row["team_id"]), row["namespace"], row["context_hash"], row["query_norm"]))
        return True

    async def purge_team(self, team_id: str) -> int:
        n = await self.pool.fetchval(
            "WITH d AS (DELETE FROM semantic_cache WHERE team_id = $1 RETURNING 1) SELECT count(*) FROM d", uuid.UUID(team_id))
        cursor = 0
        while True:
            cursor, keys = await self.r.scan(cursor, match=f"tomato:xc:{team_id}:*", count=500)
            if keys:
                await self.r.delete(*keys)
            if cursor == 0:
                break
        return int(n or 0)

    async def sweep_expired(self) -> int:
        n = await self.pool.fetchval(
            "WITH d AS (DELETE FROM semantic_cache WHERE expires_at < now() RETURNING 1) SELECT count(*) FROM d")
        return int(n or 0)


def hit_response(hit: CacheHit, request_id: str) -> dict[str, Any]:
    resp = dict(hit.response)
    resp["id"] = request_id
    resp["created"] = int(time.time())
    resp.setdefault("object", "chat.completion")
    return resp
