-- Tomato control plane schema
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS teams (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name             text NOT NULL UNIQUE,
    budget_inr       numeric(14, 4),            -- NULL = unlimited
    token_budget     bigint,                    -- NULL = unlimited
    budget_period    text NOT NULL DEFAULT 'monthly' CHECK (budget_period IN ('daily', 'monthly', 'total')),
    blocked_topics   jsonb NOT NULL DEFAULT '[]'::jsonb,
    default_route    text NOT NULL DEFAULT 'default',
    allowed_models   jsonb,                     -- NULL = every enabled model
    cache_enabled    boolean NOT NULL DEFAULT true,
    cache_threshold  real NOT NULL DEFAULT 0.92,
    cache_ttl_s      integer NOT NULL DEFAULT 3600,
    cache_max_temperature real NOT NULL DEFAULT 1.0,
    pii_restore      boolean NOT NULL DEFAULT true,
    pii_redact_output boolean NOT NULL DEFAULT false,
    is_eval          boolean NOT NULL DEFAULT false,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS api_keys (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    team_id      uuid NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    name         text NOT NULL DEFAULT 'default',
    key_prefix   text NOT NULL,
    key_hash     text NOT NULL UNIQUE,
    rpm_limit    integer,
    status       text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz
);
CREATE INDEX IF NOT EXISTS api_keys_team ON api_keys(team_id);

-- Routing policies. team_id NULL = global policy; a team policy with the same name overrides it.
CREATE TABLE IF NOT EXISTS routes (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    team_id     uuid REFERENCES teams(id) ON DELETE CASCADE,
    name        text NOT NULL,
    strategy    text NOT NULL DEFAULT 'best_quality' CHECK (strategy IN ('cheapest', 'fastest', 'best_quality', 'ab')),
    candidates  jsonb NOT NULL DEFAULT '[]'::jsonb,  -- [] = every enabled model
    config      jsonb NOT NULL DEFAULT '{}'::jsonb,  -- retries, timeouts, ab variants, shadow
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS routes_team_name
    ON routes (COALESCE(team_id, '00000000-0000-0000-0000-000000000000'::uuid), name);

-- Prompt registry
CREATE TABLE IF NOT EXISTS prompts (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    team_id     uuid REFERENCES teams(id) ON DELETE CASCADE,
    name        text NOT NULL,
    description text NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS prompts_team_name
    ON prompts (COALESCE(team_id, '00000000-0000-0000-0000-000000000000'::uuid), name);

CREATE TABLE IF NOT EXISTS prompt_versions (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    prompt_id   uuid NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
    version     integer NOT NULL,
    template    jsonb NOT NULL,                  -- [{"role": "...", "content": "jinja template"}]
    variables   jsonb NOT NULL DEFAULT '[]'::jsonb,
    params      jsonb NOT NULL DEFAULT '{}'::jsonb, -- temperature, max_tokens, response_format, model
    notes       text NOT NULL DEFAULT '',
    created_by  text NOT NULL DEFAULT 'admin',
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (prompt_id, version)
);

CREATE TABLE IF NOT EXISTS prompt_labels (
    prompt_id  uuid NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
    label      text NOT NULL,
    version    integer NOT NULL,
    updated_by text NOT NULL DEFAULT 'admin',
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (prompt_id, label)
);

CREATE TABLE IF NOT EXISTS prompt_label_history (
    id           bigserial PRIMARY KEY,
    prompt_id    uuid NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
    label        text NOT NULL,
    from_version integer,
    to_version   integer NOT NULL,
    actor        text NOT NULL DEFAULT 'admin',
    at           timestamptz NOT NULL DEFAULT now()
);

-- Evals
CREATE TABLE IF NOT EXISTS datasets (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL UNIQUE,
    description text NOT NULL DEFAULT '',
    scorer      jsonb NOT NULL DEFAULT '{"type": "exact"}'::jsonb,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS dataset_items (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    dataset_id  uuid NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    variables   jsonb NOT NULL DEFAULT '{}'::jsonb,
    expected    jsonb NOT NULL,
    tags        jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS dataset_items_ds ON dataset_items(dataset_id);

CREATE TABLE IF NOT EXISTS eval_runs (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    dataset_id  uuid NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    prompt_id   uuid NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
    versions    jsonb NOT NULL,
    models      jsonb NOT NULL,
    status      text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed')),
    progress    integer NOT NULL DEFAULT 0,
    total       integer NOT NULL DEFAULT 0,
    summary     jsonb,
    error       text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    started_at  timestamptz,
    finished_at timestamptz
);

CREATE TABLE IF NOT EXISTS eval_results (
    id             bigserial PRIMARY KEY,
    run_id         uuid NOT NULL REFERENCES eval_runs(id) ON DELETE CASCADE,
    item_id        uuid NOT NULL REFERENCES dataset_items(id) ON DELETE CASCADE,
    prompt_version integer NOT NULL,
    model          text NOT NULL,
    output         text,
    score          real NOT NULL DEFAULT 0,
    passed         boolean NOT NULL DEFAULT false,
    latency_ms     integer,
    cost_inr       numeric(14, 6) NOT NULL DEFAULT 0,
    tokens_in      integer NOT NULL DEFAULT 0,
    tokens_out     integer NOT NULL DEFAULT 0,
    served_by      text,
    error          text,
    trace_id       text,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS eval_results_run ON eval_results(run_id);

-- Shadow traffic comparisons
CREATE TABLE IF NOT EXISTS shadow_results (
    id                   bigserial PRIMARY KEY,
    route                text NOT NULL,
    team_id              uuid,
    trace_id             text,
    primary_model        text NOT NULL,
    candidate_model      text NOT NULL,
    primary_latency_ms   integer,
    candidate_latency_ms integer,
    primary_cost_inr     numeric(14, 6),
    candidate_cost_inr   numeric(14, 6),
    similarity           real,
    judge                text,         -- primary | candidate | tie | n/a
    candidate_error      text,
    created_at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS shadow_results_route ON shadow_results(route, created_at);

-- Semantic cache (per-team isolation enforced by WHERE team_id = $x on every lookup)
CREATE TABLE IF NOT EXISTS semantic_cache (
    id             bigserial PRIMARY KEY,
    team_id        uuid NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    namespace      text NOT NULL,
    context_hash   text NOT NULL,
    query_norm     text NOT NULL,
    guard_sig      text NOT NULL,
    content_tokens text[] NOT NULL,
    embedding      vector(384) NOT NULL,
    response       jsonb NOT NULL,
    model          text NOT NULL,
    hits           integer NOT NULL DEFAULT 0,
    created_at     timestamptz NOT NULL DEFAULT now(),
    expires_at     timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS semantic_cache_lookup ON semantic_cache (team_id, namespace, context_hash, expires_at);
CREATE INDEX IF NOT EXISTS semantic_cache_hnsw ON semantic_cache USING hnsw (embedding vector_cosine_ops);

-- Daily usage rollup (written by the trace worker; source of truth for invoices)
CREATE TABLE IF NOT EXISTS usage_daily (
    team_id    uuid NOT NULL,
    day        date NOT NULL,
    model      text NOT NULL,
    requests   bigint NOT NULL DEFAULT 0,
    tokens_in  bigint NOT NULL DEFAULT 0,
    tokens_out bigint NOT NULL DEFAULT 0,
    cost_micro bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (team_id, day, model)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id      bigserial PRIMARY KEY,
    actor   text NOT NULL,
    action  text NOT NULL,
    target  text NOT NULL,
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    at      timestamptz NOT NULL DEFAULT now()
);
