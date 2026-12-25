CREATE TABLE IF NOT EXISTS traces
(
    request_id       String,
    ts               DateTime64(3, 'UTC'),
    team_id          String,
    team_name        LowCardinality(String),
    key_id           String,
    key_prefix       String,
    route            LowCardinality(String),
    strategy         LowCardinality(String),
    requested_model  String,
    primary_model    LowCardinality(String),
    model            LowCardinality(String),
    provider         LowCardinality(String),
    status           LowCardinality(String),
    http_status      UInt16,
    error_code       LowCardinality(String),
    error_message    String,
    stream           UInt8,
    cache            LowCardinality(String),
    cache_reason     LowCardinality(String),
    cache_similarity Nullable(Float32),
    cached_tokens    UInt32,
    fallback         UInt8,
    attempts         String,
    attempt_count    UInt8,
    tokens_in        UInt32,
    tokens_out       UInt32,
    cost_micro       UInt64,
    latency_ms       Float32,
    ttft_ms          Nullable(Float32),
    provider_ms      Float32,
    overhead_ms      Nullable(Float32),
    pii_counts       String,
    pii_total        UInt16,
    blocked_reason   String,
    prompt_ref       LowCardinality(String),
    ab_variant       LowCardinality(String),
    schema_status    LowCardinality(String),
    schema_errors    String,
    tool_errors      String,
    session_id       String,
    tags             Array(String),
    input_preview    String,
    output_preview   String,
    tool_calls       String,
    finish_reason    LowCardinality(String),
    is_shadow        UInt8,
    usage_estimated  UInt8,
    chaos            String,
    INDEX idx_request_id request_id TYPE bloom_filter GRANULARITY 4,
    INDEX idx_session session_id TYPE bloom_filter GRANULARITY 4
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(ts)
ORDER BY (ts, request_id)
TTL toDateTime(ts) + INTERVAL 90 DAY
SETTINGS non_replicated_deduplication_window = 1000;

CREATE TABLE IF NOT EXISTS feedback
(
    request_id String,
    team_id    String,
    ts         DateTime64(3, 'UTC'),
    score      Float32,
    label      LowCardinality(String),
    comment    String
)
ENGINE = MergeTree
ORDER BY (ts, request_id)
TTL toDateTime(ts) + INTERVAL 180 DAY;
