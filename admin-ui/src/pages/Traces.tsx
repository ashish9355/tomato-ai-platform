import { useEffect, useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useInfiniteQuery } from '@tanstack/react-query'
import { Funnel, RefreshCw, ScrollText, Search, Shuffle, X } from 'lucide-react'
import { api } from '../api'
import type { TraceFilters, TraceSummary } from '../api'
import { useModels, useRoutePolicies, useTeams } from '../lib/queries'
import { inr6, ms, num, shortId } from '../lib/format'
import { CacheBadge, StatusBadge } from '../components/badges'
import { Badge, Card, EmptyState, ErrorAlert, PageHeader, RelTime, Spinner, TableSkeleton, TableWrap } from '../components/ui'

const PAGE_SIZE = 100
const TEXT_KEYS = ['status', 'model', 'route', 'session_id', 'q'] as const
const HOURS = [
  { label: '1h', value: 1 },
  { label: '6h', value: 6 },
  { label: '24h', value: 24 },
  { label: '3d', value: 72 },
  { label: '7d', value: 168 },
  { label: '30d', value: 720 },
]

export default function Traces() {
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  const teams = useTeams(true)
  const models = useModels()
  const routes = useRoutePolicies()

  const filters: TraceFilters = useMemo(
    () => ({
      team_id: params.get('team_id') || undefined,
      status: params.get('status') || undefined,
      model: params.get('model') || undefined,
      route: params.get('route') || undefined,
      cache: params.get('cache') || undefined,
      session_id: params.get('session_id') || undefined,
      q: params.get('q') || undefined,
      hours: Number(params.get('hours') || 24) || 24,
    }),
    [params],
  )

  const [draft, setDraft] = useState<Record<string, string>>({})
  useEffect(() => {
    const d: Record<string, string> = {}
    for (const k of TEXT_KEYS) d[k] = params.get(k) ?? ''
    setDraft(d)
  }, [params])

  const update = (patch: Record<string, string | undefined>) => {
    const next = new URLSearchParams(params)
    for (const [k, v] of Object.entries(patch)) {
      if (v) next.set(k, v)
      else next.delete(k)
    }
    setParams(next)
  }

  const applyDraft = (e?: FormEvent) => {
    e?.preventDefault()
    update(Object.fromEntries(TEXT_KEYS.map((k) => [k, draft[k]?.trim() || undefined])))
  }

  const q = useInfiniteQuery({
    queryKey: ['traces', filters],
    queryFn: ({ pageParam }) => api.traces({ ...filters, limit: PAGE_SIZE, before: pageParam }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => (last.length >= PAGE_SIZE ? last[last.length - 1]?.ts : undefined),
  })

  const rows: TraceSummary[] = useMemo(() => q.data?.pages.flat() ?? [], [q.data])
  const activeCount = Object.entries(filters).filter(([k, v]) => k !== 'hours' && v).length

  return (
    <div>
      <PageHeader
        icon={<ScrollText className="h-5 w-5 text-tomato-500" />}
        title="Traces"
        subtitle="Every gateway request — newest first. Click a row for attempts, fallbacks, PII and payload previews."
        actions={
          <button className="btn btn-secondary" onClick={() => q.refetch()} disabled={q.isFetching}>
            {q.isFetching && !q.isFetchingNextPage ? <Spinner /> : <RefreshCw className="h-4 w-4" />} Refresh
          </button>
        }
      />

      <Card className="mb-4" bodyClassName="p-3">
        <form onSubmit={applyDraft} className="grid grid-cols-2 gap-2 md:grid-cols-4 xl:grid-cols-9">
          <select className="input" value={filters.team_id ?? ''} onChange={(e) => update({ team_id: e.target.value })} aria-label="Team">
            <option value="">All teams</option>
            {(teams.data ?? []).map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
          </select>
          <input
            className="input"
            list="trace-status"
            placeholder="Status"
            value={draft.status ?? ''}
            onChange={(e) => setDraft({ ...draft, status: e.target.value })}
          />
          <datalist id="trace-status">
            <option value="ok" />
            <option value="error" />
            <option value="blocked" />
            <option value="rate_limited" />
            <option value="budget_exceeded" />
          </datalist>
          <input
            className="input"
            list="trace-models"
            placeholder="Model"
            value={draft.model ?? ''}
            onChange={(e) => setDraft({ ...draft, model: e.target.value })}
          />
          <datalist id="trace-models">
            {(models.data ?? []).map((m) => (
              <option key={m.id} value={m.id} />
            ))}
          </datalist>
          <input
            className="input"
            list="trace-routes"
            placeholder="Route"
            value={draft.route ?? ''}
            onChange={(e) => setDraft({ ...draft, route: e.target.value })}
          />
          <datalist id="trace-routes">
            {[...new Set((routes.data ?? []).map((r) => r.name))].map((n) => (
              <option key={n} value={n} />
            ))}
          </datalist>
          <select className="input" value={filters.cache ?? ''} onChange={(e) => update({ cache: e.target.value })} aria-label="Cache">
            <option value="">Any cache</option>
            <option value="hit-exact">hit-exact</option>
            <option value="hit-semantic">hit-semantic</option>
            <option value="miss">miss</option>
            <option value="bypass">bypass</option>
          </select>
          <input
            className="input"
            placeholder="Session id"
            value={draft.session_id ?? ''}
            onChange={(e) => setDraft({ ...draft, session_id: e.target.value })}
          />
          <div className="relative col-span-2 md:col-span-2">
            <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-slate-400" />
            <input
              className="input pl-8"
              placeholder="Search text / request id…"
              value={draft.q ?? ''}
              onChange={(e) => setDraft({ ...draft, q: e.target.value })}
            />
          </div>
          <div className="col-span-2 flex gap-2 md:col-span-4 xl:col-span-1">
            <select
              className="input"
              value={filters.hours}
              onChange={(e) => update({ hours: e.target.value })}
              aria-label="Time window"
            >
              {HOURS.map((h) => (
                <option key={h.value} value={h.value}>
                  {h.label}
                </option>
              ))}
            </select>
            <button type="submit" className="btn btn-primary" title="Apply filters">
              <Funnel className="h-4 w-4" />
            </button>
          </div>
        </form>
        {activeCount > 0 && (
          <div className="mt-2 flex flex-wrap items-center gap-1.5 text-xs">
            <span className="text-slate-500">Active filters:</span>
            {Object.entries(filters)
              .filter(([k, v]) => k !== 'hours' && v)
              .map(([k, v]) => (
                <button
                  key={k}
                  className="inline-flex items-center gap-1 rounded-full bg-tomato-50 px-2 py-0.5 text-tomato-700 ring-1 ring-inset ring-tomato-200 hover:bg-tomato-100"
                  onClick={() => update({ [k]: undefined })}
                >
                  {k}: {k === 'team_id' ? teams.data?.find((t) => t.id === v)?.name ?? String(v) : String(v)}
                  <X className="h-3 w-3" />
                </button>
              ))}
            <button className="text-slate-500 underline hover:text-slate-700" onClick={() => setParams(new URLSearchParams({ hours: String(filters.hours) }))}>
              clear all
            </button>
          </div>
        )}
      </Card>

      {q.isError && <ErrorAlert error={q.error} onRetry={() => q.refetch()} className="mb-4" />}

      <Card bodyClassName="p-0">
        {q.isLoading ? (
          <TableSkeleton rows={10} cols={10} />
        ) : rows.length === 0 ? (
          <EmptyState title="No traces found" description="Try widening the time window or clearing filters." />
        ) : (
          <TableWrap>
            <table className="tbl tbl-hover">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Team</th>
                  <th>Route</th>
                  <th>Model</th>
                  <th>Provider</th>
                  <th>Status</th>
                  <th>Cache</th>
                  <th title="Fallback">FB</th>
                  <th className="text-right">Tokens in/out</th>
                  <th className="text-right">Cost</th>
                  <th className="text-right">Latency</th>
                  <th className="text-right">TTFT</th>
                  <th className="text-right">Overhead</th>
                  <th>Session</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((t) => (
                  <tr key={t.request_id} onClick={() => navigate(`/traces/${t.request_id}`)}>
                    <td className="text-xs text-slate-500">
                      <RelTime ts={t.ts} />
                    </td>
                    <td>{t.team_name ?? <span className="text-slate-300">—</span>}</td>
                    <td className="text-xs">
                      {t.route ?? <span className="text-slate-300">—</span>}
                      {t.ab_variant && (
                        <Badge tone="amber" className="ml-1">
                          {t.ab_variant}
                        </Badge>
                      )}
                    </td>
                    <td className="font-mono text-xs">
                      {t.model ?? '—'}
                      {t.is_shadow && (
                        <Badge tone="violet" className="ml-1">
                          shadow
                        </Badge>
                      )}
                    </td>
                    <td className="text-xs">{t.provider ?? '—'}</td>
                    <td>
                      <StatusBadge status={t.status} httpStatus={t.http_status} />
                    </td>
                    <td>
                      <CacheBadge cache={t.cache} similarity={t.cache_similarity} />
                    </td>
                    <td>
                      {t.fallback ? (
                        <span title={`Fallback · ${t.attempt_count} attempts`} className="inline-flex items-center gap-0.5 text-amber-600">
                          <Shuffle className="h-4 w-4" />
                          <span className="text-[10px]">{t.attempt_count}</span>
                        </span>
                      ) : (
                        <span className="text-slate-300">—</span>
                      )}
                    </td>
                    <td className="text-right text-xs tabular-nums">
                      {num(t.tokens_in)} / {num(t.tokens_out)}
                    </td>
                    <td className="text-right font-mono text-xs tabular-nums">{inr6(t.cost_inr)}</td>
                    <td className="text-right tabular-nums">{ms(t.latency_ms)}</td>
                    <td className="text-right tabular-nums text-slate-500">{t.stream ? ms(t.ttft_ms) : '—'}</td>
                    <td className="text-right tabular-nums text-slate-500">{ms(t.overhead_ms)}</td>
                    <td className="font-mono text-xs">
                      {t.session_id ? (
                        <Link
                          className="link"
                          to={`/traces?session_id=${encodeURIComponent(t.session_id)}&hours=${filters.hours}`}
                          onClick={(e) => e.stopPropagation()}
                          title={t.session_id}
                        >
                          {shortId(t.session_id, 10)}
                        </Link>
                      ) : (
                        <span className="text-slate-300">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
        {rows.length > 0 && (
          <div className="flex items-center justify-between border-t border-slate-100 px-4 py-3 text-xs text-slate-500">
            <span>{rows.length} traces loaded</span>
            {q.hasNextPage ? (
              <button className="btn btn-secondary btn-sm" onClick={() => q.fetchNextPage()} disabled={q.isFetchingNextPage}>
                {q.isFetchingNextPage && <Spinner className="h-3.5 w-3.5" />} Load more
              </button>
            ) : (
              <span>End of results</span>
            )}
          </div>
        )}
      </Card>
    </div>
  )
}
