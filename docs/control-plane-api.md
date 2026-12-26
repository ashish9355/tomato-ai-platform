# Control plane API contract (served by `tomato.control.main` on :8001, mounted at `/api` behind Caddy)

Auth: every endpoint except `/api/health` and `/api/auth-mode` requires header `X-Admin-Token: <token>` (401 otherwise), unless the
server runs with `ADMIN_AUTH_DISABLED=true` (evaluation servers with dummy data). Errors: `{"error": {"message", "type", "code"}}`.
Money is INR (floats). Timestamps are ISO-8601 strings (UTC). IDs are UUID strings unless noted.

## Dashboard
- `GET /api/overview?hours=24&team_id=` →
  `{"window_hours", "totals": {requests, errors, error_rate, p50_ms, p95_ms, spend_inr, tokens_in, tokens_out, cache_hits, cache_hit_rate, fallbacks, fallback_rate, p50_overhead_ms, p95_overhead_ms, pii_redactions, blocked},
    "by_team": [{team_id, team_name, requests, errors, error_rate, p50_ms, p95_ms, spend_inr, tokens_in, tokens_out, cache_hits, cache_hit_rate, fallbacks}],
    "by_model": [{model, provider, requests, errors, error_rate, p50_ms, p95_ms, spend_inr}],
    "timeseries": [{bucket, requests, errors, p50_ms, p95_ms, spend_inr, cache_hits}]}`  (bucket = ISO time, 5-min buckets for <=6h, hourly otherwise)

## Teams & keys
- `GET /api/teams?include_eval=false` → `[{id, name, budget_inr, token_budget, budget_period, blocked_topics, default_route, allowed_models, cache_enabled, cache_threshold, cache_ttl_s, cache_max_temperature, pii_restore, pii_redact_output, is_eval, created_at, updated_at, key_count, usage: {spent_inr, tokens, period, period_id, budget_inr, token_budget}}]`
- `POST /api/teams` body `{name, budget_inr?, token_budget?, budget_period?, blocked_topics?, default_route?, rpm?, cache_enabled?, ...}` → `{"team": {...}, "api_key": "tk-...", "key": {...}}` (plaintext key shown once)
- `GET /api/teams/{id}` → team object + `"keys": [...]`
- `PATCH /api/teams/{id}` body: any of the mutable team fields above → team
- `DELETE /api/teams/{id}` → `{"ok": true}`
- `GET /api/teams/{id}/keys` → `[{id, team_id, name, key_prefix, rpm_limit, status, created_at, last_used_at}]`
- `POST /api/teams/{id}/keys` body `{name?, rpm_limit?}` → `{"api_key", "key"}`
- `PATCH /api/keys/{key_id}` body `{rpm_limit?, status?: "active"|"revoked", name?}` → key
- `DELETE /api/keys/{key_id}` → revokes, `{"ok": true}`
- `POST /api/teams/{id}/cache/purge` → `{"purged": n}`

## Routing policies, models, providers
- `GET /api/routes` → `[{id, team_id, team_name, name, strategy, candidates: [model ids], config: {...}}]`
  strategy ∈ `cheapest|fastest|best_quality|ab`; `config` may hold `{"variants": [{"name","model","weight"}], "shadow": {"model", "sample_rate"}, "strict": bool}`
- `POST /api/routes` body `{team_id?: null, name, strategy, candidates, config}` → route
- `PATCH /api/routes/{id}` → route; `DELETE /api/routes/{id}`
- `GET /api/models` → `[{id, provider, enabled, upstream, price_in_inr_per_m, price_out_inr_per_m, quality, tools, json_schema, context, last_resort}]`
- `GET /api/providers` → `{"breakers": {"<provider>": {state: closed|open|half_open, reason, opens, cooldown_s, half_open_in_s, opened_at, changed_at}}, "latency_ms": {"<model>|stream|total": ms}}`
- `POST /api/providers/{name}/breaker` body `{state: "open"|"closed"|"half_open", cooldown_s?}` → same as GET

## Prompt registry
- `GET /api/prompts` → `[{id, team_id, name, description, labels: {"production": 1, "staging": 2}, latest_version, created_at}]`
- `POST /api/prompts` body `{name, description?, team_id?, template: [{role, content}], variables?: [{name, description?, default?}], params?: {temperature?, max_tokens?, response_format?}, notes?}` → prompt (v1 created and labelled production)
- `GET /api/prompts/{id}` → `{..prompt, "versions": [{version, template, variables, params, notes, created_by, created_at}], "labels": {...}, "history": [{label, from_version, to_version, actor, at}]}`
- `POST /api/prompts/{id}/versions` body `{template, variables?, params?, notes?}` → `{"version": n}`
- `POST /api/prompts/{id}/promote` body `{version, label?: "production"}` → `{"ok": true, "label", "version"}` (live instantly, no deploy)
- `POST /api/prompts/{id}/render` body `{version?, label?, variables}` → `{"messages": [...], "params": {...}}`

## Evals
- `GET /api/datasets` → `[{id, name, description, scorer, item_count, created_at}]`
- `POST /api/datasets` body `{name, description?, scorer?: {type: "exact"|"contains"|"json_match", field?}, items: [{variables: {}, expected: any}]}` → dataset
- `GET /api/datasets/{id}` → dataset + `"items": [{id, variables, expected, tags}]`
- `POST /api/datasets/{id}/items` body `{items: [...]}` → `{"added": n}`
- `GET /api/evals` → `[{id, dataset_id, dataset_name, prompt_id, prompt_name, versions, models, status: queued|running|done|failed, progress, total, summary, error, created_at, started_at, finished_at}]`
- `POST /api/evals` body `{dataset_id, prompt_id, versions: [1, 2], models: ["groq/gpt-oss-120b", "gemini/gemini-3.5-flash-lite"]}` → run
- `GET /api/evals/{id}` → run + `"summary": {"cells": [{prompt_version, model, n, passed, accuracy, errors, p50_ms, p95_ms, avg_latency_ms, avg_cost_inr, total_cost_inr, tokens_in, tokens_out}], "best": {prompt_version, model}}` + `"results": [{item_id, prompt_version, model, output, expected, score, passed, latency_ms, cost_inr, tokens_in, tokens_out, served_by, error, trace_id}]`

## Traces
- `GET /api/traces?team_id=&status=&model=&route=&cache=&session_id=&q=&limit=100&before=<iso ts>&hours=24` →
  `[{request_id, ts, team_id, team_name, route, strategy, model, provider, status, http_status, error_code, stream, cache, cache_similarity, fallback, attempt_count, tokens_in, tokens_out, cost_inr, latency_ms, ttft_ms, overhead_ms, prompt_ref, ab_variant, pii_total, session_id, tags, is_shadow}]` (newest first)
- `GET /api/traces/{request_id}` → all of the above plus `requested_model, primary_model, error_message, attempts: [{model, provider, outcome, ms, error?, status?, kind?}], pii_counts: {}, blocked_reason, schema_status, schema_errors: [], tool_errors: [], input_preview, output_preview, tool_calls: [{id, name, arguments}], finish_reason, usage_estimated, chaos`

## Shadow / A-B / cache
- `GET /api/shadow?hours=168` → `{"summary": [{route, primary_model, candidate_model, n, avg_similarity, candidate_wins, primary_wins, ties, candidate_errors, primary_p50_ms, candidate_p50_ms, primary_cost_inr, candidate_cost_inr}], "recent": [{id, created_at, route, primary_model, candidate_model, similarity, judge, primary_latency_ms, candidate_latency_ms, primary_cost_inr, candidate_cost_inr, candidate_error, trace_id}]}`
- `GET /api/ab?hours=168` → `[{route, ab_variant, model, requests, errors, error_rate, p50_ms, p95_ms, avg_cost_inr, feedback_n, feedback_avg}]`
- `GET /api/cache?hours=24` → `{"by_team": [{team_name, lookups, hits_exact, hits_semantic, hit_rate}], "entries": n}`
- `GET /api/audit?limit=100` → `[{id, actor, action, target, details, at}]` (actor `admin`, or `auto-reset` when the sample service undid an old edit)
- `GET /api/health` (no auth) → `{"status": "ok"}`
- `GET /api/auth-mode` (no auth) → `{"login_required": true|false}` (the admin UI skips its login page when false)
