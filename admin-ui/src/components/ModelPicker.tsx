import { useMemo, useState } from 'react'
import { ArrowDown, ArrowUp, Plus, X } from 'lucide-react'
import type { ModelInfo } from '../api'
import { cx } from './ui'

/** Checkbox list of models, grouped by provider, with a search filter. */
export function ModelCheckboxList({
  models,
  value,
  onChange,
  maxHeight = 'max-h-56',
  showPrices = false,
}: {
  models: ModelInfo[]
  value: string[]
  onChange: (v: string[]) => void
  maxHeight?: string
  showPrices?: boolean
}) {
  const [q, setQ] = useState('')
  const groups = useMemo(() => {
    const filtered = models.filter((m) => !q || m.id.toLowerCase().includes(q.toLowerCase()))
    const map = new Map<string, ModelInfo[]>()
    for (const m of filtered) {
      const arr = map.get(m.provider) ?? []
      arr.push(m)
      map.set(m.provider, arr)
    }
    return [...map.entries()].sort((a, b) => a[0].localeCompare(b[0]))
  }, [models, q])

  const toggle = (id: string) => onChange(value.includes(id) ? value.filter((v) => v !== id) : [...value, id])

  return (
    <div className="rounded-md border border-slate-300 bg-white">
      <div className="flex items-center gap-2 border-b border-slate-200 p-2">
        <input className="input py-1" placeholder="Filter models…" value={q} onChange={(e) => setQ(e.target.value)} />
        <span className="whitespace-nowrap text-xs text-slate-500">{value.length} selected</span>
        {value.length > 0 && (
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => onChange([])}>
            Clear
          </button>
        )}
      </div>
      <div className={cx('overflow-y-auto p-2', maxHeight)}>
        {groups.length === 0 && <div className="p-2 text-xs text-slate-500">No models</div>}
        {groups.map(([provider, ms]) => (
          <div key={provider} className="mb-2 last:mb-0">
            <div className="px-1 pb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">{provider}</div>
            {ms.map((m) => (
              <label
                key={m.id}
                className={cx(
                  'flex cursor-pointer items-center gap-2 rounded px-1.5 py-1 text-sm hover:bg-slate-50',
                  !m.enabled && 'opacity-60',
                )}
              >
                <input
                  type="checkbox"
                  className="h-3.5 w-3.5 rounded border-slate-300 text-tomato-500 focus:ring-tomato-500"
                  checked={value.includes(m.id)}
                  onChange={() => toggle(m.id)}
                />
                <span className="min-w-0 flex-1 truncate font-mono text-xs">{m.id}</span>
                {!m.enabled && <span className="text-[10px] text-slate-400">disabled</span>}
                {showPrices && (
                  <span className="whitespace-nowrap text-[10px] text-slate-400">
                    ₹{m.price_in_inr_per_m}/₹{m.price_out_inr_per_m} per 1M
                  </span>
                )}
              </label>
            ))}
          </div>
        ))}
      </div>
    </div>
  )
}

/** Ordered model list (priority / fallback order). */
export function OrderedModelPicker({
  models,
  value,
  onChange,
}: {
  models: ModelInfo[]
  value: string[]
  onChange: (v: string[]) => void
}) {
  const [pick, setPick] = useState('')
  const available = models.filter((m) => !value.includes(m.id))
  const move = (idx: number, dir: -1 | 1) => {
    const next = [...value]
    const j = idx + dir
    if (j < 0 || j >= next.length) return
    ;[next[idx], next[j]] = [next[j], next[idx]]
    onChange(next)
  }
  return (
    <div className="space-y-2">
      {value.length === 0 ? (
        <div className="rounded-md border border-dashed border-slate-300 p-3 text-center text-xs text-slate-500">
          No candidates yet — add models in priority order.
        </div>
      ) : (
        <ol className="divide-y divide-slate-100 rounded-md border border-slate-200">
          {value.map((id, idx) => (
            <li key={id} className="flex items-center gap-2 px-2 py-1.5">
              <span className="w-5 text-right text-xs tabular-nums text-slate-400">{idx + 1}.</span>
              <span className="min-w-0 flex-1 truncate font-mono text-xs">{id}</span>
              {!models.some((m) => m.id === id) && <span className="text-[10px] text-amber-600">unknown</span>}
              <button type="button" className="btn btn-ghost btn-sm" disabled={idx === 0} onClick={() => move(idx, -1)}>
                <ArrowUp className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                disabled={idx === value.length - 1}
                onClick={() => move(idx, 1)}
              >
                <ArrowDown className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-sm text-red-600"
                onClick={() => onChange(value.filter((v) => v !== id))}
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </li>
          ))}
        </ol>
      )}
      <div className="flex gap-2">
        <select className="input" value={pick} onChange={(e) => setPick(e.target.value)}>
          <option value="">Add a model…</option>
          {available.map((m) => (
            <option key={m.id} value={m.id}>
              {m.id} {m.enabled ? '' : '(disabled)'}
            </option>
          ))}
        </select>
        <button
          type="button"
          className="btn btn-secondary"
          disabled={!pick}
          onClick={() => {
            if (pick) onChange([...value, pick])
            setPick('')
          }}
        >
          <Plus className="h-4 w-4" /> Add
        </button>
      </div>
    </div>
  )
}
