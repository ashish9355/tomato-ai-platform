import { Fragment, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Bar, BarChart, CartesianGrid, Cell, Tooltip, XAxis, YAxis } from 'recharts'
import { ArrowLeft, ChevronDown, ChevronRight, ExternalLink, Trophy } from 'lucide-react'
import { api } from '../api'
import type { EvalCell, EvalResult } from '../api'
import { absTime, duration, inr, inr6, ms, oneLine, pct, pretty, shortId } from '../lib/format'
import { EvalStatusBadge } from '../components/badges'
import { COLORS, ChartBox, axisTick, tooltipStyle } from '../components/charts'
import { Badge, Card, EmptyState, ErrorAlert, PageHeader, ProgressBar, RelTime, Skeleton, Spinner, TableWrap, cx } from '../components/ui'

const accTone = (a: number) => (a >= 0.9 ? 'text-emerald-700' : a >= 0.7 ? 'text-amber-700' : 'text-red-700')

export default function EvalDetail() {
  const { id = '' } = useParams()
  const q = useQuery({
    queryKey: ['eval', id],
    queryFn: () => api.evalRun(id),
    enabled: !!id,
    refetchInterval: (query) => {
      const s = query.state.data?.status
      return s === 'queued' || s === 'running' ? 3000 : false
    },
  })
  const [fVersion, setFVersion] = useState('')
  const [fModel, setFModel] = useState('')
  const [fPassed, setFPassed] = useState<'' | 'passed' | 'failed' | 'error'>('')
  const [expanded, setExpanded] = useState<Set<number>>(new Set())

  const run = q.data
  const cells = useMemo(() => run?.summary?.cells ?? [], [run])
  const versions = useMemo(() => {
    const s = new Set<number>([...(run?.versions ?? []), ...cells.map((c) => c.prompt_version)])
    return [...s].sort((a, b) => a - b)
  }, [run, cells])
  const models = useMemo(() => {
    const s = new Set<string>([...(run?.models ?? []), ...cells.map((c) => c.model)])
    return [...s]
  }, [run, cells])
  const cellMap = useMemo(() => {
    const m = new Map<string, EvalCell>()
    for (const c of cells) m.set(`${c.prompt_version}|${c.model}`, c)
    return m
  }, [cells])

  const best = run?.summary?.best
  const isBest = (v: number, model: string) => !!best && best.prompt_version === v && best.model === model

  const chartData = useMemo(
    () =>
      cells.map((c) => ({
        name: `v${c.prompt_version} · ${c.model.split('/').pop()}`,
        accuracy: Math.round(c.accuracy * 1000) / 10,
        total_cost: c.total_cost_inr,
        avg_cost: c.avg_cost_inr,
        best: !!best && best.prompt_version === c.prompt_version && best.model === c.model,
      })),
    [cells, best],
  )

  const results = useMemo(() => {
    let list: EvalResult[] = run?.results ?? []
    if (fVersion) list = list.filter((r) => String(r.prompt_version) === fVersion)
    if (fModel) list = list.filter((r) => r.model === fModel)
    if (fPassed === 'passed') list = list.filter((r) => r.passed)
    else if (fPassed === 'failed') list = list.filter((r) => !r.passed && !r.error)
    else if (fPassed === 'error') list = list.filter((r) => !!r.error)
    return list
  }, [run, fVersion, fModel, fPassed])

  if (q.isLoading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-8 w-72" />
        <Skeleton className="h-64" />
      </div>
    )
  }
  if (q.isError || !run) {
    return (
      <div>
        <BackLink />
        <ErrorAlert error={q.error ?? 'Eval run not found'} onRetry={() => q.refetch()} />
      </div>
    )
  }

  const active = run.status === 'queued' || run.status === 'running'
  const toggle = (i: number) =>
    setExpanded((s) => {
      const n = new Set(s)
      if (n.has(i)) n.delete(i)
      else n.add(i)
      return n
    })

  return (
    <div>
      <BackLink />
      <PageHeader
        title={
          <span className="flex items-center gap-2">
            Eval: {run.dataset_name ?? 'dataset'} × {run.prompt_name ?? 'prompt'}
            <EvalStatusBadge status={run.status} />
            {active && <Spinner className="text-blue-500" />}
          </span>
        }
        subtitle={
          <span className="flex flex-wrap gap-x-3">
            <span className="font-mono text-xs">{run.id}</span>
            <span>
              created <RelTime ts={run.created_at} />
            </span>
            {run.started_at && <span>duration {duration(run.started_at, run.finished_at)}</span>}
            <Link className="link" to={`/prompts/${run.prompt_id}`}>
              open prompt
            </Link>
          </span>
        }
      />

      <Card className="mb-4">
        <div className="flex flex-wrap items-center gap-4">
          <div className="min-w-[240px] flex-1">
            <div className="mb-1 flex justify-between text-xs text-slate-500">
              <span>Progress</span>
              <span className="tabular-nums">
                {run.progress} / {run.total} ({run.total ? Math.round((run.progress / run.total) * 100) : 0}%)
              </span>
            </div>
            <ProgressBar value={run.progress} max={run.total || 1} tone={run.status === 'done' ? 'green' : 'blue'} />
          </div>
          <div className="text-xs text-slate-500">
            {versions.length} version(s) × {models.length} model(s)
            {run.finished_at && <> · finished <span title={absTime(run.finished_at)}>{absTime(run.finished_at)}</span></>}
          </div>
        </div>
        {run.error && <ErrorAlert className="mt-3" title="Run failed" error={run.error} />}
      </Card>

      <Card title="Comparison matrix" subtitle="Rows: prompt version · Columns: model · best cell highlighted" bodyClassName="p-0">
        {cells.length === 0 ? (
          <EmptyState title={active ? 'Waiting for results…' : 'No summary available'} />
        ) : (
          <TableWrap>
            <table className="tbl">
              <thead>
                <tr>
                  <th>Prompt version</th>
                  {models.map((m) => (
                    <th key={m} className="normal-case">
                      <span className="font-mono text-[11px]">{m}</span>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {versions.map((v) => (
                  <tr key={v}>
                    <td className="font-semibold">v{v}</td>
                    {models.map((m) => {
                      const c = cellMap.get(`${v}|${m}`)
                      const b = isBest(v, m)
                      return (
                        <td key={m} className="p-2 align-top">
                          {c ? (
                            <div
                              className={cx(
                                'min-w-[190px] rounded-md border p-3',
                                b ? 'border-emerald-300 bg-emerald-50 ring-2 ring-emerald-400' : 'border-slate-200 bg-white',
                              )}
                            >
                              <div className="flex items-start justify-between">
                                <div className={cx('text-2xl font-semibold tabular-nums', accTone(c.accuracy))}>{pct(c.accuracy)}</div>
                                {b && (
                                  <Badge tone="green">
                                    <Trophy className="h-3 w-3" /> best
                                  </Badge>
                                )}
                              </div>
                              <div className="text-xs text-slate-500">
                                {c.passed}/{c.n} passed{c.errors ? ` · ${c.errors} errors` : ''}
                              </div>
                              <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-0.5 text-[11px]">
                                <dt className="text-slate-500">p50 / p95</dt>
                                <dd className="text-right tabular-nums">
                                  {ms(c.p50_ms)} / {ms(c.p95_ms)}
                                </dd>
                                <dt className="text-slate-500">avg cost</dt>
                                <dd className="text-right tabular-nums">{inr(c.avg_cost_inr)}</dd>
                                <dt className="text-slate-500">total cost</dt>
                                <dd className="text-right tabular-nums">{inr(c.total_cost_inr)}</dd>
                                <dt className="text-slate-500">tokens</dt>
                                <dd className="text-right tabular-nums">
                                  {c.tokens_in} / {c.tokens_out}
                                </dd>
                              </dl>
                            </div>
                          ) : (
                            <div className="min-w-[190px] rounded-md border border-dashed border-slate-200 p-3 text-xs text-slate-400">
                              {active ? 'pending…' : 'no data'}
                            </div>
                          )}
                        </td>
                      )
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </Card>

      {chartData.length > 0 && (
        <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-2">
          <Card title="Accuracy by cell" subtitle="%">
            <ChartBox>
              <BarChart data={chartData} margin={{ top: 5, right: 5, left: -15, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#eef2f7" vertical={false} />
                <XAxis dataKey="name" tick={axisTick} interval={0} angle={-15} textAnchor="end" height={50} />
                <YAxis tick={axisTick} domain={[0, 100]} />
                <Tooltip contentStyle={tooltipStyle} formatter={(v) => `${Number(v).toFixed(1)}%`} />
                <Bar dataKey="accuracy" name="Accuracy" radius={[3, 3, 0, 0]}>
                  {chartData.map((d, i) => (
                    <Cell key={i} fill={d.best ? COLORS.green : COLORS.blue} />
                  ))}
                </Bar>
              </BarChart>
            </ChartBox>
          </Card>
          <Card title="Cost by cell" subtitle="total ₹ for the run">
            <ChartBox>
              <BarChart data={chartData} margin={{ top: 5, right: 5, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#eef2f7" vertical={false} />
                <XAxis dataKey="name" tick={axisTick} interval={0} angle={-15} textAnchor="end" height={50} />
                <YAxis tick={axisTick} tickFormatter={(v) => `₹${Number(v)}`} />
                <Tooltip contentStyle={tooltipStyle} formatter={(v) => inr(Number(v))} />
                <Bar dataKey="total_cost" name="Total cost" radius={[3, 3, 0, 0]}>
                  {chartData.map((d, i) => (
                    <Cell key={i} fill={d.best ? COLORS.green : COLORS.tomato} />
                  ))}
                </Bar>
              </BarChart>
            </ChartBox>
          </Card>
        </div>
      )}

      <Card
        className="mt-4"
        title={`Results (${results.length}${run.results && results.length !== run.results.length ? ` of ${run.results.length}` : ''})`}
        bodyClassName="p-0"
        actions={
          <>
            <select className="input w-auto py-1" value={fVersion} onChange={(e) => setFVersion(e.target.value)}>
              <option value="">All versions</option>
              {versions.map((v) => (
                <option key={v} value={v}>
                  v{v}
                </option>
              ))}
            </select>
            <select className="input w-auto py-1" value={fModel} onChange={(e) => setFModel(e.target.value)}>
              <option value="">All models</option>
              {models.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
            <select
              className="input w-auto py-1"
              value={fPassed}
              onChange={(e) => setFPassed(e.target.value as typeof fPassed)}
            >
              <option value="">All outcomes</option>
              <option value="passed">Passed</option>
              <option value="failed">Failed</option>
              <option value="error">Errored</option>
            </select>
          </>
        }
      >
        {results.length === 0 ? (
          <EmptyState title={run.results?.length ? 'No results match the filters' : active ? 'Waiting for results…' : 'No results'} />
        ) : (
          <TableWrap>
            <table className="tbl">
              <thead>
                <tr>
                  <th />
                  <th>Item</th>
                  <th>Version</th>
                  <th>Model</th>
                  <th>Result</th>
                  <th className="text-right">Score</th>
                  <th>Output</th>
                  <th>Expected</th>
                  <th className="text-right">Latency</th>
                  <th className="text-right">Cost</th>
                  <th>Served by</th>
                  <th>Trace</th>
                </tr>
              </thead>
              <tbody>
                {results.map((r, i) => {
                  const open = expanded.has(i)
                  return (
                    <Fragment key={`${r.item_id}|${r.prompt_version}|${r.model}|${i}`}>
                      <tr className="cursor-pointer hover:bg-slate-50" onClick={() => toggle(i)}>
                        <td className="w-6 text-slate-400">{open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}</td>
                        <td className="font-mono text-xs">{shortId(r.item_id)}</td>
                        <td>v{r.prompt_version}</td>
                        <td className="font-mono text-xs">{r.model}</td>
                        <td>
                          {r.error ? <Badge tone="red">error</Badge> : r.passed ? <Badge tone="green">pass</Badge> : <Badge tone="amber">fail</Badge>}
                        </td>
                        <td className="text-right tabular-nums">{r.score != null ? r.score.toFixed(2) : '—'}</td>
                        <td className="max-w-[280px] truncate font-mono text-xs" title={oneLine(r.output, 500)}>
                          {r.error ? <span className="text-red-600">{oneLine(r.error, 80)}</span> : oneLine(r.output, 80)}
                        </td>
                        <td className="max-w-[200px] truncate font-mono text-xs text-slate-500">{oneLine(r.expected, 60)}</td>
                        <td className="text-right tabular-nums">{ms(r.latency_ms)}</td>
                        <td className="text-right tabular-nums">{inr6(r.cost_inr)}</td>
                        <td className="font-mono text-xs text-slate-500">{r.served_by ?? '—'}</td>
                        <td>
                          {r.trace_id ? (
                            <Link className="link inline-flex items-center gap-1 text-xs" to={`/traces/${r.trace_id}`} onClick={(e) => e.stopPropagation()}>
                              trace <ExternalLink className="h-3 w-3" />
                            </Link>
                          ) : (
                            <span className="text-slate-300">—</span>
                          )}
                        </td>
                      </tr>
                      {open && (
                        <tr className="bg-slate-50/60">
                          <td />
                          <td colSpan={11} className="whitespace-normal">
                            <div className="grid grid-cols-1 gap-3 py-2 lg:grid-cols-2">
                              {r.variables && Object.keys(r.variables).length > 0 && (
                                <div className="lg:col-span-2">
                                  <div className="label">Variables</div>
                                  <pre className="code max-h-40 overflow-auto">{pretty(r.variables)}</pre>
                                </div>
                              )}
                              <div>
                                <div className="label">Output</div>
                                <pre className="code max-h-72 overflow-auto">{pretty(r.output) || '(empty)'}</pre>
                              </div>
                              <div>
                                <div className="label">Expected</div>
                                <pre className="code max-h-72 overflow-auto">{pretty(r.expected)}</pre>
                              </div>
                              {r.error && (
                                <div className="lg:col-span-2">
                                  <ErrorAlert title="Error" error={r.error} />
                                </div>
                              )}
                              <div className="text-xs text-slate-500 lg:col-span-2">
                                tokens {r.tokens_in ?? '—'} in / {r.tokens_out ?? '—'} out · item <span className="font-mono">{r.item_id}</span>
                              </div>
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          </TableWrap>
        )}
      </Card>
    </div>
  )
}

function BackLink() {
  return (
    <Link to="/evals" className="mb-3 inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-800">
      <ArrowLeft className="h-4 w-4" /> Evals
    </Link>
  )
}
