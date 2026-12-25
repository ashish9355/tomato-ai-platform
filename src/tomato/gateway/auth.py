"""API-key authentication on the hot path: sha256(key) -> KeyInfo, cached in-process.

Positive entries live 30 s, negative ones 5 s (so a burst of bad keys can't hammer Postgres). The control plane
publishes an invalidation on any key/team change, so revocations and budget edits apply within milliseconds.
"""
from __future__ import annotations

import time

import asyncpg

from tomato.common.keys import hash_key
from tomato.common.teamstore import KeyInfo, fetch_key
from tomato.gateway.errors import unauthorized

POS_TTL = 30.0
NEG_TTL = 5.0
MAX_ENTRIES = 50_000


class KeyAuth:
    def __init__(self, pool: asyncpg.Pool):
        self.pool = pool
        self._cache: dict[str, tuple[float, KeyInfo | None]] = {}

    def invalidate(self) -> None:
        self._cache.clear()

    async def lookup(self, raw_key: str) -> KeyInfo | None:
        h = hash_key(raw_key)
        now = time.monotonic()
        hit = self._cache.get(h)
        if hit and hit[0] > now:
            return hit[1]
        ki = await fetch_key(self.pool, h)
        if len(self._cache) >= MAX_ENTRIES:
            self._cache.clear()
        self._cache[h] = (now + (POS_TTL if ki else NEG_TTL), ki)
        return ki

    async def authenticate(self, authorization: str | None, x_api_key: str | None = None) -> KeyInfo:
        raw = None
        if authorization:
            scheme, _, token = authorization.strip().partition(" ")
            raw = token.strip() if scheme.lower() == "bearer" else None
        raw = raw or (x_api_key or "").strip() or None
        if not raw:
            raise unauthorized()
        ki = await self.lookup(raw)
        if ki is None:
            raise unauthorized("Invalid or revoked API key.")
        return ki
