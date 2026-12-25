import { useMemo } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  LineChart,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import {
  Activity,
  Ban,
  CircleX,
  Cpu,
  EyeOff,
  Gauge,
  IndianRupee,
  LayoutDashboard,
  RefreshCw,
  Shuffle,
  Timer,
  Zap,
} from 'lucide-react'
import { api } from '../api'
import type { OverviewModelRow, OverviewTeamRow } from '../api'
import { useTeams } from '../lib/queries'
import { WINDOW_OPTIONS, bucketLabel, compact, inr, ms, num, pct } from '../lib/format'
import {
  Card,
  CardsSkeleton,
  EmptyState,
  ErrorAlert,
  PageHeader,
  ProgressBar,
  Segmented,
  Skeleton,
  StatCard,
  TableWrap,
  Spinner,
  useNow,
} from '../components/ui'
import { COLORS, ChartBox, axisTick, tooltipStyle } from '../components/charts'

export default function Dashboard() {
  const [params, setParams] = useSearchParams()
  const hours = Number(params.get('hours') ?? 24) || 24
  const teamId = params.get('team_id') ?? ''
  const teams = useTeams(true)
  const now = useNow()

  const q = useQuery({
    queryKey: ['overview', hours, teamId],
    queryFn: () => api.overview(hours, teamId || undefined),
    refetchInterval: 15_000,
    placeholderData: keepPreviousData,
  })

  const setParam = (k: string, v: string) => {
    const next = new URLSearchParams(params)
    if (v) next.set(k, v)
    else next.delete(k)
    setParams(next, { replace: true })
  }

  const data = q.data
  const t = data?.totals
  const series = data?.timeseries ?? []
  const byTeam = useMemo(() => [...(data?.by_team ?? [])].sort((a, b) => b.spend_inr - a.spend_inr), [data])
  const byModel = useMemo(() => [...(data?.by_model ?? [])].sort((a, b) => b.requests - a.requests), [data])
  const totalSpend = t?.spend_inr ?? 0

  return (
    <div>
      <PageHeader
        icon={<LayoutDashboard className="h-5 w-5 text-tomato-500" />}
        title="Dashboard"
        subtitle={
          <span className="inline-flex items-center gap-2">
            Gateway traffic, latency, spend and guardrails
            {q.dataUpdatedAt > 0 && (
              <span className="text-xs text-slate-400">
                · updated {Math.max(0, Math.round((now - q.dataUpdatedAt) / 1000))}s ago · auto-refresh 15s
              </span>
            )}
          </span>
        }
        actions={
          <>
            <select
              className="input w-auto"
              value={teamId}
              onChange={(e) => setParam('team_id', e.target.value)}
              aria-label="Team filter"
            >
              <option value="">All teams</option>
              {(teams.data ?? []).map((tm) => (
                <option key={tm.id} value={tm.id}>
                  {tm.name}
                  {tm.is_eval ? ' (eval)' : ''}
                </option>
              ))}
            </select>
            <Segmented options={WINDOW_OPTIONS} value={hours} onChange={(v) => setParam('hours', String(v))} />
            <button className="btn btn-secondary" onClick={() => q.refetch()} disabled={q.isFetching}>
              {q.isFetching ? <Spinner /> : <RefreshCw className="h-4 w-4" />}
            </button>
          </>
        }
      />

      {q.isError && <ErrorAlert error={q.error} onRetry={() => q.refetch()} className="mb-4" />}

      {!t ? (
        q.isLoading ? <CardsSkeleton count={10} className="xl:grid-cols-5" /> : null
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5">
          <StatCard
            label="Requests"
            value={compact(t.requests)}
            sub={`${compact(t.tokens_in)} in · ${compact(t.tokens_out)} out tokens`}
            icon={<Activity className="h-4 w-4" />}
            accent="blue"
          />
          <StatCard
            label="Error rate"
            value={pct(t.error_rate, 2)}
            sub={`${num(t.errors)} errors`}
            icon={<CircleX className="h-4 w-4" />}
            accent={t.error_rate > 0.05 ? 'red' : 'slate'}
          />
          <StatCard label="Latency p50" value={ms(t.p50_ms)} sub="end-to-end" icon={<Timer className="h-4 w-4" />} accent="green" />
          <StatCard label="Latency p95" value={ms(t.p95_ms)} sub="end-to-end" icon={<Gauge className="h-4 w-4" />} accent="amber" />
          <StatCard
            label="Spend"
            value={inr(t.spend_inr)}
            sub={`last ${hours >= 168 ? '7 days' : `${hours}h`}`}
            icon={<IndianRupee className="h-4 w-4" />}
            accent="tomato"
          />
          <StatCard
            label="Cache hit rate"
            value={pct(t.cache_hit_rate)}
            sub={`${num(t.cache_hits)} hits`}
            icon={<Zap className="h-4 w-4" />}
            accent="blue"
          />
          <StatCard
            label="Fallback rate"
            value={pct(t.fallback_rate)}
            sub={`${num(t.fallbacks)} fallbacks`}
            icon={<Shuffle className="h-4 w-4" />}
            accent="amber"
          />
          <StatCard
            label="Gateway overhead p95"
            value={ms(t.p95_overhead_ms)}
            sub={`p50 ${ms(t.p50_overhead_ms)}`}
            icon={<Cpu className="h-4 w-4" />}
            accent="violet"
          />
          <StatCard label="PII redactions" value={num(t.pii_redactions)} sub="entities masked" icon={<EyeOff className="h-4 w-4" />} accent="violet" />
          <StatCard label="Blocked" value={num(t.blocked)} sub="guardrail / budget blocks" icon={<Ban className="h-4 w-4" />} accent="red" />
        </div>
      )}

      <div className="mt-6 grid grid-cols-1 gap-4 xl:grid-cols-3">
        <Card title="Requests & errors" subtitle={hours <= 6 ? '5-minute buckets' : 'hourly buckets'}>
          {series.length === 0 ? (
            q.isLoading ? <Skeleton className="h-64" /> : <EmptyState title="No traffic in this window" />
          ) : (
            <ChartBox>
              <ComposedChart data={series} margin={{ top: 5, right: 5, left: -10, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#eef2f7" vertical={false} />
                <XAxis dataKey="bucket" tick={axisTick} tickFormatter={(v) => bucketLabel(String(v), hours)} minTickGap={24} />
                <YAxis yAxisId="l" tick={axisTick} allowDecimals={false} />
                <YAxis yAxisId="r" orientation="right" tick={axisTick} allowDecimals={false} />
                <Tooltip contentStyle={tooltipStyle} labelFormatter={(v) => bucketLabel(String(v), hours)} />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Bar yAxisId="l" dataKey="requests" name="Requests" fill={COLORS.blue} radius={[2, 2, 0, 0]} />
                <Line yAxisId="r" dataKey="errors" name="Errors" stroke={COLORS.tomato} strokeWidth={2} dot={false} />
              </ComposedChart>
            </ChartBox>
          )}
        </Card>
        <Card title="Latency" subtitle="p50 / p95 (ms)">
          {series.length === 0 ? (
            q.isLoading ? <Skeleton className="h-64" /> : <EmptyState title="No traffic in this window" />
          ) : (
            <ChartBox>
              <LineChart data={series} margin={{ top: 5, right: 5, left: -10, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#eef2f7" vertical={false} />
                <XAxis dataKey="bucket" tick={axisTick} tickFormatter={(v) => bucketLabel(String(v), hours)} minTickGap={24} />
                <YAxis tick={axisTick} />
                <Tooltip
                  contentStyle={tooltipStyle}
                  labelFormatter={(v) => bucketLabel(String(v), hours)}
                  formatter={(v) => ms(Number(v))}
                />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Line dataKey="p50_ms" name="p50" stroke={COLORS.blue} strokeWidth={2} dot={false} connectNulls />
                <Line dataKey="p95_ms" name="p95" stroke={COLORS.tomato} strokeWidth={2} dot={false} connectNulls />
              </LineChart>
            </ChartBox>
          )}
        </Card>
        <Card title="Spend" subtitle="₹ per bucket">
          {series.length === 0 ? (
            q.isLoading ? <Skeleton className="h-64" /> : <EmptyState title="No spend in this window" />
          ) : (
            <ChartBox>
              <AreaChart data={series} margin={{ top: 5, right: 5, left: -5, bottom: 0 }}>
                <defs>
                  <linearGradient id="spendFill" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor={COLORS.tomato} stopOpacity={0.35} />
                    <stop offset="100%" stopColor={COLORS.tomato} stopOpacity={0.02} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="#eef2f7" vertical={false} />
                <XAxis dataKey="bucket" tick={axisTick} tickFormatter={(v) => bucketLabel(String(v), hours)} minTickGap={24} />
                <YAxis tick={axisTick} tickFormatter={(v) => `₹${compact(Number(v))}`} />
                <Tooltip
                  contentStyle={tooltipStyle}
                  labelFormatter={(v) => bucketLabel(String(v), hours)}
                  formatter={(v) => inr(Number(v))}
                />
                <Area dataKey="spend_inr" name="Spend" stroke={COLORS.tomato} strokeWidth={2} fill="url(#spendFill)" />
              </AreaChart>
            </ChartBox>
          )}
        </Card>
      </div>

      <div className="mt-6 grid grid-cols-1 gap-4 xl:grid-cols-5">
        <Card title="Spend by team" className="xl:col-span-2">
          {byTeam.length === 0 ? (
            q.isLoading ? <Skeleton className="h-64" /> : <EmptyState title="No team activity" />
          ) : (
            <ChartBox height={byTeam.length > 8 ? 'h-96' : 'h-64'}>
              <BarChart data={byTeam.slice(0, 12)} layout="vertical" margin={{ top: 0, right: 16, left: 8, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#eef2f7" horizontal={false} />
                <XAxis type="number" tick={axisTick} tickFormatter={(v) => `₹${compact(Number(v))}`} />
                <YAxis type="category" dataKey="team_name" tick={axisTick} width={110} />
                <Tooltip contentStyle={tooltipStyle} formatter={(v) => inr(Number(v))} />
                <Bar dataKey="spend_inr" name="Spend" fill={COLORS.tomato} radius={[0, 3, 3, 0]} />
              </BarChart>
            </ChartBox>
          )}
        </Card>
        <Card title="Teams" subtitle="Spend, latency and errors per team" className="xl:col-span-3" bodyClassName="p-0">
          <TeamTable rows={byTeam} totalSpend={totalSpend} loading={q.isLoading} />
        </Card>
      </div>

      <Card title="By model" className="mt-6" bodyClassName="p-0">
        <ModelTable rows={byModel} loading={q.isLoading} />
      </Card>
    </div>
  )
}

function TeamTable({ rows, totalSpend, loading }: { rows: OverviewTeamRow[]; totalSpend: number; loading: boolean }) {
  if (!rows.length) return loading ? <Skeleton className="m-4 h-40" /> : <EmptyState title="No team activity in this window" />
  return (
    <TableWrap>
      <table className="tbl">
        <thead>
          <tr>
            <th>Team</th>
            <th className="text-right">Requests</th>
            <th>Spend</th>
            <th className="text-right">p50</th>
            <th className="text-right">p95</th>
            <th className="text-right">Error rate</th>
            <th className="text-right">Cache hit</th>
            <th className="text-right">Fallbacks</th>
            <th className="text-right">Tokens in / out</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.team_id ?? r.team_name ?? 'unknown'}>
              <td className="font-medium">
                {r.team_id ? (
                  <Link className="link" to={`/teams/${r.team_id}`}>
                    {r.team_name ?? r.team_id}
                  </Link>
                ) : (
                  r.team_name ?? '—'
                )}
              </td>
              <td className="text-right tabular-nums">{num(r.requests)}</td>
              <td className="min-w-[160px]">
                <div className="flex items-center gap-2">
                  <span className="w-20 tabular-nums">{inr(r.spend_inr)}</span>
                  <ProgressBar value={r.spend_inr} max={totalSpend || 1} tone="tomato" className="w-16" />
                </div>
              </td>
              <td className="text-right tabular-nums">{ms(r.p50_ms)}</td>
              <td className="text-right tabular-nums">{ms(r.p95_ms)}</td>
              <td className={`text-right tabular-nums ${r.error_rate > 0.05 ? 'font-medium text-red-600' : ''}`}>{pct(r.error_rate, 2)}</td>
              <td className="text-right tabular-nums">{pct(r.cache_hit_rate)}</td>
              <td className="text-right tabular-nums">{num(r.fallbacks)}</td>
              <td className="text-right tabular-nums text-slate-500">
                {compact(r.tokens_in)} / {compact(r.tokens_out)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </TableWrap>
  )
}

function ModelTable({ rows, loading }: { rows: OverviewModelRow[]; loading: boolean }) {
  if (!rows.length) return loading ? <Skeleton className="m-4 h-40" /> : <EmptyState title="No model traffic in this window" />
  return (
    <TableWrap>
      <table className="tbl">
        <thead>
          <tr>
            <th>Model</th>
            <th>Provider</th>
            <th className="text-right">Requests</th>
            <th className="text-right">Errors</th>
            <th className="text-right">Error rate</th>
            <th className="text-right">p50</th>
            <th className="text-right">p95</th>
            <th className="text-right">Spend</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={`${r.provider}|${r.model}`}>
              <td className="font-mono text-xs">
                <Link className="hover:underline" to={`/traces?model=${encodeURIComponent(r.model)}`}>
                  {r.model}
                </Link>
              </td>
              <td>{r.provider}</td>
              <td className="text-right tabular-nums">{num(r.requests)}</td>
              <td className="text-right tabular-nums">{num(r.errors)}</td>
              <td className={`text-right tabular-nums ${r.error_rate > 0.05 ? 'font-medium text-red-600' : ''}`}>{pct(r.error_rate, 2)}</td>
              <td className="text-right tabular-nums">{ms(r.p50_ms)}</td>
              <td className="text-right tabular-nums">{ms(r.p95_ms)}</td>
              <td className="text-right tabular-nums">{inr(r.spend_inr)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </TableWrap>
  )
}
