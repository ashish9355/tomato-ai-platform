import { useMemo } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Bar, BarChart, CartesianGrid, Legend, Tooltip, XAxis, YAxis } from 'recharts'
import { Database, Layers, Zap } from 'lucide-react'
import { api } from '../api'
import { WINDOW_OPTIONS, num, pct } from '../lib/format'
import { COLORS, ChartBox, axisTick, tooltipStyle } from '../components/charts'
import { Card, CardsSkeleton, EmptyState, ErrorAlert, PageHeader, ProgressBar, Segmented, StatCard, TableSkeleton, TableWrap } from '../components/ui'

export default function CachePage() {
  const [params, setParams] = useSearchParams()
  const hours = Number(params.get('hours') ?? 24) || 24
  const q = useQuery({ queryKey: ['cache', hours], queryFn: () => api.cache(hours), refetchInterval: 15_000 })

  const rows = useMemo(() => [...(q.data?.by_team ?? [])].sort((a, b) => b.lookups - a.lookups), [q.data])
  const totals = useMemo(() => {
    const t = { lookups: 0, exact: 0, semantic: 0 }
    for (const r of rows) {
      t.lookups += r.lookups
      t.exact += r.hits_exact
      t.semantic += r.hits_semantic
    }
    return t
  }, [rows])
  const chart = rows.map((r) => ({
    name: r.team_name,
    exact: r.hits_exact,
    semantic: r.hits_semantic,
    miss: Math.max(0, r.lookups - r.hits_exact - r.hits_semantic),
  }))

  return (
    <div>
      <PageHeader
        icon={<Database className="h-5 w-5 text-tomato-500" />}
        title="Semantic cache"
        subtitle="Exact and embedding-similarity hits per team · auto-refresh 15s"
        actions={<Segmented options={WINDOW_OPTIONS} value={hours} onChange={(v) => setParams({ hours: String(v) }, { replace: true })} />}
      />
      {q.isError && <ErrorAlert error={q.error} onRetry={() => q.refetch()} className="mb-4" />}
      {q.isLoading ? (
        <CardsSkeleton count={4} />
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <StatCard label="Cache entries" value={num(q.data?.entries)} sub="currently stored" icon={<Layers className="h-4 w-4" />} accent="violet" />
          <StatCard label="Lookups" value={num(totals.lookups)} icon={<Database className="h-4 w-4" />} accent="blue" />
          <StatCard
            label="Hit rate"
            value={pct(totals.lookups ? (totals.exact + totals.semantic) / totals.lookups : null)}
            sub={`${num(totals.exact + totals.semantic)} hits`}
            icon={<Zap className="h-4 w-4" />}
            accent="green"
          />
          <StatCard
            label="Exact / semantic"
            value={`${num(totals.exact)} / ${num(totals.semantic)}`}
            sub="hit breakdown"
            icon={<Zap className="h-4 w-4" />}
            accent="tomato"
          />
        </div>
      )}

      <div className="mt-6 grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Card title="By team" bodyClassName="p-0">
          {q.isLoading ? (
            <TableSkeleton cols={5} rows={4} />
          ) : rows.length === 0 ? (
            <EmptyState title="No cache lookups in this window" />
          ) : (
            <TableWrap>
              <table className="tbl">
                <thead>
                  <tr>
                    <th>Team</th>
                    <th className="text-right">Lookups</th>
                    <th className="text-right">Exact hits</th>
                    <th className="text-right">Semantic hits</th>
                    <th>Hit rate</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.team_name}>
                      <td className="font-medium">{r.team_name}</td>
                      <td className="text-right tabular-nums">{num(r.lookups)}</td>
                      <td className="text-right tabular-nums">{num(r.hits_exact)}</td>
                      <td className="text-right tabular-nums">{num(r.hits_semantic)}</td>
                      <td className="min-w-[160px]">
                        <div className="flex items-center gap-2">
                          <span className="w-12 tabular-nums">{pct(r.hit_rate)}</span>
                          <ProgressBar value={r.hit_rate} max={1} tone="green" className="w-20" />
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableWrap>
          )}
        </Card>
        <Card title="Hits vs misses">
          {chart.length === 0 ? (
            <EmptyState title="No data" />
          ) : (
            <ChartBox>
              <BarChart data={chart} margin={{ top: 5, right: 5, left: -10, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#eef2f7" vertical={false} />
                <XAxis dataKey="name" tick={axisTick} />
                <YAxis tick={axisTick} allowDecimals={false} />
                <Tooltip contentStyle={tooltipStyle} />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Bar dataKey="exact" name="Exact hits" stackId="a" fill={COLORS.green} />
                <Bar dataKey="semantic" name="Semantic hits" stackId="a" fill={COLORS.sky} />
                <Bar dataKey="miss" name="Misses" stackId="a" fill={COLORS.slate} radius={[3, 3, 0, 0]} />
              </BarChart>
            </ChartBox>
          )}
        </Card>
      </div>
    </div>
  )
}
