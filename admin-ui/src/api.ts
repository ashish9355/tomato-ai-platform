// Typed client for the Tomato control-plane API (see docs/control-plane-api.md).

export const TOKEN_KEY = 'tomato_admin_token'
export const UNAUTHORIZED_EVENT = 'tomato:unauthorized'

export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY)
  } catch {
    return null
  }
}

export function setToken(token: string): void {
  localStorage.setItem(TOKEN_KEY, token)
}

export function clearToken(): void {
  localStorage.removeItem(TOKEN_KEY)
}

export class ApiError extends Error {
  status: number
  type?: string
  code?: string

  constructor(message: string, status: number, type?: string, code?: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.type = type
    this.code = code
  }
}

type QueryValue = string | number | boolean | null | undefined
type Query = Record<string, QueryValue>

function buildQuery(query?: Query): string {
  if (!query) return ''
  const params = new URLSearchParams()
  for (const [k, v] of Object.entries(query)) {
    if (v === undefined || v === null || v === '') continue
    params.set(k, String(v))
  }
  const s = params.toString()
  return s ? `?${s}` : ''
}

function extractError(data: unknown): { message?: string; type?: string; code?: string } {
  if (!data) return {}
  if (typeof data === 'string') return { message: data.slice(0, 300) }
  if (typeof data === 'object') {
    const obj = data as Record<string, unknown>
    const err = obj.error
    if (err && typeof err === 'object') {
      const e = err as Record<string, unknown>
      return {
        message: typeof e.message === 'string' ? e.message : undefined,
        type: typeof e.type === 'string' ? e.type : undefined,
        code: e.code != null ? String(e.code) : undefined,
      }
    }
    if (typeof err === 'string') return { message: err }
    const detail = obj.detail
    if (typeof detail === 'string') return { message: detail }
    if (Array.isArray(detail)) {
      const msgs = detail.map((d) => {
        if (d && typeof d === 'object') {
          const dd = d as Record<string, unknown>
          const loc = Array.isArray(dd.loc) ? dd.loc.join('.') : ''
          return `${loc ? loc + ': ' : ''}${String(dd.msg ?? JSON.stringify(d))}`
        }
        return String(d)
      })
      return { message: msgs.join('; ') }
    }
  }
  return {}
}

interface RequestOptions {
  query?: Query
  body?: unknown
  /** Explicit token (used by the login screen to validate a candidate token). */
  token?: string
  signal?: AbortSignal
}

export async function request<T>(method: string, path: string, opts: RequestOptions = {}): Promise<T> {
  const url = `/api${path}${buildQuery(opts.query)}`
  const headers: Record<string, string> = { Accept: 'application/json' }
  const token = opts.token ?? getToken()
  if (token) headers['X-Admin-Token'] = token
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json'

  let res: Response
  try {
    res = await fetch(url, {
      method,
      headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: opts.signal,
    })
  } catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') throw e
    throw new ApiError('Network error: cannot reach the control plane', 0)
  }

  const text = await res.text()
  let data: unknown = null
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = text
    }
  }

  if (!res.ok) {
    const { message, type, code } = extractError(data)
    if (res.status === 401 && opts.token === undefined) {
      window.dispatchEvent(new Event(UNAUTHORIZED_EVENT))
    }
    throw new ApiError(
      message || (res.status === 401 ? 'Unauthorized: invalid admin token' : `${res.status} ${res.statusText || 'Request failed'}`),
      res.status,
      type,
      code,
    )
  }
  return data as T
}

const get = <T>(path: string, query?: Query, signal?: AbortSignal) => request<T>('GET', path, { query, signal })
const post = <T>(path: string, body?: unknown) => request<T>('POST', path, { body: body ?? {} })
const patch = <T>(path: string, body: unknown) => request<T>('PATCH', path, { body })
const del = <T>(path: string) => request<T>('DELETE', path)

const enc = encodeURIComponent

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface Ok {
  ok: boolean
}

// Dashboard ----------------------------------------------------------------

export interface OverviewTotals {
  requests: number
  errors: number
  error_rate: number
  p50_ms: number | null
  p95_ms: number | null
  spend_inr: number
  tokens_in: number
  tokens_out: number
  cache_hits: number
  cache_hit_rate: number
  fallbacks: number
  fallback_rate: number
  p50_overhead_ms: number | null
  p95_overhead_ms: number | null
  pii_redactions: number
  blocked: number
}

export interface OverviewTeamRow {
  team_id: string | null
  team_name: string | null
  requests: number
  errors: number
  error_rate: number
  p50_ms: number | null
  p95_ms: number | null
  spend_inr: number
  tokens_in: number
  tokens_out: number
  cache_hits: number
  cache_hit_rate: number
  fallbacks: number
}

export interface OverviewModelRow {
  model: string
  provider: string
  requests: number
  errors: number
  error_rate: number
  p50_ms: number | null
  p95_ms: number | null
  spend_inr: number
}

export interface TimeseriesPoint {
  bucket: string
  requests: number
  errors: number
  p50_ms: number | null
  p95_ms: number | null
  spend_inr: number
  cache_hits: number
}

export interface Overview {
  window_hours: number
  totals: OverviewTotals
  by_team: OverviewTeamRow[]
  by_model: OverviewModelRow[]
  timeseries: TimeseriesPoint[]
}

// Teams & keys ---------------------------------------------------------------

export type BudgetPeriod = 'daily' | 'monthly' | 'total'
export const BUDGET_PERIODS: BudgetPeriod[] = ['daily', 'monthly', 'total']

export interface TeamUsage {
  spent_inr: number
  tokens: number
  period: string
  period_id: string
  budget_inr: number | null
  token_budget: number | null
}

export interface BlockedTopicSpec {
  name: string
  description?: string
  keywords?: string[]
  examples?: string[]
}

export type BlockedTopic = string | BlockedTopicSpec

export interface Team {
  id: string
  name: string
  budget_inr: number | null
  token_budget: number | null
  budget_period: BudgetPeriod
  blocked_topics: BlockedTopic[] | null
  default_route: string
  allowed_models: string[] | null
  cache_enabled: boolean
  cache_threshold: number
  cache_ttl_s: number
  cache_max_temperature: number
  pii_restore: boolean
  pii_redact_output: boolean
  is_eval: boolean
  created_at: string
  updated_at: string
  key_count: number
  usage?: TeamUsage | null
}

export type KeyStatus = 'active' | 'revoked'

export interface ApiKey {
  id: string
  team_id: string
  name: string | null
  key_prefix: string
  rpm_limit: number | null
  status: KeyStatus | string
  created_at: string
  last_used_at: string | null
}

export interface TeamDetail extends Team {
  keys: ApiKey[]
}

export interface TeamMutable {
  name?: string
  budget_inr?: number | null
  token_budget?: number | null
  budget_period?: BudgetPeriod
  blocked_topics?: BlockedTopic[]
  /** Cannot be null (server default is "default"). */
  default_route?: string
  allowed_models?: string[] | null
  cache_enabled?: boolean
  cache_threshold?: number
  cache_ttl_s?: number
  cache_max_temperature?: number
  pii_restore?: boolean
  pii_redact_output?: boolean
}

export interface CreateTeamBody extends TeamMutable {
  name: string
  rpm?: number | null
}

export interface CreateTeamResponse {
  team: Team
  api_key: string
  key: ApiKey
}

export interface CreateKeyBody {
  name?: string
  rpm_limit?: number | null
}

export interface CreateKeyResponse {
  api_key: string
  key: ApiKey
}

export interface UpdateKeyBody {
  rpm_limit?: number | null
  status?: KeyStatus
  name?: string
}

// Routing, models, providers ---------------------------------------------------

export type Strategy = 'cheapest' | 'fastest' | 'best_quality' | 'ab'
export const STRATEGIES: Strategy[] = ['cheapest', 'fastest', 'best_quality', 'ab']

export interface AbVariant {
  name: string
  model: string
  weight: number
}

export interface ShadowConfig {
  model: string
  sample_rate: number
}

export interface RouteConfig {
  variants?: AbVariant[]
  shadow?: ShadowConfig | null
  strict?: boolean
  [key: string]: unknown
}

export interface RoutePolicy {
  id: string
  team_id: string | null
  team_name: string | null
  name: string
  strategy: Strategy
  candidates: string[]
  config: RouteConfig | null
}

export interface RouteBody {
  team_id: string | null
  name: string
  strategy: Strategy
  candidates: string[]
  config: RouteConfig
}

export interface ModelInfo {
  id: string
  provider: string
  enabled: boolean
  upstream: string | null
  price_in_inr_per_m: number
  price_out_inr_per_m: number
  quality: number | null
  tools: boolean
  json_schema: boolean
  context: number | null
  last_resort: boolean
}

export type BreakerState = 'closed' | 'open' | 'half_open'

export interface Breaker {
  state: BreakerState
  reason: string | null
  opens: number
  cooldown_s: number | null
  half_open_in_s: number | null
  /** ISO string or epoch seconds (the gateway reports epoch seconds). */
  opened_at: string | number | null
  changed_at: string | number | null
}

export interface ProvidersStatus {
  breakers: Record<string, Breaker>
  /** EWMA latency keyed by "<model>|total" and "<model>|ttft" (streaming time-to-first-token). */
  latency_ms: Record<string, number>
}

export interface BreakerBody {
  state: BreakerState
  cooldown_s?: number
}

// Prompts ----------------------------------------------------------------------

export interface PromptMessage {
  role: string
  content: string
}

export interface PromptVariable {
  name: string
  description?: string | null
  default?: unknown
}

export interface PromptParams {
  temperature?: number
  max_tokens?: number
  response_format?: unknown
  [key: string]: unknown
}

export interface Prompt {
  id: string
  team_id: string | null
  name: string
  description: string | null
  labels: Record<string, number>
  latest_version: number
  created_at: string
}

export interface PromptVersion {
  version: number
  template: PromptMessage[]
  variables: PromptVariable[] | null
  params: PromptParams | null
  notes: string | null
  created_by: string | null
  created_at: string
}

export interface LabelHistoryEntry {
  label: string
  from_version: number | null
  to_version: number
  actor: string | null
  at: string
}

export interface PromptDetail extends Prompt {
  versions: PromptVersion[]
  history: LabelHistoryEntry[]
}

export interface CreatePromptBody {
  name: string
  description?: string
  team_id?: string | null
  template: PromptMessage[]
  variables?: PromptVariable[]
  params?: PromptParams
  notes?: string
}

export interface NewVersionBody {
  template: PromptMessage[]
  variables?: PromptVariable[]
  params?: PromptParams
  notes?: string
}

export interface PromoteResponse {
  ok: boolean
  label: string
  version: number
}

export interface RenderBody {
  version?: number
  label?: string
  variables: Record<string, unknown>
}

export interface RenderResponse {
  version?: number
  messages: PromptMessage[]
  params: PromptParams
}

// Evals ------------------------------------------------------------------------

export type ScorerType = 'exact' | 'contains' | 'json_match'
export const SCORER_TYPES: ScorerType[] = ['exact', 'contains', 'json_match']

export interface Scorer {
  type: ScorerType | string
  field?: string | null
}

export interface Dataset {
  id: string
  name: string
  description: string | null
  scorer: Scorer | string | null
  item_count: number
  created_at: string
}

export interface DatasetItemInput {
  variables: Record<string, unknown>
  expected: unknown
  tags?: string[]
}

export interface DatasetItem {
  id: string
  variables: Record<string, unknown>
  expected: unknown
  tags: string[] | null
}

export interface DatasetDetail extends Dataset {
  items: DatasetItem[]
}

export interface CreateDatasetBody {
  name: string
  description?: string
  scorer?: { type: ScorerType; field?: string }
  items: DatasetItemInput[]
}

export type EvalStatus = 'queued' | 'running' | 'done' | 'failed'

export interface EvalCell {
  prompt_version: number
  model: string
  n: number
  passed: number
  accuracy: number
  errors: number
  p50_ms: number | null
  p95_ms: number | null
  avg_latency_ms: number | null
  avg_cost_inr: number
  total_cost_inr: number
  tokens_in: number
  tokens_out: number
}

export interface EvalSummary {
  cells?: EvalCell[]
  best?: { prompt_version: number; model: string } | null
}

export interface EvalRun {
  id: string
  dataset_id: string
  dataset_name: string | null
  prompt_id: string
  prompt_name: string | null
  versions: number[]
  models: string[]
  status: EvalStatus
  progress: number
  total: number
  summary: EvalSummary | null
  error: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
}

export interface EvalResult {
  item_id: string
  prompt_version: number
  model: string
  output: unknown
  expected: unknown
  variables?: Record<string, unknown> | null
  score: number | null
  passed: boolean
  latency_ms: number | null
  cost_inr: number | null
  tokens_in: number | null
  tokens_out: number | null
  served_by: string | null
  error: string | null
  trace_id: string | null
}

export interface EvalRunDetail extends EvalRun {
  results: EvalResult[]
}

export interface CreateEvalBody {
  dataset_id: string
  prompt_id: string
  versions: number[]
  models: string[]
}

// Traces -----------------------------------------------------------------------

export interface TraceSummary {
  request_id: string
  ts: string
  team_id: string | null
  team_name: string | null
  route: string | null
  strategy: string | null
  model: string | null
  provider: string | null
  status: string
  http_status: number | null
  error_code: string | null
  stream: boolean
  cache: string | null
  cache_similarity: number | null
  fallback: boolean
  attempt_count: number
  tokens_in: number | null
  tokens_out: number | null
  cost_inr: number | null
  latency_ms: number | null
  ttft_ms: number | null
  overhead_ms: number | null
  prompt_ref: string | null
  ab_variant: string | null
  pii_total: number | null
  session_id: string | null
  tags: string[] | Record<string, unknown> | null
  is_shadow: boolean
}

export interface TraceAttempt {
  model: string
  provider: string
  outcome: string
  ms: number | null
  error?: string | null
  status?: number | string | null
  kind?: string | null
}

export interface ToolCall {
  id: string
  name: string
  arguments: unknown
}

export interface TraceDetail extends TraceSummary {
  requested_model: string | null
  primary_model: string | null
  error_message: string | null
  attempts: TraceAttempt[] | null
  pii_counts: Record<string, number> | null
  blocked_reason: string | null
  schema_status: string | null
  schema_errors: unknown[] | null
  tool_errors: unknown[] | null
  input_preview: string | null
  output_preview: string | null
  tool_calls: ToolCall[] | null
  finish_reason: string | null
  usage_estimated: boolean | null
  chaos: string | null
  cache_reason?: string | null
  cached_tokens?: number | null
  provider_ms?: number | null
}

export interface TraceFilters {
  team_id?: string
  status?: string
  model?: string
  route?: string
  cache?: string
  session_id?: string
  q?: string
  hours?: number
  limit?: number
  before?: string
}

// Shadow / A-B / cache / audit -------------------------------------------------------

export interface ShadowSummaryRow {
  route: string
  primary_model: string
  candidate_model: string
  n: number
  avg_similarity: number | null
  candidate_wins: number
  primary_wins: number
  ties: number
  candidate_errors: number
  primary_p50_ms: number | null
  candidate_p50_ms: number | null
  primary_cost_inr: number | null
  candidate_cost_inr: number | null
}

export interface ShadowRecent {
  id: string
  created_at: string
  route: string
  primary_model: string
  candidate_model: string
  similarity: number | null
  judge: string | null
  primary_latency_ms: number | null
  candidate_latency_ms: number | null
  primary_cost_inr: number | null
  candidate_cost_inr: number | null
  candidate_error: string | null
  trace_id: string | null
}

export interface ShadowReport {
  summary: ShadowSummaryRow[]
  recent: ShadowRecent[]
}

export interface AbRow {
  route: string
  ab_variant: string
  model: string
  requests: number
  errors: number
  error_rate: number
  p50_ms: number | null
  p95_ms: number | null
  avg_cost_inr: number | null
  feedback_n: number
  feedback_avg: number | null
}

export interface CacheTeamRow {
  team_name: string
  lookups: number
  hits_exact: number
  hits_semantic: number
  hit_rate: number
}

export interface CacheReport {
  by_team: CacheTeamRow[]
  entries: number
}

export interface AuditEntry {
  id: string | number
  actor: string | null
  action: string
  target: string | null
  details: unknown
  at: string
}

// ---------------------------------------------------------------------------
// Endpoints
// ---------------------------------------------------------------------------

export const api = {
  // Dashboard
  overview: (hours: number, teamId?: string) => get<Overview>('/overview', { hours, team_id: teamId }),

  // Teams
  teams: (includeEval = false) => get<Team[]>('/teams', { include_eval: includeEval }),
  authMode: () => get<{ login_required: boolean }>('/auth-mode'),
  validateToken: (token: string) => request<Team[]>('GET', '/teams', { token, query: { include_eval: false } }),
  team: (id: string) => get<TeamDetail>(`/teams/${enc(id)}`),
  createTeam: (body: CreateTeamBody) => post<CreateTeamResponse>('/teams', body),
  updateTeam: (id: string, body: TeamMutable) => patch<Team>(`/teams/${enc(id)}`, body),
  deleteTeam: (id: string) => del<Ok>(`/teams/${enc(id)}`),
  teamKeys: (id: string) => get<ApiKey[]>(`/teams/${enc(id)}/keys`),
  createKey: (teamId: string, body: CreateKeyBody) => post<CreateKeyResponse>(`/teams/${enc(teamId)}/keys`, body),
  updateKey: (keyId: string, body: UpdateKeyBody) => patch<ApiKey>(`/keys/${enc(keyId)}`, body),
  revokeKey: (keyId: string) => del<Ok>(`/keys/${enc(keyId)}`),
  purgeCache: (teamId: string) => post<{ purged: number }>(`/teams/${enc(teamId)}/cache/purge`),

  // Routing / models / providers
  routes: () => get<RoutePolicy[]>('/routes'),
  createRoute: (body: RouteBody) => post<RoutePolicy>('/routes', body),
  updateRoute: (id: string, body: Partial<RouteBody>) => patch<RoutePolicy>(`/routes/${enc(id)}`, body),
  deleteRoute: (id: string) => del<Ok>(`/routes/${enc(id)}`),
  models: () => get<ModelInfo[]>('/models'),
  providers: () => get<ProvidersStatus>('/providers'),
  setBreaker: (provider: string, body: BreakerBody) => post<ProvidersStatus>(`/providers/${enc(provider)}/breaker`, body),

  // Prompts
  prompts: () => get<Prompt[]>('/prompts'),
  prompt: (id: string) => get<PromptDetail>(`/prompts/${enc(id)}`),
  createPrompt: (body: CreatePromptBody) => post<Prompt>('/prompts', body),
  createVersion: (id: string, body: NewVersionBody) => post<{ version: number }>(`/prompts/${enc(id)}/versions`, body),
  promote: (id: string, version: number, label: string) =>
    post<PromoteResponse>(`/prompts/${enc(id)}/promote`, { version, label }),
  render: (id: string, body: RenderBody) => post<RenderResponse>(`/prompts/${enc(id)}/render`, body),

  // Evals
  datasets: () => get<Dataset[]>('/datasets'),
  dataset: (id: string) => get<DatasetDetail>(`/datasets/${enc(id)}`),
  createDataset: (body: CreateDatasetBody) => post<Dataset>('/datasets', body),
  addDatasetItems: (id: string, items: DatasetItemInput[]) =>
    post<{ added: number }>(`/datasets/${enc(id)}/items`, { items }),
  evals: () => get<EvalRun[]>('/evals'),
  evalRun: (id: string) => get<EvalRunDetail>(`/evals/${enc(id)}`),
  createEval: (body: CreateEvalBody) => post<EvalRun>('/evals', body),

  // Traces
  traces: (filters: TraceFilters) => get<TraceSummary[]>('/traces', { ...filters }),
  trace: (id: string) => get<TraceDetail>(`/traces/${enc(id)}`),

  // Experiments / cache / audit
  shadow: (hours: number) => get<ShadowReport>('/shadow', { hours }),
  ab: (hours: number) => get<AbRow[]>('/ab', { hours }),
  cache: (hours: number) => get<CacheReport>('/cache', { hours }),
  audit: (limit = 100) => get<AuditEntry[]>('/audit', { limit }),
}

export function errorMessage(err: unknown): string {
  if (!err) return 'Unknown error'
  if (err instanceof Error) return err.message
  return String(err)
}
