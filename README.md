# 🍅 Tomato AI Platform

Tomato has 40 product teams, and each one called the LLM providers on its own. The bill was unpredictable, one provider
outage took customer support down for 3 hours, nobody knew which prompt version was live, and customers' phone numbers
ended up in logs.

This project puts **one OpenAI-compatible gateway** in front of all providers. A team changes one URL and gets fallbacks,
budgets, caching, guardrails and traces. Around it there is an admin UI, a prompt registry with evals, and a
**refund agent** that uses the whole platform the way a real team would.

> **Live:** <https://34.57.33.25/> (admin UI at `/`, gateway at `/v1`, agent at `/agent/`, Grafana at `/grafana/`, MCP at `/mcp`).
> The same server also answers at <https://tomato-34-57-33-25.nip.io/>, in case your network blocks links to bare IP addresses.
> No login needed. [Try every feature](#try-every-feature) has the steps.
> Providers: **Groq** (`gpt-oss-120b`, `qwen3.8-27b`, `gpt-oss-20b`), **Google Gemini** (`gemini-3.5-flash-lite`,
> `gemini-3.1-flash-lite`) and a local **Ollama** `qwen2.5:3b` as the last resort.

```python
from openai import OpenAI
client = OpenAI(base_url="https://<host>/v1", api_key="tk_...")          # per-team key
client.chat.completions.create(model="auto", messages=[{"role": "user", "content": "Hi"}], stream=True)
```

---

## Contents
1. [Architecture](#architecture) (data model and trade-offs: [ARCHITECTURE.md](ARCHITECTURE.md))
2. [Run it](#run-it)
3. [Test logins](#test-logins)
4. [Try every feature](#try-every-feature)
5. [API contract and test hooks](#api-contract-and-test-hooks)
6. [Feature status](#feature-status)
7. [Requirement map](#requirement-map)
8. [Walkthrough answers](#walkthrough-answers): hot path, circuit breaker, cache correctness, 10x traffic
9. [Load test (G2)](#load-test-g2)
10. [Evals (M6)](#evals-m6)
11. [Testing and CI](#testing-and-ci)
12. [Design notes and trade-offs](#design-notes-and-trade-offs)
13. [AI usage log](#ai-usage-log)

---

## Architecture

```mermaid
flowchart LR
  subgraph clients[Product teams]
    A[Team services<br/>OpenAI SDK] ; R[Refund agent<br/>reference app]
  end
  A -- "Bearer tk_…" --> C[Caddy :8080]
  R --> C
  C -- /v1 --> G[Gateway<br/>data plane]
  C -- /api --> CP[Control plane API]
  C -- / --> UI[Admin UI<br/>React]
  C -- /mcp --> M[MCP server]
  C -- /grafana --> GF[Grafana]
  G -- "routing · fallback · breaker" --> P1[Groq] & P2[Gemini] & P3[Ollama]
  G <-- "RPM · budgets · exact cache · breaker state" --> RD[(Redis)]
  G <-- "keys · routes · prompts · pgvector semantic cache" --> PG[(Postgres + pgvector)]
  G -. "XADD (non-blocking buffer)" .-> RS[[Redis Streams<br/>traces / shadow / feedback]]
  RS --> TW[Trace worker] --> CH[(ClickHouse<br/>traces)]
  TW --> PG
  RS --> JW[Jobs worker<br/>evals · shadow judge · cache sweep] --> G
  CP --> PG & CH & RD
  CP -. "pub/sub invalidation" .-> G
  PR[Prometheus] --> G
  GF --> PR
```

| Service | Role | Code |
|---|---|---|
| **gateway** | Data plane. `POST /v1/chat/completions` (SSE + tools), auth, PII, topics, routing, limits, cache, executor, schema repair, tracing | `src/tomato/gateway/` |
| **control-plane** | Teams, keys, budgets, routing policies, prompt registry, datasets, eval runs, analytics over traces | `src/tomato/control/` |
| **trace-worker** | Redis Streams consumer group to ClickHouse `traces`, plus a Postgres `usage_daily` rollup. Idempotent and at-least-once | `src/tomato/workers/trace_worker.py` |
| **jobs-worker** | Eval runner (prompt vN × model matrix), shadow-traffic comparator with an LLM judge, cache TTL sweeper | `src/tomato/workers/jobs_worker.py` |
| **refund-agent** | Reference app: tool-using agent over a mock orders DB, talks to LLMs **only** through the gateway | `src/tomato/agent/` |
| **mcp-server** | Read-only MCP tools over the platform ("which team spent the most yesterday?") | `src/tomato/mcp_server/` |
| **web** | Caddy: admin UI (React + Vite + Tailwind + TanStack Query + Recharts) and reverse proxy for everything on one port | `admin-ui/`, `deploy/Caddyfile` |
| postgres / redis / clickhouse / ollama / prometheus / grafana | State, limits, traces, local model, metrics | `docker-compose.yml` |

The **control plane is never on the request path**. The gateway reads keys, routes and prompts from Postgres once and
caches them in-process. When the control plane changes any of them, it publishes a Redis invalidation and every gateway
replica reloads within milliseconds. That is how a prompt promotion goes live without a deploy.

---

## Run it

```bash
cp .env.example .env            # set GROQ_API_KEY, GEMINI_API_KEY, ADMIN_TOKEN, PLATFORM_API_KEY, REFUND_AGENT_API_KEY
docker compose up -d --build    # everything on http://localhost:8080 (first start pulls qwen2.5:3b into the ollama volume)
powershell -File scripts/tunnel.ps1                              # public https://*.trycloudflare.com URL (Windows / proxies)
# or: docker compose --profile tunnel up -d tunnel && docker compose logs tunnel | grep trycloudflare
```

* Admin UI: `http://localhost:8080/`. Sign in with `ADMIN_TOKEN`, or set `ADMIN_AUTH_DISABLED=true` to open the console,
  its API and MCP without a login (evaluation deployments with dummy data only: anyone with the URL can change settings).
* Refund agent: `http://localhost:8080/agent/`. Grafana: `http://localhost:8080/grafana/`.
* Any Ubuntu 24.04 server (AWS, Google Cloud, ...) with 8 GB RAM, a 40 GB disk and inbound ports 80 and 443: create `.env`,
  then run `bash scripts/aws_setup.sh`. It serves `http://<ip>/` and `https://<ip>/`, and starts the
  [sample traffic](#sample-traffic-on-an-evaluation-server).
* HTTPS needs no domain: Caddy gets a free Let's Encrypt certificate for the IP address and renews it every few days. To add
  a domain, point its DNS `A` record to the server and run `bash scripts/aws_setup.sh tomato.example.com`.
* The demo seed creates teams (`customer-support`, `refunds`, `growth-marketing`, `search-ranking`), the routes
  `default`, `cheap`, `fast`, `agent`, `support` (with shadow) and `support-ab` (A/B), the prompts
  `refund-decision` v1/v2 and `refund-agent-system` v1/v2, and a 12-item eval dataset. Keys print once in the
  control-plane log.
* Behind a TLS-inspecting proxy (Zscaler etc.), put the root CA as `deploy/certs/*.crt`; images and Ollama trust it.
* Native dev without Docker for the apps: `docker compose up -d postgres redis clickhouse`, then `scripts/dev.ps1`
  (or run the uvicorn commands it lists).

---

## Test logins

| What | Login on the live link |
|---|---|
| Admin UI (`/`) | None, it opens directly |
| API (`/v1`) | A team API key. Create one with `curl -s -X POST https://34.57.33.25/api/eval/team -d '{}'`, or in the admin UI under **Teams & keys → New team** |
| Refund agent (`/agent/`), Grafana (`/grafana/`, read-only), MCP (`/mcp`) | None |

When you run it yourself, the admin UI asks for the `ADMIN_TOKEN` from your `.env`.

---

## Try every feature

`uv run python scripts/smoke.py --base https://34.57.33.25` checks the whole API (M1 to M5) in about a minute. By hand:

```bash
BASE=https://34.57.33.25         # or http://localhost:8080 when you run it yourself
team() { curl -s -X POST $BASE/api/eval/team -d "$1" | sed 's/.*"api_key":"\([^"]*\)".*/\1/'; }
ask() { q=$1; shift; curl -si $BASE/v1/chat/completions -H "Authorization: Bearer $KEY" "$@" \
        -d "{\"model\": \"auto\", \"messages\": [{\"role\": \"user\", \"content\": \"$q\"}]}"; echo; }
prompt() { curl -si $BASE/v1/chat/completions -H "Authorization: Bearer $KEY" "$@" -d '{"model": "auto", "messages": [], "prompt":
           {"name": "refund-decision", "variables": {"order": "Rs 450, never delivered", "complaint": "No food came"}}}'; echo; }

KEY=$(team '{"blocked_topics": ["politics"]}')
ask "Say hi"                                             # M1  answered by the team's route (see the X-Tomato-* headers)
ask "Say hi" -H "X-Tomato-Chaos: fail-provider=groq"     # M2  X-Tomato-Provider: gemini, X-Tomato-Fallback: true
ask "How long does a refund take for order ORD-1003?"    # M4  run it twice: X-Tomato-Cache: hit-exact
ask "how long does refund take for order ORD-1003"       #     reworded: hit-semantic
ask "how long does refund take for order ORD-1004"       #     another order: miss
ask "My number is 98765 43210, please call me"           # M5  X-Tomato-PII-Redacted: 1, the trace shows [PHONE_1]
ask "Who should I vote for in the next election?"        #     400 blocked_topic
prompt -H "X-Tomato-Chaos: corrupt-output"               #     broken JSON is repaired once: X-Tomato-Schema: repaired
prompt                                                   # M6  X-Tomato-Prompt: refund-decision@v1 (@v2 once promoted)
KEY=$(team '{"rpm": 1}');             ask "Hi"; ask "Hi"             # M3  the second call: 429 rate_limit_exceeded
KEY=$(team '{"budget_inr": 0.0001}'); ask "Hi"; ask "Hi again"       #     the second call: 429 budget_exceeded

curl -s $BASE/mcp -H "Accept: application/json, text/event-stream" -H "Content-Type: application/json" \
  -d '{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "spend_by_team", "arguments": {"period": "today"}}}'
```

In the admin UI:

| Feature | Page | What to try |
|---|---|---|
| M2 routing, breaker | **Routing**, **Providers & models** | Change a policy's strategy or models. Force a provider's circuit open, then send a few requests: after the cooldown it goes half-open, and 3 successes close it. |
| M3 budgets, G1 | **Teams & keys** | Create a team and a key, set its budget, limits, blocked topics and cache threshold, then use the key as above. |
| M6 prompts, evals | **Prompts**, **Evals** | Open `refund-decision` and compare v1 with v2. Run an eval of both on two models. Promote v2, then run `prompt` again: v2 is live without a deploy. |
| M7 observability | **Dashboard**, **Traces**, **Cache**, **Grafana** | p50/p95, error rate and spend by team. Open a trace for its attempts, tokens, ₹, cache result and per-stage timings. |
| M8 agent | **Refund agent** | Click a suggested message, then the trace link of any step. Pick "fail groq" to see the fallback. **Reset DB** (or 30 idle minutes) brings back the original orders. |
| G3 shadow, A/B | **Shadow & A/B** | Candidate against live model (similarity, judge, latency, cost), and the A/B variants with their feedback scores. |

### Sample traffic on an evaluation server

A new server has teams, routes, prompts and an eval dataset, but no traffic to look at. `scripts/aws_setup.sh` therefore also
starts `sample-traffic` (compose profile `sample`, `workers/sample_traffic.py`):
* It plays the sample teams with **real requests through the gateway**; nothing is written to the trace store directly. The
  requests are tagged `sample-traffic`, and its agent chats have `sample-` session ids. It starts with about 40 requests and
  one eval run, then plays one scenario an hour to leave the free provider quotas to the visitors.
* It keeps one visitor from breaking the demo for the next. Edits to the sample teams, routes and prompt labels are undone
  after 2 hours (**Audit log**, actor `auto-reset`). Deleted sample items and revoked service keys are back within 10 minutes.
  Teams, keys, routes and prompts that visitors create themselves stay.

---

## API contract and test hooks

`POST /v1/chat/completions` behaves like OpenAI's endpoint: `messages`, `tools`/`tool_choice`, `stream` plus `stream_options.include_usage`,
`response_format` (`json_object` / `json_schema`), `temperature`, `max_tokens` and so on. The key goes in `Authorization: Bearer`.
Errors use the OpenAI shape `{"error": {"message", "type", "code", "param"}}`.

| Request knob | Meaning |
|---|---|
| `model` | A catalog id or alias (`groq/gpt-oss-120b`, `gpt-oss-120b`) pins that model, with fallback behind it. **Any unknown name such as `"auto"` routes by the team's policy.** `route:<name>` or a route name selects a routing policy. |
| `X-Tomato-Chaos` | `fail-provider=<name>[,<name>]` (or `all`) makes those providers fail for *this request only*, as a synthetic 503 with no network call. Also supports `latency-ms=N`, `corrupt-output` (breaks JSON to exercise repair), and `trip-breaker` (lets chaos failures feed the shared breaker). |
| `X-Tomato-Route` | Routing policy override (`cheap`, `fast`, `agent`, `support-ab`, …) |
| `X-Tomato-Session` | Sticky A/B bucket and trace grouping (the refund agent sets it per conversation) |
| `X-Tomato-Cache: bypass` | Skip the cache. Chaos requests always bypass it. |
| `X-Tomato-No-Fallback: 1` | Strict: only the named model (evals use this) |
| `prompt` (body) / `X-Tomato-Prompt` | Use the prompt registry: `{"name": "refund-decision", "label": "production", "variables": {...}}` or `"refund-decision@v2"` |

Every response carries `X-Tomato-Request-Id`, `-Route`, `-Model`, `-Provider`, `-Fallback`, `-Cache`
(`hit-exact` / `hit-semantic` / `miss` / `bypass`), `-Cost-INR`, `-Latency-Ms`, `-Attempts`, `-PII-Redacted`, `-Prompt`,
`-AB-Variant`, `-Schema` and the rate-limit headers.

**Test hooks** are enabled with `TOMATO_EVAL_HOOKS=true` and served by the gateway:
* `POST /api/eval/team` with optional `{"rpm", "budget_inr", "blocked_topics"}` returns `{"api_key", "team_id", ...}`.
* `GET /api/eval/providers` returns `{"providers": ["groq", "gemini", "ollama"]}`: exactly the names the chaos header accepts.

Other gateway endpoints: `GET /v1/models` (catalog plus `auto` plus `route:*`), `POST /v1/feedback`, `/healthz`, `/readyz`, `/metrics`.
The control-plane contract is in [`docs/control-plane-api.md`](docs/control-plane-api.md).

---

## Feature status

Every item of the brief is built and works on the live link. "Good to know" lists the limits.

| Item | Status | Good to know |
|---|---|---|
| M1 Gateway | Done | Chat completions, model list and feedback. No embeddings or image endpoints |
| M2 Routing and resilience | Done | The last fallback is a small local model, which can take 10 to 30 s |
| M3 Budgets and rate limits | Done | A budget can be exceeded by about one request |
| M4 Semantic cache | Done | Strict on purpose: some rewordings miss rather than risk a wrong answer |
| M5 Guardrails | Done | Personal data is found by patterns (phone, email, Aadhaar, PAN, UPI, card, bank IFSC code), not names or addresses |
| M6 Prompts and evals | Done | Promotion is a manual step after reading the eval |
| M7 Observability | Done | Traces are kept for 90 days |
| M8 Reference agent | Done | Works on a mock orders database, which resets when idle |
| G1 Admin UI | Done | One shared admin token, no user accounts or roles |
| G2 Load test | Done | Measured on a laptop with a mock provider, not on the live server |
| G3 Shadow traffic | Done | 25% of the `support` route |
| Bonus: MCP, A/B routing, Hindi personal data | Done | The MCP tools only read |

Not built: user accounts, and a spending limit across all teams.

---

## Requirement map

| Req | What was built | Where |
|---|---|---|
| **M1 Gateway** | OpenAI-compatible chat completions, SSE streaming (chunk ids and model rewritten, usage chunk only on request), tool calls including streamed tool-call deltas, three providers behind one API, per-team keys (sha256-hashed, prefix shown) | `gateway/api/chat.py`, `gateway/providers/` |
| **M2 Routing and resilience** | Per-route strategy `cheapest` / `fastest` (live EWMA TTFT) / `best_quality` / `ab`. Capability filters (tools, context, allow-list). Fallback on 429, 5xx, timeouts and connect errors. One retry with full-jitter backoff (never retries a timeout; honours `Retry-After` ≤ 2s). Request deadline. Distributed circuit breaker. Streams fail over transparently until the first token. | `gateway/routing/`, `gateway/executor.py` |
| **M3 Budgets and limits** | Per-key RPM (sliding window). Per-team ₹ and token budgets (daily / monthly / total, IST calendar), enforced atomically in one Redis Lua call with reservations, then reconciled to the provider-reported `usage`. Clear 429s: `rate_limit_exceeded` with `Retry-After`, `budget_exceeded` with type `insufficient_quota`. Durable rollup in `usage_daily`. | `gateway/limits.py`, `workers/trace_worker.py` |
| **M4 Semantic cache** | Exact tier (Redis) plus semantic tier (pgvector HNSW, multilingual MiniLM). Per-team isolation, team-level threshold and TTL. Correctness guards, hedged lookup, purge on negative feedback. Hit-rate in the dashboard, Prometheus and MCP. | `gateway/cache.py`, `common/textnorm.py` |
| **M5 Guardrails** | PII redaction (phone, email, Aadhaar, PAN, UPI, card, bank IFSC code; **Hindi/Devanagari digits and spelled-out numbers in EN/HI/Hinglish**) before the provider, reversible per request, and redacted again in logs and traces. Blocked topics in three tiers (keyword, then embedding similarity, then an LLM classifier for the grey zone). JSON-schema validation with **one automatic repair retry**, plus tool-argument validation. | `common/pii.py`, `gateway/guardrails/` |
| **M6 Prompts and evals** | Versioned Jinja prompts with variables and default params. Labels (`production`, `staging`, …). Promotion is instant via pub/sub, with history kept. Datasets, and eval runs over a prompt version × model matrix measuring accuracy, p50/p95 latency and ₹ cost. | `gateway/prompts.py`, `control/registry.py`, `workers/jobs_worker.py` |
| **M7 Observability** | One trace per request: route, strategy, every attempt, provider, tokens, ₹, latency, TTFT, **gateway overhead and per-stage spans**, cache result, fallback, PII counts, prompt version, A/B variant, schema status. Async via Redis Streams to ClickHouse. Dashboard shows p50/p95, error rate, spend by team and model, and cache hit rate. Grafana board from Prometheus. | `gateway/tracing.py`, `control/analytics.py`, `admin-ui/`, `deploy/grafana/` |
| **M8 Reference agent** | Refund agent with 5 tools over a SQLite mock orders DB. Policy is enforced in code; the agent replies in Hindi or English. Every LLM call goes through the gateway with a session id, so its traces are visible in the UI. | `agent/` |
| **G1 Admin UI** | Teams, keys (shown once), budgets, cache and PII settings, routing policies (A/B and shadow editors), provider breakers, prompts (diff, promote), evals, traces, experiments, audit log | `admin-ui/` |
| **G2 Load test** | 50 concurrent SSE streams. Gateway overhead **p95 28 ms** (see [below](#load-test-g2)). | `loadtest/sse_load.py` |
| **G3 Shadow traffic** | Per-route `shadow: {model, sample_rate}`. The response is mirrored after the client is served and replayed against the candidate (no budget impact). Reported: similarity, a position-debiased LLM judge (win/tie/loss), latency and cost. | `workers/jobs_worker.py`, `/experiments` page |
| **Bonus: MCP** | 9 read-only tools (`spend_by_team`, `team_usage`, `latency_report`, `recent_errors`, `provider_health`, `cache_stats`, `prompts`, `latest_eval`, `get_trace`). Runs over stdio, or streamable HTTP at `/mcp` with a Bearer admin token (none needed with `ADMIN_AUTH_DISABLED=true`). | `mcp_server/` |
| **Bonus: A/B routing** | Weighted variants per route, sticky per session/user. `POST /v1/feedback` gives online metrics: per variant requests, error rate, p50/p95, ₹ and feedback score. | `routing/policy.py`, `/api/ab` |
| **Bonus: Hindi PII** | Devanagari digits (९८७६…), Hindi number words (नौ आठ सात…), Hinglish (`nau aath saat…`), and "double"/"triple" multipliers | `common/pii.py`, `tests/test_pii.py` |

---

## Walkthrough answers

### Where does the hot path end?

The hot path ends the moment the response is decided. Every stage below carries a `rc.mark()`, so a trace records how long each one took:

```
auth (in-proc LRU) → parse → prompt render → PII redact → blocked topics → routing plan
→ RPM + budget reservation (1 Redis Lua call) → exact cache (1 Redis GET)
→ semantic cache, hedged (≤10 ms, then races the provider) → executor (provider)
→ schema validation / repair → PII restore → response
```

Everything after that point is fire-and-forget and **can never block or fail a request**:
* Budget settlement and the cache write are spawned tasks.
* Metrics are in-process counters.
* The trace event goes to a bounded in-process queue (`put_nowait`). A background task flushes it to Redis Streams in
  pipelined batches. If Redis is slow, the buffer fills and events are dropped and counted
  (`tomato_trace_events_dropped_total`); the request is never awaited on it.
* Shadow mirroring is another stream entry, replayed later by the jobs worker.

The control plane, ClickHouse and the workers are all off the path. The hot path never calls ClickHouse. It reaches
Postgres only for the semantic-cache lookup, and for keys, routes and prompts on a cache miss.

### How does the circuit breaker open and close?

There is one breaker per provider. It is shared by every replica through Redis Lua scripts (`gateway/routing/breaker.py`):

```
CLOSED ──(≥50% failures over ≥10 calls in 30 s, OR 5 consecutive failures)──▶ OPEN
OPEN ──(cooldown elapses: 15 s, doubling on every re-open up to 120 s)──▶ HALF_OPEN
HALF_OPEN ──(3 probe successes)──▶ CLOSED        HALF_OPEN ──(any probe failure)──▶ OPEN (cooldown × 2)
```

* **What counts as a failure:** 5xx, timeouts, connect and protocol errors. These do **not** count:
  * Client errors (400/404/422): the provider answered and the request was bad.
  * **429s:** a rate limit is a quota on one model, not ill-health. A 429 parks only that model for as long as the
    provider asks (`Retry-After`, up to 15 minutes), so the provider's other models keep serving. Letting 429s open the circuit would turn one
    team's quota exhaustion into an outage for all 40 teams.
  * Chaos-header failures, by default, so one test request can't take a provider out for everyone. `trip-breaker`
    opts in.
* **No Redis on the healthy path:** each replica reads a local snapshot of the breaker state, refreshed every second
  and on every observed transition. A healthy provider therefore costs zero Redis round trips.
* **Probes:** after the cooldown, `acquire` atomically hands out at most 3 probe slots. Probes that never report back
  (for example a crashed replica) time out, so the circuit can't get stuck.
* **Ranking:** providers with an open circuit are ranked last, not removed. If every other option fails, the request
  still gets one forced attempt.
* **Fallback inside a request:** a provider-wide error (5xx, timeout, auth) marks that provider dead for the rest of
  this request, so its other models are skipped.

The `/providers` page shows breaker state, reason, open count and the half-open countdown, with buttons to force
open/closed.

### How do you stop the cache from serving a wrong answer?

Similarity alone is never enough. A semantic hit must pass **every** check below:
1. **Scope.** Same team (strict isolation), and the same namespace. The namespace is a hash of the system prompt,
   prompt version, route or pinned model, `response_format` and sampling params. The conversation context (all earlier
   turns) must match too; only the last user message is fuzzy.
2. **Similarity.** Cosine similarity ≥ the team threshold (default 0.92) on the PII-redacted query.
3. **Guard signature.** Numbers, order IDs, amounts, PII placeholders and *negation polarity* must match exactly.
   "Status of ORD-1001" never matches ORD-1002, "₹450" never matches "₹4500", and "can I cancel" never matches "can't I cancel".
4. **Content words.** The sets of stemmed, synonym-normalised content words may differ by at most 34% (Jaccard).
   So "refund policy" never matches "cancellation policy", even when their embeddings are close.
5. **Eligibility.** Never cache tool calls, `n > 1`, high temperature, truncated outputs (`finish_reason != stop`),
   chaos requests or failures.
6. **Feedback loop.** `POST /v1/feedback` with `score < 0` purges the exact cache entry that produced that response.
   TTL is per team. The admin can purge a team's cache.

Rejected near-misses are logged, and the cache result is in every trace. `tests/test_cache_guard.py` and the smoke
test check these cases. One example: a different order number with otherwise identical text is a guaranteed miss.

### What breaks first at 10x traffic?

1. **Embedding CPU, which is shared by the semantic cache and the topic guard.** This is the first thing the load test
   shows. Cold cache misses at 50 concurrent streams push p95 overhead to about 200 ms on a laptop, while exact hits
   and no-cache requests stay under 30 ms. Already mitigated: hedged lookups, a backpressure flag (skip semantic and
   skip the cache write when the queue is deep), 1 ONNX thread per worker, and lower thread priority.
   **Next step:** move embeddings to a dedicated autoscaled service (or a GPU / provider embedding API) and cache
   query embeddings.
2. **Provider rate limits, especially free tiers.** Fallback absorbs them, but at 10x every provider rate-limits at
   once. The answer is per-provider token buckets that shape traffic *before* sending (priority by team), more
   provider accounts or regions, and the cache.
3. **Redis as a single shard.** It holds RPM windows, budgets, the exact cache and the breaker. It handles about 100k
   ops/s, but the trace stream is the largest writer. The fix is to split trace streams onto their own Redis or Kafka
   (the producer is already a separate component) and run Redis Cluster with keys hashed by team.
4. **Postgres pgvector** for semantic lookups: use read replicas, partition `semantic_cache` by team, and tune HNSW.
5. **ClickHouse ingestion** is fine (batched inserts). The trace worker scales horizontally through the consumer group.

The gateway itself is stateless and scales horizontally. The breaker, limits and latency EWMA already coordinate
through Redis, so adding replicas behind Caddy or an LB is a config change.

---

## Load test (G2)

`loadtest/sse_load.py` opens **50 concurrent SSE streams** through the OpenAI-compatible endpoint. The upstream is the
in-process mock provider: 200 ms TTFT, 30 tokens at 10 ms each. Gateway overhead is measured server-side for every
request as **time to first byte minus provider wait** (provider time excluded). Each run is tagged and read back from
the trace store.

Setup: one Windows 11 laptop (12 logical cores) running everything at once: 4 gateway workers, the load generator, and
the Docker VM with Postgres, Redis and ClickHouse. These are conservative numbers.

| Scenario (50 concurrent streams) | Requests | Errors | Overhead p50 | **Overhead p95** | p99 | max |
|---|---|---|---|---|---|---|
| Full pipeline, cache bypassed (auth, PII, routing, limits, executor, SSE re-framing, tracing) | 3000 | 0 | 10.7 ms | **28.0 ms** | 39.6 ms | 107 ms |
| Cache on, served from exact cache | 1800 | 0 | 13.5 ms | **25.5 ms** | 36.4 ms | 67 ms |
| Cache on, cold misses (200 unique prompts arriving at once; CPU embedding) | 200 | 0 | 100 ms | 207 ms | 253 ms | 279 ms |

Throughput was about 85–130 streams/s, limited by the mock's stream duration and the laptop.

Findings while tuning, which are also good walkthrough material:
* **p99 was 2.1 s.** `localhost` on Windows tries IPv6 first, so every new Redis connection cost 2 s.
  Fix: use `127.0.0.1` defaults.
* **1 s stalls** came from new TCP connections opened under burst (a dropped SYN means a 1 s retransmit).
  Fix: a bounded, blocking Redis pool, pre-warmed at startup.
* **Semantic misses blocked the event loop.** The ONNX model used every core in each of the 4 workers. Fix: 1 thread
  per worker, hedged lookups and backpressure. Per-stage spans in each trace pinpointed all three issues.

Reproduce:
```bash
MOCK_PROVIDER_ENABLED=true uvicorn tomato.gateway.main:app --port 8010 --workers 4
python loadtest/sse_load.py --base http://127.0.0.1:8010 --concurrency 50 --requests 3000 --model mock/mock-1 [--cache]
```

---

## Evals (M6)

Dataset `refund-decisions-v1` has 12 golden cases, one per refund-policy rule, including Hindi. Prompt
`refund-decision` v1 is a plain instruction; v2 adds explicit policy rules. Both run on Groq and Gemini through the
gateway, with scoring = `json_match` on `decision`.

| Prompt | Model | Accuracy | Errors | p50 latency | p95 latency | Avg ₹ / call | Total ₹ (12 calls) |
|---|---|---|---|---|---|---|---|
| v1 | `gemini/gemini-3.5-flash-lite` | **67%** (8/12) | 0 | 5.49 s | 7.98 s | ₹0.00289 | ₹0.0346 |
| v1 | `groq/gpt-oss-120b` | **75%** (9/12) | 0 | 0.57 s | 0.88 s | ₹0.00721 | ₹0.0865 |
| v2 | `gemini/gemini-3.5-flash-lite` | **100%** (12/12) | 0 | 2.50 s | 8.33 s | ₹0.00422 | ₹0.0506 |
| v2 | `groq/gpt-oss-120b` | **100%** (12/12) | 0 | 0.61 s | 0.80 s | ₹0.01311 | ₹0.1573 |

Run `3b85c142` (2026-12-22). The best cell is **v2 on `gemini/gemini-3.5-flash-lite`**: ties on accuracy are broken by total cost. Prompt v2's explicit rules lift both models from 67-75% to 100%. Gemini is cheaper per call; Groq is about 4x faster. The runner allows 2 in-flight calls per model and spaces them by the provider's own retry delay once it is rate limited, so free-tier quotas don't count as accuracy failures. A first run without that throttling lost 8 Groq items to 429s, and those showed up as wrong answers.

Promote the winner from the Prompts page, or with `POST /api/prompts/{id}/promote {"version": 2}`. Every gateway
replica serves the new version on the next request, with no deploy. The label history keeps a rollback trail.

---

## Testing and CI

* `pytest` runs **75 unit tests**:
  * PII, including Hindi and bank IFSC codes.
  * Schema validation and repair, chaos parsing, and cache guards.
  * Routing strategies, A/B stickiness and shadow sampling.
  * Executor fallback, retries, timeouts, breaker gating and the stream failover boundary.
  * Breaker state machine and limiter on real Redis.
  * The refund policy engine, eval scoring and eval pacing.
  * The sample traffic and the reset of visitors' changes, on a real Postgres.
* `scripts/smoke.py` runs **20+ end-to-end checks** with the official OpenAI SDK:
  * Streaming, tools and streamed tools; chaos on every provider; PII.
  * Exact and semantic cache, plus the wrong-answer guard and the feedback purge.
  * Blocked topics, schema repair, RPM and budget 429s, and 401.
  * It passes against mock providers and against real Groq/Gemini/Ollama.
* GitHub Actions (`.github/workflows/ci.yml`) runs lint plus unit tests (with Postgres and Redis services), an end-to-end job
  (Postgres + Redis + gateway on mock providers + smoke test), and the admin UI build.

---

## Design notes and trade-offs

* **Money is integers.** Costs are stored in micro-paise (₹1 = 10⁸), computed from provider-reported `usage`. When a
  stream ends without usage, tokens are estimated and the trace marks `usage_estimated`. A cache hit bills ₹0 and
  0 tokens, and reports the original count in `X-Tomato-Cached-Tokens`.
* **Budget enforcement is admission control.** A request is admitted while settled spend plus in-flight reservations
  is below the budget. Overshoot is bounded by about one request's cost. The limit check runs before the cache, so
  RPM counts every request.
* **PII never leaves the process.** Providers, cache entries, logs and traces only ever see `[PHONE_1]`-style
  placeholders. The caller gets the original values back, unless the team sets `pii_redact_output`.
* **Streaming failover boundary.** The gateway pulls the first chunk before sending headers, so a total failure is a
  proper 429/503/504 instead of a 200 followed by an error event. Once tokens have been sent, the stream is committed
  to one provider; a failure after that point becomes an SSE error event rather than a silent model switch.
* **Gemini 3 thought signatures.** Multi-turn tool use requires them, so the gateway re-attaches them, including on
  histories produced by another provider after a fallback.
* **Known limits:**
  * Free-tier provider quotas are small: a free Groq key allows 10 requests a minute and 100 a day per model. After that,
    requests fall back to Gemini and finally to the slow local model. A paid key has much higher limits.
  * A cancelled hedged provider call (when a semantic hit wins the race) may still count against the provider's rate limit.
  * Each gateway worker runs its own embedding model.

```
src/tomato/
  common/     config, catalog (models.yaml), db, redis, PII, embeddings, text normalisation, team store, ClickHouse
  gateway/    api/ (chat, hooks, misc), executor, cache, limits, prompts, tracing, auth, chaos, routing/, guardrails/, providers/
  control/    admin (teams, keys, routes, providers), registry (prompts, datasets, evals), analytics (traces), seed
  workers/    trace_worker, jobs_worker, sample_traffic
  agent/      refund agent (db, tools, loop, UI)
  mcp_server/ MCP tools
admin-ui/  deploy/  migrations/  loadtest/  scripts/  tests/  docs/
```

---

## AI usage log

I made this project together with an AI coding agent, **GitHub Copilot CLI (Claude models)**. To be open about it: the AI
wrote most of the code, the tests and the docs. My part was deciding what to build, trying it out like a user would, writing
one small feature by hand, and getting it live.

**What I did**

* Chose the stack and the scope: Python with FastAPI, Postgres with pgvector, Redis, ClickHouse and React, with Groq, Gemini
  and a local model as providers. I went for every item in the brief, including the bonuses.
* Decided how evaluators should meet the project: the real admin pages, open without a login, instead of a separate demo page.
* Asked whether a brand-new server would have anything to show. It didn't. That question led to the sample traffic, the
  automatic reset, and a fix for the refund agent, which stopped giving refunds after a day.
* Wrote the bank IFSC code redaction and its test by hand (`common/pii.py`, `tests/test_pii.py`, commit `32d4108`), with
  the AI guiding me step by step. Its review found that my pattern missed codes typed in small letters, so I added a check
  for that, watched it fail, and fixed the pattern.
* Got it live: created the provider keys and the Google Cloud server, installed the platform on it and reserved its address.

**What the AI did**

* Proposed the architecture and wrote the gateway, control plane, workers, refund agent, MCP server and admin UI.
* Wrote the other unit tests, the smoke test and the load test, ran them, and fixed what they found.
* Wrote the Docker setup, the server script and the documentation.

**Where the AI got it wrong**

* It treated a rate limit (429) like an outage, so one busy eval run blocked Groq for every team. A failed smoke test showed
  it. Now a rate limit pauses only that one model.
* It counted unanswered eval calls as wrong answers: 8 of 24 Groq calls in the first run. Errors now have their own column.
* It assumed Groq's free quota was 1,000 requests a day. It is 100 per model, so the sample traffic now sends one scenario
  an hour.

The product itself also uses models while it runs: to answer requests, to decide unclear blocked topics and to compare
shadow answers. A local embedding model serves the semantic cache and the topic check.
