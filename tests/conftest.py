import os
import uuid

# Deterministic, offline settings for unit tests (env vars take precedence over .env).
os.environ.setdefault("EMBEDDING_BACKEND", "hash")
os.environ.setdefault("MOCK_PROVIDER_ENABLED", "true")
os.environ.setdefault("OLLAMA_ENABLED", "false")
os.environ.setdefault("GROQ_API_KEY", "")
os.environ.setdefault("GEMINI_API_KEY", "")
os.environ.setdefault("TEST_REDIS_URL", "redis://127.0.0.1:6379/15")
os.environ.setdefault("TEST_DATABASE_URL", "postgresql://tomato:tomato@127.0.0.1:5432/postgres")

import asyncpg  # noqa: E402
import pytest  # noqa: E402
import redis.asyncio as aioredis  # noqa: E402

from tomato.common.catalog import Catalog  # noqa: E402
from tomato.common.config import get_settings  # noqa: E402
from tomato.common.db import create_pool, migrate  # noqa: E402

CATALOG_DATA = {
    "usd_inr": 85.0,
    "providers": {"alpha": {"type": "mock"}, "beta": {"type": "mock"}, "local": {"type": "mock"}},
    "models": [
        {"id": "alpha/big", "provider": "alpha", "upstream": "big", "price_in_usd": 1.0, "price_out_usd": 4.0,
         "quality": 0.9, "ttft_ms_prior": 900, "json_schema": True},
        {"id": "alpha/small", "provider": "alpha", "upstream": "small", "price_in_usd": 0.05, "price_out_usd": 0.1,
         "quality": 0.5, "ttft_ms_prior": 150},
        {"id": "beta/mid", "provider": "beta", "upstream": "mid", "price_in_usd": 0.3, "price_out_usd": 0.6,
         "quality": 0.75, "ttft_ms_prior": 400, "aliases": ["mid"]},
        {"id": "beta/notools", "provider": "beta", "upstream": "notools", "price_in_usd": 0.01, "price_out_usd": 0.01,
         "quality": 0.2, "ttft_ms_prior": 100, "tools": False},
        {"id": "local/tiny", "provider": "local", "upstream": "tiny", "price_in_usd": 0.0, "price_out_usd": 0.0,
         "quality": 0.3, "ttft_ms_prior": 50, "last_resort": True},
    ],
}


@pytest.fixture
def catalog() -> Catalog:
    return Catalog(CATALOG_DATA)


@pytest.fixture
async def redis():
    r = aioredis.from_url(os.environ["TEST_REDIS_URL"], decode_responses=True)
    try:
        await r.ping()
    except Exception:
        await r.aclose()
        pytest.skip("redis not available")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


@pytest.fixture
async def pg_pool(monkeypatch):
    """Pool on a throw-away, fully migrated database."""
    url = os.environ["TEST_DATABASE_URL"]
    try:
        server = await asyncpg.connect(url, timeout=3)
    except (OSError, TimeoutError, asyncpg.PostgresError):
        pytest.skip("postgres not available")
    name = f"tomato_test_{uuid.uuid4().hex[:8]}"
    await server.execute(f"CREATE DATABASE {name}")
    monkeypatch.setattr(get_settings(), "database_url", f"{url.rsplit('/', 1)[0]}/{name}")
    pool = await create_pool(min_size=1, max_size=4)
    await migrate(pool)
    yield pool
    await pool.close()
    await server.execute(f"DROP DATABASE {name}")
    await server.close()
