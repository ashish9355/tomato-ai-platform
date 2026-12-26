# Architecture

Tomato AI Platform is an OpenAI-compatible gateway between Tomato's product teams and their LLM providers, plus the
control plane, workers and tools around it. This file covers the structure, the data model and the main trade-offs. The
[README](README.md) covers setup, usage and the detailed walkthrough answers.

1. [Services](#1-services)
2. [Life of a request](#2-life-of-a-request)
3. [Data model](#3-data-model)
4. [Trade-offs](#4-trade-offs)
5. [When something fails](#5-when-something-fails)
6. [Scaling and known limits](#6-scaling-and-known-limits)

## 1. Services

```mermaid
flowchart LR
  T["Product teams<br/>(OpenAI SDK)"] --> W
  B["Browser"] --> W
  W["Caddy<br/>one public port + admin UI"]
  W -- "/v1, /api/eval" --> G["Gateway<br/>(data plane)"]
  W -- "/api" --> C["Control plane"]
  W -- "/agent" --> A["Refund agent"]
  W -- "/mcp" --> M["MCP server"]
  A -- "team key" --> G

  G --> P1["Groq"]
  G --> P2["Google Gemini"]
  G --> P3["Ollama<br/>(local last resort)"]

  G <-- "limits, budgets,<br/>exact cache, breaker" --> R[("Redis")]
  G <-- "keys, routes, prompts,<br/>semantic cache" --> D[("Postgres<br/>+ pgvector")]
  G -. "traces, feedback, shadow copies" .-> S[["Redis Streams"]]

  S --> TW["Trace worker"]
  TW --> CH[("ClickHouse")]
  TW -- "daily usage" --> D
  S --> J["Jobs worker<br/>evals, shadow, cleanup"]
  J --> G
  J --> D

  C --> D
  C --> CH
  C -. "config changed (pub/sub)" .-> G
  M --> D
  M --> CH
```

| Service | Responsibility | Code |
|---|---|---|
| Gateway | The only service on the request path: auth, guardrails, routing, limits, cache, provider calls, streaming | `src/tomato/gateway/` |
| Control plane | Admin API: teams, keys, budgets, routes, prompts, evals, analytics | `src/tomato/control/` |
| Trace worker | Moves trace events from the queue to ClickHouse and adds up daily usage | `src/tomato/workers/trace_worker.py` |
| Jobs worker | Runs evals, compares shadow traffic, deletes expired cache entries | `src/tomato/workers/jobs_worker.py` |
| Refund agent | Reference app with five tools; it reaches models only through the gateway | `src/tomato/agent/` |
| MCP server | Nine read-only tools over the platform's data | `src/tomato/mcp_server/` |
| Admin UI | React app, served by Caddy | `admin-ui/` |
| Sample traffic | Evaluation server only: real, tagged requests so that no page is empty | `src/tomato/workers/sample_traffic.py` |

All Python services share one code base and one Docker image. `docker-compose.yml` runs them together with Postgres, Redis,
ClickHouse, Ollama, Prometheus and Grafana.

## 2. Life of a request

`POST /v1/chat/completions` passes these stages in order (`src/tomato/gateway/api/chat.py`):

| # | Stage | Store it needs |
|---|---|---|
| 1 | Check the API key | in-process cache, else Postgres |
| 2 | Fill in the registry prompt, if the request names one | in-process cache, else Postgres |
| 3 | Replace personal data with placeholders such as `[PHONE_1]` | - |
| 4 | Blocked topics: keywords, then embedding similarity, then a small model for unclear cases | - |
| 5 | Plan the route: an ordered list of candidate models | in-process |
| 6 | Requests per minute and budget, reserved in one atomic step | Redis (one Lua call) |
| 7 | Exact cache, then semantic cache | Redis, then Postgres (pgvector) |
| 8 | Call the provider; on failure retry or move to the next candidate | - |
| 9 | Check the JSON schema and repair the answer once if needed | - |
| 10 | Put the original personal data back and answer | - |

**The hot path ends when the answer is decided.** Booking the real cost, writing the cache, the trace and the shadow copy
happen afterwards in the background. If the trace queue is full, events are dropped and counted; a request never waits for
them. The gateway never calls the control plane or ClickHouse.

**Configuration changes** go the other way: the control plane writes Postgres and publishes `tomato:invalidate`, and every
gateway process reloads. That is how a prompt is promoted without a deploy.

## 3. Data model

### 3.1 Postgres: configuration, results and the semantic cache

```mermaid
erDiagram
  teams ||--o{ api_keys : has
  teams ||--o{ semantic_cache : "own entries"
  teams |o--o{ routes : "own or global"
  teams |o--o{ prompts : "own or global"
  teams ||--o{ usage_daily : "per day and model"
  prompts ||--o{ prompt_versions : has
  prompts ||--o{ prompt_labels : "label to version"
  prompts ||--o{ prompt_label_history : "every move"
  datasets ||--o{ dataset_items : has
  datasets ||--o{ eval_runs : "used by"
  prompts ||--o{ eval_runs : "tested by"
  eval_runs ||--o{ eval_results : has
  dataset_items ||--o{ eval_results : "scored in"

  teams {
    uuid id PK
    text name UK
    numeric budget_inr
    bigint token_budget
    text budget_period
    jsonb blocked_topics
    text default_route
    jsonb allowed_models
    real cache_threshold
    int cache_ttl_s
  }
  api_keys {
    uuid id PK
    uuid team_id FK
    text key_hash UK
    text key_prefix
    int rpm_limit
    text status
  }
  routes {
    uuid id PK
    uuid team_id FK
    text name
    text strategy
    jsonb candidates
    jsonb config
  }
  prompts {
    uuid id PK
    uuid team_id FK
    text name
  }
  prompt_versions {
    uuid prompt_id FK
    int version
    jsonb template
    jsonb variables
    jsonb params
  }
  prompt_labels {
    uuid prompt_id FK
    text label
    int version
  }
  semantic_cache {
    bigint id PK
    uuid team_id FK
    text namespace
    text context_hash
    text guard_sig
    vector embedding
    jsonb response
    timestamptz expires_at
  }
  usage_daily {
    uuid team_id
    date day
    text model
    bigint tokens_in
    bigint tokens_out
    bigint cost_micro
  }
  eval_runs {
    uuid id PK
    jsonb versions
    jsonb models
    text status
    jsonb summary
  }
  eval_results {
    uuid run_id FK
    uuid item_id FK
    int prompt_version
    text model
    boolean passed
    int latency_ms
    numeric cost_inr
    text trace_id
  }
```

Three more tables stand alone: `shadow_results` (live answer against candidate answer), `audit_log` (admin changes) and
`trace_batches` (which trace batches were already counted). The full schema is in
[`migrations/postgres/`](migrations/postgres/).

* **API keys are stored as SHA-256 hashes.** The key itself is shown once, when it is created.
* **`team_id` is empty for global routes and prompts.** A team's own entry with the same name wins.
* **A prompt version never changes.** Promoting a prompt only moves a label, so a rollback is one click.
* **Money is a whole number** of micro-paise (₹1 = 100,000,000), so small amounts add up without rounding errors.

### 3.2 ClickHouse: traces

| Table | One row per | Main columns | Kept |
|---|---|---|---|
| `traces` | request | team, route, model, provider, status, attempts, tokens, cost, latency, time to first token, gateway overhead, time per stage, cache result, fallback, PII counts, prompt version, A/B variant, session, tags | 90 days |
| `feedback` | feedback call | request id, team, score, label | 180 days |

Previews of questions and answers are stored with personal data already removed.

### 3.3 Redis: fast shared state

| Key | Content |
|---|---|
| `tomato:rpm:<key id>` | Requests of the last minute |
| `tomato:spend:<team id>:<period>` | Cost and tokens spent in the current budget period |
| `tomato:xc:<team id>:...` | Exact cache |
| `tomato:cachelink:<request id>` | Which cache entry answered a request, so that bad feedback can delete it |
| `tomato:cb:<provider>` | Circuit breaker state, with recent calls and failures |
| `tomato:latency` | Moving average of each model's speed, for the `fastest` strategy |
| Streams `tomato:traces`, `:feedback`, `:shadow`, `:eval_jobs` | Work for the two workers |
| Channel `tomato:invalidate` | "Configuration changed" messages |

If Redis loses the spend counters, they are rebuilt from `usage_daily`.

## 4. Trade-offs

| Decision | Why | What it costs |
|---|---|---|
| A gateway service instead of a client library | One place for keys, limits, guardrails and traces, in any language | One extra network hop (measured overhead p95 28 ms at 50 streams) and a service that must stay up |
| Python for the gateway | One language for the gateway, workers and embeddings; quick to build | CPU work competes with requests, so embeddings are limited and raced against the provider |
| Postgres with pgvector instead of a separate vector database | One system less; the team filter and the vector search are one query | Will need partitioning or replicas when the cache grows large |
| Redis for limits and budgets | One atomic script checks and reserves, across all gateway processes | Without Redis, requests are refused, because unlimited spending would be worse |
| Reserve the estimated cost first, book the real cost later | Parallel requests see each other's cost without a database call | A budget can be exceeded by about one request |
| ClickHouse for traces | Dashboard queries over many rows stay fast | One more database to run |
| Redis Streams instead of Kafka | Already there; enough for one machine | Memory limits the queue. Events can arrive twice, so writes are safe to repeat |
| Strict cache rules: same numbers, same negation, similar words, same earlier messages | A wrong answer is worse than a missed hit | Fewer semantic hits |
| A rate limit (429) pauses one model and never opens the breaker | A used-up quota is not an outage | Each gateway process finds out for itself |
| Streams can change provider only before the first token | The client never sees two answers mixed | A failure later in the stream reaches the client as an error |
| Schema problems are repaired once | Fixes most bad JSON at a known cost | A second failure returns an error |
| Personal data is found by patterns, not by a model | Fast, predictable, and it works for Hindi digits and number words | Names and addresses are not detected |
| Shadow traffic runs after the answer | No extra waiting for users | The sampled requests are paid for twice |
| Refund rules are code, not prompt text | A model mistake cannot pay out too much | Policy changes need a code change |
| One server with Docker Compose | Easy to run and to review | No high availability |
| No login on the evaluation server | Evaluators need no secret | Anyone can change settings, so changes to the demo items are undone after 2 hours |

## 5. When something fails

| Failure | What users notice |
|---|---|
| One provider is down | The next model answers. After repeated failures the breaker skips that provider and tests it again after 15 to 120 s |
| One model is rate limited | Other models answer until the provider allows it again |
| Every cloud provider is down | The local model answers, slowly |
| Redis is down | Requests fail: limits and budgets cannot be checked |
| Postgres is down | Teams whose key is already cached keep working for a short time; the semantic cache is skipped |
| ClickHouse or a worker is down | Nothing. Traces wait in the queue and the dashboard falls behind |
| The control plane is down | Nothing. Only admin changes and dashboards stop |

## 6. Scaling and known limits

At ten times the traffic the first limit is the CPU for embeddings, then the providers' rate limits, then the single Redis.
The [README](README.md#what-breaks-first-at-10x-traffic) explains each one and its next step. The gateway keeps no state of
its own, so more copies can run behind Caddy.

Known limits of this version:

* One shared admin token; no user accounts or roles.
* The live link is one server, so it stops when that server stops.
* The provider keys are free ones: Groq allows 100 requests per model and day. After that, other models answer.
* No spending limit across all teams together.
* `POST /api/eval/team` creates keys without a login. The automated tests need it; switch it off with
  `TOMATO_EVAL_HOOKS=false` anywhere else.
