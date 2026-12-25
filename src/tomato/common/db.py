"""asyncpg pool + tiny SQL migration runner."""
from __future__ import annotations

import json
import logging
from pathlib import Path

import asyncpg

from tomato.common.config import get_settings

log = logging.getLogger(__name__)

_MIGRATION_LOCK = 72_000_001


async def _init_conn(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    await conn.set_type_codec("json", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    try:
        await conn.execute("SET hnsw.iterative_scan = 'relaxed_order'")
    except Exception:  # pgvector < 0.8
        pass


async def create_pool(min_size: int = 2, max_size: int = 20) -> asyncpg.Pool:
    return await asyncpg.create_pool(
        get_settings().database_url, min_size=min_size, max_size=max_size, init=_init_conn, command_timeout=30
    )


async def migrate(pool: asyncpg.Pool) -> None:
    mdir = Path(get_settings().migrations_dir)
    files = sorted(mdir.glob("*.sql"))
    async with pool.acquire() as conn:
        await conn.execute("SELECT pg_advisory_lock($1)", _MIGRATION_LOCK)
        try:
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied_at timestamptz DEFAULT now())"
            )
            done = {r["name"] for r in await conn.fetch("SELECT name FROM schema_migrations")}
            for f in files:
                if f.name in done:
                    continue
                log.info("applying migration %s", f.name)
                async with conn.transaction():
                    await conn.execute(f.read_text(encoding="utf-8"))
                    await conn.execute("INSERT INTO schema_migrations(name) VALUES ($1)", f.name)
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", _MIGRATION_LOCK)


def vec_literal(v) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in v) + "]"
