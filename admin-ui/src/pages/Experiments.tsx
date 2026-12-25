import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Bar, BarChart, CartesianGrid, Legend, Tooltip, XAxis, YAxis } from 'recharts'
import { GitCompare } from 'lucide-react'
import { api } from '../api'
import { inr, inr6, ms, num, pct } from '../lib/format'
import { COLORS, ChartBox, axisTick, tooltipStyle } from '../components/charts'
import { ModelChip } from '../components/badges'
import { Badge, Card, EmptyState, ErrorAlert, PageHeader, RelTime, Segmented, TableSkeleton, TableWrap } from '../components/ui'

const WINDOWS = [
  { label: '24h', value: 24 },
  { label: '7d', value: 168 },
  { label: '30d', value: 720 },
]

function WinTieLoss({ wins, ties, losses }: { wins: number; ties: number; losses: number }) {
  const total = wins + ties + losses
  if (!total) return <span className="text-slate-300">—</span>
  const w = (wins / total) * 100
  const t = (ties / total) * 100
  return (
    <div className="min-w-[140px]">
      <div className="mb-0.5 flex justify-between text-[11px] tabular-nums">
        <span className="text-emerald-700">{wins}W</span>
        <span className="text-slate-500">{ties}T</span>
        <span className="text-red-700">{losses}L</span>
      </div>
      <div className="flex h-2 overflow-hidden rounded-full bg-red-400">
        <div className="bg-emerald-500" style={{ width: `${w}%` }} />
        <div className="bg-slate-300" style={{ width: `${t}%` }} />
      </div>
    </div>
  )
}

function Similarity({ v }: { v: number | null | undefined }) {
  if (v == null) return <span className="text-slate-300">—</span>
  const color = v >= 0.9 ? 'bg-emerald-500' : v >= 0.75 ? 'bg-amber-500' : 'bg-red-500'
  return (
    <div className="flex items-center gap-2">
      <span className="w-10 tabular-nums">{v.toFixed(2)}</span>
      <div className="h-1.5 w-16 overflow-hidden rounded-full bg-slate-200">
        <div className={`h-full ${color}`} style={{ width: `${Math.max(0, Math.min(1, v)) * 100}%` }} />
      </div>
    </div>
  )
}

export default function Experiments() {
  const [hours, setHours] = useState(168)
  const shadow = useQuery({ queryKey: ['shadow', hours], queryFn: () => api.shadow(hours), refetchInterval: 30_000 })
  const ab = useQuery({ queryKey: ['ab', hours], queryFn: () => api.ab(hours), refetchInterval: 30_000 })

  const abRows = useMemo(
    () => [...(ab.data ?? [])].sort((a, b) => a.route.localeCompare(b.route) || a.ab_variant.localeCompare(b.ab_variant)),
    [ab.data],
  )
  const abChart = useMemo(
    () =>
      abRows.map((r) => ({
        name: `${r.route} · ${r.ab_variant}`,
        requests: r.requests,
        p50: r.p50_ms,
        p95: r.p95_ms,
        feedback: r.feedback_avg,
      })),
    [abRows],
  )

  return (
    <div>
      <PageHeader
        icon={<GitCompare className="h-5 w-5 text-tomato-500" />}
        title="Shadow & A/B experiments"
        subtitle="Compare candidate models on mirrored traffic and weighted live splits"
        actions={<Segmented options={WINDOWS} value={hours} onChange={setHours} />}
      />

      <Card title="Shadow traffic summary" subtitle="Candidate vs primary on the same requests (LLM-judge + similarity)" bodyClassName="p-0">
        {shadow.isError ? (
          <ErrorAlert error={shadow.error} onRetry={() => shadow.refetch()} className="m-4" />
        ) : shadow.isLoading ? (
          <TableSkeleton cols={8} rows={3} />
        ) : (shadow.data?.summary ?? []).length === 0 ? (
          <EmptyState title="No shadow comparisons" description="Enable shadow traffic on a routing policy to start collecting comparisons." />
        ) : (
          <TableWrap>
            <table className="tbl">
              <thead>
                <tr>
                  <th>Route</th>
                  <th>Primary → candidate</th>
                  <th className="text-right">n</th>
                  <th>Avg similarity</th>
                  <th>Candidate W / T / L</th>
                  <th className="text-right">p50 primary</th>
                  <th className="text-right">p50 candidate</th>
                  <th className="text-right">Cost primary</th>
                  <th className="text-right">Cost candidate</th>
                  <th className="text-right">Cand. errors</th>
                </tr>
              </thead>
              <tbody>
                {(shadow.data?.summary ?? []).map((s) => {
                  const fasterCand = s.candidate_p50_ms != null && s.primary_p50_ms != null && s.candidate_p50_ms < s.primary_p50_ms
                  const cheaperCand =
                    s.candidate_cost_inr != null && s.primary_cost_inr != null && s.candidate_cost_inr < s.primary_cost_inr
                  return (
                    <tr key={`${s.route}|${s.primary_model}|${s.candidate_model}`}>
                      <td className="font-medium">{s.route}</td>
                      <td>
                        <span className="inline-flex items-center gap-1">
                          <ModelChip model={s.primary_model} /> → <ModelChip model={s.candidate_model} />
                        </span>
                      </td>
                      <td className="text-right tabular-nums">{num(s.n)}</td>
                      <td>
                        <Similarity v={s.avg_similarity} />
                      </td>
                      <td>
                        <WinTieLoss wins={s.candidate_wins} ties={s.ties} losses={s.primary_wins} />
                      </td>
                      <td className="text-right tabular-nums">{ms(s.primary_p50_ms)}</td>
                      <td className={`text-right tabular-nums ${fasterCand ? 'font-medium text-emerald-700' : ''}`}>{ms(s.candidate_p50_ms)}</td>
                      <td className="text-right tabular-nums">{inr(s.primary_cost_inr)}</td>
                      <td className={`text-right tabular-nums ${cheaperCand ? 'font-medium text-emerald-700' : ''}`}>{inr(s.candidate_cost_inr)}</td>
                      <td className={`text-right tabular-nums ${s.candidate_errors ? 'text-red-600' : ''}`}>{num(s.candidate_errors)}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </TableWrap>
        )}
      </Card>

      <Card title="Recent shadow comparisons" className="mt-4" bodyClassName="p-0">
        {shadow.isLoading ? (
          <TableSkeleton cols={8} rows={4} />
        ) : (shadow.data?.recent ?? []).length === 0 ? (
          <EmptyState title="No recent comparisons" />
        ) : (
          <TableWrap className="max-h-[480px]">
            <table className="tbl">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Route</th>
                  <th>Primary → candidate</th>
                  <th>Similarity</th>
                  <th>Judge</th>
                  <th className="text-right">Latency P / C</th>
                  <th className="text-right">Cost P / C</th>
                  <th>Candidate error</th>
                  <th>Trace</th>
                </tr>
              </thead>
              <tbody>
                {(shadow.data?.recent ?? []).map((r) => (
                  <tr key={r.id}>
                    <td className="text-xs text-slate-500">
                      <RelTime ts={r.created_at} />
                    </td>
                    <td>{r.route}</td>
                    <td className="text-xs">
                      <span className="font-mono">{r.primary_model}</span> → <span className="font-mono">{r.candidate_model}</span>
                    </td>
                    <td>
                      <Similarity v={r.similarity} />
                    </td>
                    <td>
                      {r.judge ? (
                        <Badge tone={r.judge.includes('candidate') ? 'green' : r.judge.includes('primary') ? 'red' : 'gray'}>{r.judge}</Badge>
                      ) : (
                        <span className="text-slate-300">—</span>
                      )}
                    </td>
                    <td className="text-right text-xs tabular-nums">
                      {ms(r.primary_latency_ms)} / {ms(r.candidate_latency_ms)}
                    </td>
                    <td className="text-right font-mono text-xs tabular-nums">
                      {inr6(r.primary_cost_inr)} / {inr6(r.candidate_cost_inr)}
                    </td>
                    <td className="max-w-[220px] truncate text-xs text-red-600" title={r.candidate_error ?? ''}>
                      {r.candidate_error ?? ''}
                    </td>
                    <td>
                      {r.trace_id ? (
                        <Link className="link text-xs" to={`/traces/${r.trace_id}`}>
                          view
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
      </Card>

      <Card title="A/B variants" subtitle="Live traffic split per routing policy" className="mt-6" bodyClassName="p-0">
        {ab.isError ? (
          <ErrorAlert error={ab.error} onRetry={() => ab.refetch()} className="m-4" />
        ) : ab.isLoading ? (
          <TableSkeleton cols={9} rows={3} />
        ) : abRows.length === 0 ? (
          <EmptyState title="No A/B traffic" description="Create a routing policy with the ab strategy to split traffic between variants." />
        ) : (
          <TableWrap>
            <table className="tbl">
              <thead>
                <tr>
                  <th>Route</th>
                  <th>Variant</th>
                  <th>Model</th>
                  <th className="text-right">Requests</th>
                  <th className="text-right">Error rate</th>
                  <th className="text-right">p50</th>
                  <th className="text-right">p95</th>
                  <th className="text-right">Avg cost</th>
                  <th className="text-right">Feedback</th>
                </tr>
              </thead>
              <tbody>
                {abRows.map((r) => (
                  <tr key={`${r.route}|${r.ab_variant}|${r.model}`}>
                    <td className="font-medium">
                      <Link className="hover:underline" to={`/traces?route=${encodeURIComponent(r.route)}`}>
                        {r.route}
                      </Link>
                    </td>
                    <td>
                      <Badge tone="amber">{r.ab_variant}</Badge>
                    </td>
                    <td className="font-mono text-xs">{r.model}</td>
                    <td className="text-right tabular-nums">{num(r.requests)}</td>
                    <td className={`text-right tabular-nums ${r.error_rate > 0.05 ? 'text-red-600' : ''}`}>{pct(r.error_rate, 2)}</td>
                    <td className="text-right tabular-nums">{ms(r.p50_ms)}</td>
                    <td className="text-right tabular-nums">{ms(r.p95_ms)}</td>
                    <td className="text-right font-mono text-xs tabular-nums">{inr6(r.avg_cost_inr)}</td>
                    <td className="text-right tabular-nums">
                      {r.feedback_avg != null ? r.feedback_avg.toFixed(2) : '—'}{' '}
                      <span className="text-xs text-slate-400">(n={num(r.feedback_n)})</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </Card>

      {abChart.length > 0 && (
        <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-2">
          <Card title="Requests by variant">
            <ChartBox>
              <BarChart data={abChart} margin={{ top: 5, right: 5, left: -10, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#eef2f7" vertical={false} />
                <XAxis dataKey="name" tick={axisTick} />
                <YAxis tick={axisTick} allowDecimals={false} />
                <Tooltip contentStyle={tooltipStyle} />
                <Bar dataKey="requests" name="Requests" fill={COLORS.blue} radius={[3, 3, 0, 0]} />
              </BarChart>
            </ChartBox>
          </Card>
          <Card title="Latency by variant" subtitle="p50 / p95">
            <ChartBox>
              <BarChart data={abChart} margin={{ top: 5, right: 5, left: -10, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#eef2f7" vertical={false} />
                <XAxis dataKey="name" tick={axisTick} />
                <YAxis tick={axisTick} />
                <Tooltip contentStyle={tooltipStyle} formatter={(v) => ms(Number(v))} />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Bar dataKey="p50" name="p50" fill={COLORS.green} radius={[3, 3, 0, 0]} />
                <Bar dataKey="p95" name="p95" fill={COLORS.tomato} radius={[3, 3, 0, 0]} />
              </BarChart>
            </ChartBox>
          </Card>
        </div>
      )}
    </div>
  )
}
