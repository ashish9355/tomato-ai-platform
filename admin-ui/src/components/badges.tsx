import type { ReactNode } from 'react'
import { Badge } from './ui'
import type { Tone } from './ui'
import type { BreakerState, EvalStatus, Strategy } from '../api'

export function StatusBadge({ status, httpStatus }: { status: string | null | undefined; httpStatus?: number | null }) {
  const s = (status ?? '').toLowerCase()
  let tone: Tone = 'gray'
  if (['ok', 'success', 'succeeded', 'completed'].includes(s)) tone = 'green'
  else if (s.includes('block') || s.includes('budget') || s.includes('rate') || s.includes('limit')) tone = 'amber'
  else if (s.includes('err') || s.includes('fail') || s.includes('timeout')) tone = 'red'
  else if (httpStatus && httpStatus >= 500) tone = 'red'
  else if (httpStatus && httpStatus >= 400) tone = 'amber'
  return (
    <Badge tone={tone} title={httpStatus ? `HTTP ${httpStatus}` : undefined}>
      {status || '—'}
      {httpStatus && httpStatus !== 200 ? <span className="opacity-70">· {httpStatus}</span> : null}
    </Badge>
  )
}

export function CacheBadge({ cache, similarity }: { cache: string | null | undefined; similarity?: number | null }) {
  if (!cache) return <span className="text-slate-300">—</span>
  // The trace store uses hit_exact / hit_semantic; display the canonical hyphenated form.
  const c = cache.toLowerCase().replace(/_/g, '-')
  let tone: Tone = 'gray'
  if (c === 'hit-exact') tone = 'green'
  else if (c.startsWith('hit')) tone = 'sky'
  else if (c === 'bypass') tone = 'violet'
  const title = similarity != null ? `similarity ${similarity.toFixed(3)}` : undefined
  return (
    <Badge tone={tone} title={title}>
      {c}
      {c === 'hit-semantic' && similarity != null && similarity > 0 && <span className="opacity-70">{similarity.toFixed(2)}</span>}
    </Badge>
  )
}

const breakerTone: Record<BreakerState, Tone> = { closed: 'green', half_open: 'amber', open: 'red' }

export function BreakerBadge({ state }: { state: BreakerState | string }) {
  const tone = breakerTone[state as BreakerState] ?? 'gray'
  const dot = tone === 'green' ? 'bg-emerald-500' : tone === 'amber' ? 'bg-amber-500' : tone === 'red' ? 'bg-red-500' : 'bg-slate-400'
  return (
    <Badge tone={tone}>
      <span className={`h-1.5 w-1.5 rounded-full ${dot}`} />
      {state.replace('_', '-')}
    </Badge>
  )
}

const evalTone: Record<EvalStatus, Tone> = { queued: 'gray', running: 'blue', done: 'green', failed: 'red' }

export function EvalStatusBadge({ status }: { status: EvalStatus | string }) {
  return <Badge tone={evalTone[status as EvalStatus] ?? 'gray'}>{status}</Badge>
}

const strategyTone: Record<Strategy, Tone> = { cheapest: 'green', fastest: 'sky', best_quality: 'violet', ab: 'amber' }

export function StrategyBadge({ strategy }: { strategy: Strategy | string | null | undefined }) {
  if (!strategy) return <span className="text-slate-300">—</span>
  return <Badge tone={strategyTone[strategy as Strategy] ?? 'gray'}>{strategy.replace('_', ' ')}</Badge>
}

export function LabelBadges({ labels }: { labels: Record<string, number> | null | undefined }) {
  const entries = Object.entries(labels ?? {})
  if (!entries.length) return <span className="text-slate-300">—</span>
  const order = (l: string) => (l === 'production' ? 0 : l === 'staging' ? 1 : 2)
  entries.sort((a, b) => order(a[0]) - order(b[0]) || a[0].localeCompare(b[0]))
  return (
    <span className="inline-flex flex-wrap gap-1">
      {entries.map(([label, v]) => (
        <Badge key={label} tone={label === 'production' ? 'green' : label === 'staging' ? 'amber' : 'gray'}>
          {label} · v{v}
        </Badge>
      ))}
    </span>
  )
}

export function ModelChip({ model, children }: { model: string; children?: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1 rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] text-slate-700">
      {model}
      {children}
    </span>
  )
}
