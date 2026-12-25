"""Prometheus metrics (multiprocess-safe: set PROMETHEUS_MULTIPROC_DIR when running several workers)."""
from __future__ import annotations

import os

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest

LAT_BUCKETS = (0.05, 0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5, 8, 13, 20, 30, 60, 120)
OVERHEAD_BUCKETS = (0.001, 0.0025, 0.005, 0.0075, 0.01, 0.015, 0.02, 0.03, 0.04, 0.05, 0.075, 0.1, 0.25, 0.5, 1)

REQUESTS = Counter("tomato_requests_total", "Chat completion requests", ["team", "route", "model", "provider", "status", "cache"])
LATENCY = Histogram("tomato_request_latency_seconds", "End-to-end gateway latency", ["team", "stream"], buckets=LAT_BUCKETS)
TTFT = Histogram("tomato_ttft_seconds", "Time to first token (streaming)", ["team"], buckets=LAT_BUCKETS)
OVERHEAD = Histogram("tomato_gateway_overhead_seconds", "Gateway time excluding provider time", ["stream", "cache"], buckets=OVERHEAD_BUCKETS)
PROVIDER_LATENCY = Histogram("tomato_provider_latency_seconds", "Provider call latency", ["provider", "model"], buckets=LAT_BUCKETS)
PROVIDER_ERRORS = Counter("tomato_provider_errors_total", "Provider call failures", ["provider", "kind"])
FALLBACKS = Counter("tomato_fallbacks_total", "Requests served by a fallback model", ["route", "from_provider", "to_provider"])
SPEND = Counter("tomato_spend_inr_total", "Spend in INR", ["team", "model"])
TOKENS = Counter("tomato_tokens_total", "Tokens", ["team", "model", "direction"])
CACHE = Counter("tomato_cache_requests_total", "Cache lookups", ["team", "result"])
PII = Counter("tomato_pii_redactions_total", "PII values redacted before the provider", ["kind"])
BLOCKED = Counter("tomato_blocked_requests_total", "Requests rejected by policy", ["team", "reason"])
SCHEMA = Counter("tomato_schema_validations_total", "JSON schema validation outcomes", ["result"])
BREAKER_STATE = Gauge("tomato_breaker_state", "Circuit state per provider (0 closed, 1 half-open, 2 open)", ["provider"], multiprocess_mode="max")
TRACE_DROPPED = Counter("tomato_trace_events_dropped_total", "Trace events dropped because the buffer was full")
TRACE_QUEUE = Gauge("tomato_trace_buffer_size", "Pending trace events in the in-process buffer", multiprocess_mode="max")
SHADOW = Counter("tomato_shadow_enqueued_total", "Requests mirrored to a shadow model", ["route"])


def render_metrics() -> tuple[bytes, str]:
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        from prometheus_client import multiprocess

        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        return generate_latest(registry), CONTENT_TYPE_LATEST
    return generate_latest(), CONTENT_TYPE_LATEST
