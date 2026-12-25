import os

# Deterministic, offline settings for unit tests (env vars take precedence over .env).
os.environ.setdefault("EMBEDDING_BACKEND", "hash")
os.environ.setdefault("MOCK_PROVIDER_ENABLED", "true")
os.environ.setdefault("OLLAMA_ENABLED", "false")
os.environ.setdefault("GROQ_API_KEY", "")
os.environ.setdefault("GEMINI_API_KEY", "")
os.environ.setdefault("TEST_REDIS_URL", "redis://127.0.0.1:6379/15")

import pytest  # noqa: E402
import redis.asyncio as aioredis  # noqa: E402

from tomato.common.catalog import Catalog  # noqa: E402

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
