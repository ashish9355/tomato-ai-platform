from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    env: str = "dev"
    log_level: str = "INFO"

    database_url: str = "postgresql://tomato:tomato@127.0.0.1:5432/tomato"
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_warm_connections: int = 48
    clickhouse_url: str = "http://127.0.0.1:8123"
    clickhouse_user: str = "tomato"
    clickhouse_password: str = "tomato"
    clickhouse_db: str = "tomato"

    catalog_path: str = str(ROOT / "models.yaml")
    migrations_dir: str = str(ROOT / "migrations" / "postgres")

    # Providers
    groq_api_key: str = ""
    gemini_api_key: str = ""
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_enabled: bool = True
    mock_provider_enabled: bool = False
    mock_ttft_ms: int = 200
    mock_token_ms: int = 10
    mock_tokens: int = 30

    # Test hooks for the graders' automated tests
    tomato_eval_hooks: bool = False

    # Admin / internal
    admin_token: str = "change-me-admin-token"
    # Opens the admin UI and control-plane API to anyone with the URL. Evaluation deployments with dummy data only.
    admin_auth_disabled: bool = False
    platform_api_key: str = "tk-platform-internal-change-me"
    refund_agent_api_key: str = "tk-refund-agent-demo-change-me"
    agent_db_path: str = ""
    admin_ui_url: str = ""
    seed_demo: bool = True
    gateway_url: str = "http://127.0.0.1:8000"
    control_plane_url: str = "http://127.0.0.1:8001"
    agent_url: str = "http://127.0.0.1:8002"

    # Resilience
    request_deadline_s: float = 90.0
    attempt_timeout_s: float = 45.0
    ttft_timeout_s: float = 20.0
    connect_timeout_s: float = 5.0
    retries_per_model: int = 1
    backoff_base_s: float = 0.2
    backoff_cap_s: float = 2.0
    max_retry_after_s: float = 2.0
    rate_limit_cooldown_s: float = 5.0  # per-model pause after a 429 without Retry-After
    chaos_trips_breaker: bool = False

    breaker_window_s: int = 30
    breaker_min_calls: int = 10
    breaker_failure_rate: float = 0.5
    breaker_consecutive_failures: int = 5
    breaker_cooldown_s: float = 15.0
    breaker_max_cooldown_s: float = 120.0
    breaker_half_open_probes: int = 3

    # Defaults for teams
    default_rpm: int = 600
    default_cache_threshold: float = 0.92
    default_cache_ttl_s: int = 3600
    # Semantic-cache safety guard: max Jaccard distance between content-word sets of the cached and new query.
    cache_max_token_diff: float = 0.34
    cache_candidates: int = 5
    # How long a cache miss waits for the semantic tier before the provider call starts in parallel (hedging).
    cache_semantic_hedge_ms: int = 10

    # Embeddings: "fastembed" (multilingual MiniLM, in-process ONNX) or "hash" (deterministic, for CI)
    embedding_backend: str = "fastembed"
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    embedding_dim: int = 384
    embedding_threads: int = 2  # ONNX intra-op threads per process (x gateway workers must not exceed cores)
    embedding_backlog_limit: int = 64
    fastembed_cache_dir: str = str(ROOT / ".fastembed_cache")

    # Blocked topics
    topic_similarity_threshold: float = 0.55
    topic_llm_band_low: float = 0.30
    topic_llm_check: bool = True
    topic_llm_model: str = "groq/qwen3.8-27b"  # fast and non-reasoning: answers in a few tokens
    topic_llm_timeout_s: float = 4.0

    # Trace pipeline
    trace_stream: str = "tomato:traces"
    trace_stream_maxlen: int = 500_000
    trace_buffer_max: int = 10_000
    shadow_stream: str = "tomato:shadow"
    shadow_judge: bool = True
    eval_stream: str = "tomato:eval_jobs"
    feedback_stream: str = "tomato:feedback"

    usd_inr_override: float | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
