"""Shared access to teams, API keys and routing policies (used by gateway, control plane and hooks)."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

import asyncpg

from tomato.common.catalog import MICRO_PAISE_PER_INR
from tomato.common.config import get_settings
from tomato.common.keys import display_prefix, generate_key, hash_key

TEAM_COLUMNS = (
    "id, name, budget_inr, token_budget, budget_period, blocked_topics, default_route, allowed_models, cache_enabled, "
    "cache_threshold, cache_ttl_s, cache_max_temperature, pii_restore, pii_redact_output, is_eval, created_at, updated_at"
)
TEAM_MUTABLE = {
    "name", "budget_inr", "token_budget", "budget_period", "blocked_topics", "default_route", "allowed_models",
    "cache_enabled", "cache_threshold", "cache_ttl_s", "cache_max_temperature", "pii_restore", "pii_redact_output",
}


@dataclass
class Team:
    id: str
    name: str
    budget_inr: float | None = None
    token_budget: int | None = None
    budget_period: str = "monthly"
    blocked_topics: list[Any] = field(default_factory=list)
    default_route: str = "default"
    allowed_models: list[str] | None = None
    cache_enabled: bool = True
    cache_threshold: float = 0.92
    cache_ttl_s: int = 3600
    cache_max_temperature: float = 1.0
    pii_restore: bool = True
    pii_redact_output: bool = False
    is_eval: bool = False

    @property
    def budget_micro(self) -> int | None:
        return None if self.budget_inr is None else int(round(self.budget_inr * MICRO_PAISE_PER_INR))

    @classmethod
    def from_row(cls, r: asyncpg.Record | dict) -> Team:
        return cls(
            id=str(r["id"]),
            name=r["name"],
            budget_inr=float(r["budget_inr"]) if r["budget_inr"] is not None else None,
            token_budget=int(r["token_budget"]) if r["token_budget"] is not None else None,
            budget_period=r["budget_period"],
            blocked_topics=list(r["blocked_topics"] or []),
            default_route=r["default_route"],
            allowed_models=list(r["allowed_models"]) if r["allowed_models"] is not None else None,
            cache_enabled=r["cache_enabled"],
            cache_threshold=float(r["cache_threshold"]),
            cache_ttl_s=int(r["cache_ttl_s"]),
            cache_max_temperature=float(r["cache_max_temperature"]),
            pii_restore=r["pii_restore"],
            pii_redact_output=r["pii_redact_output"],
            is_eval=r["is_eval"],
        )


@dataclass
class KeyInfo:
    key_id: str
    key_prefix: str
    name: str
    rpm_limit: int
    team: Team


@dataclass
class Route:
    name: str
    strategy: str
    candidates: list[str]
    config: dict[str, Any]
    team_id: str | None = None
    id: str | None = None


def team_to_dict(r: asyncpg.Record) -> dict[str, Any]:
    d = dict(r)
    d["id"] = str(d["id"])
    if d.get("budget_inr") is not None:
        d["budget_inr"] = float(d["budget_inr"])
    for k in ("created_at", "updated_at"):
        if d.get(k) is not None:
            d[k] = d[k].isoformat()
    return d


async def create_key(conn: asyncpg.Connection | asyncpg.Pool, team_id: str, name: str = "default", rpm: int | None = None) -> tuple[str, dict]:
    key = generate_key()
    row = await conn.fetchrow(
        "INSERT INTO api_keys (team_id, name, key_prefix, key_hash, rpm_limit) VALUES ($1, $2, $3, $4, $5) "
        "RETURNING id, team_id, name, key_prefix, rpm_limit, status, created_at",
        uuid.UUID(str(team_id)), name, display_prefix(key), hash_key(key), rpm,
    )
    d = dict(row)
    d["id"], d["team_id"], d["created_at"] = str(d["id"]), str(d["team_id"]), d["created_at"].isoformat()
    return key, d


async def create_team(
    pool: asyncpg.Pool,
    name: str | None = None,
    *,
    rpm: int | None = None,
    budget_inr: float | None = None,
    token_budget: int | None = None,
    blocked_topics: list[Any] | None = None,
    is_eval: bool = False,
    key_name: str = "default",
    **extra: Any,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """Create a team plus its first API key. Returns (team, plaintext_key, key_row)."""
    name = name or f"team-{uuid.uuid4().hex[:8]}"
    cols = {"name": name, "budget_inr": budget_inr, "token_budget": token_budget,
            "blocked_topics": list(blocked_topics or []), "is_eval": is_eval}
    for k, v in extra.items():
        if k in TEAM_MUTABLE and v is not None:
            cols[k] = v
    names = list(cols)
    placeholders = ", ".join(f"${i + 1}" for i in range(len(names)))
    async with pool.acquire() as conn, conn.transaction():
        trow = await conn.fetchrow(
            f"INSERT INTO teams ({', '.join(names)}) VALUES ({placeholders}) RETURNING {TEAM_COLUMNS}",
            *[cols[n] for n in names],
        )
        key, krow = await create_key(conn, str(trow["id"]), key_name, rpm)
    return team_to_dict(trow), key, krow


async def fetch_key(pool: asyncpg.Pool, key_hash: str) -> KeyInfo | None:
    row = await pool.fetchrow(
        f"SELECT k.id AS key_id, k.key_prefix, k.name AS key_name, k.rpm_limit, k.status, "
        f"{', '.join('t.' + c.strip() for c in TEAM_COLUMNS.split(','))} "
        "FROM api_keys k JOIN teams t ON t.id = k.team_id WHERE k.key_hash = $1",
        key_hash,
    )
    if row is None or row["status"] != "active":
        return None
    return KeyInfo(
        key_id=str(row["key_id"]),
        key_prefix=row["key_prefix"],
        name=row["key_name"],
        rpm_limit=int(row["rpm_limit"] or get_settings().default_rpm),
        team=Team.from_row(row),
    )


async def fetch_routes(pool: asyncpg.Pool) -> list[Route]:
    rows = await pool.fetch("SELECT id, team_id, name, strategy, candidates, config FROM routes")
    return [
        Route(
            id=str(r["id"]),
            team_id=str(r["team_id"]) if r["team_id"] else None,
            name=r["name"],
            strategy=r["strategy"],
            candidates=list(r["candidates"] or []),
            config=dict(r["config"] or {}),
        )
        for r in rows
    ]


async def ensure_platform_team(pool: asyncpg.Pool) -> str:
    """The internal 'platform' team owns the key used by evals, shadow traffic and the topic LLM check."""
    s = get_settings()
    row = await pool.fetchrow("SELECT id FROM teams WHERE name = 'platform'")
    if row is None:
        row = await pool.fetchrow(
            "INSERT INTO teams (name, cache_enabled) VALUES ('platform', false) "
            "ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING id"
        )
    team_id = str(row["id"])
    h = hash_key(s.platform_api_key)
    await pool.execute(
        "INSERT INTO api_keys (team_id, name, key_prefix, key_hash, rpm_limit) VALUES ($1, 'platform', $2, $3, 100000) "
        "ON CONFLICT (key_hash) DO NOTHING",
        uuid.UUID(team_id), display_prefix(s.platform_api_key), h,
    )
    return team_id
