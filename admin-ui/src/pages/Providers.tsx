import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Activity, CircleCheck, CircleDot, Power, RefreshCw } from 'lucide-react'
import { api } from '../api'
import type { Breaker, BreakerBody, ModelInfo, ProvidersStatus } from '../api'
import { useModels } from '../lib/queries'
import { inr, ms, num } from '../lib/format'
import { confirmDialog, toast } from '../lib/stores'
import { BreakerBadge } from '../components/badges'
import {
  Badge,
  BoolIcon,
  Card,
  CardsSkeleton,
  EmptyState,
  ErrorAlert,
  Field,
  Modal,
  PageHeader,
  ProgressBar,
  RelTime,
  Spinner,
  TableSkeleton,
  TableWrap,
  useNow,
} from '../components/ui'

type LatencyByModel = Record<string, { total?: number; ttft?: number }>

function parseLatency(map: Record<string, number> | undefined): LatencyByModel {
  const out: LatencyByModel = {}
  for (const [key, value] of Object.entries(map ?? {})) {
    let model = key
    let kind: 'total' | 'ttft' = 'total'
    const idx = key.lastIndexOf('|')
    if (idx > 0) {
      const suffix = key.slice(idx + 1)
      if (suffix === 'total' || suffix === 'ttft' || suffix === 'stream') {
        model = key.slice(0, idx)
        kind = suffix === 'total' ? 'total' : 'ttft'
      }
    }
    out[model] = { ...(out[model] ?? {}), [kind]: value }
  }
  return out
}

const DEFAULT_BREAKER: Breaker = {
  state: 'closed',
  reason: null,
  opens: 0,
  cooldown_s: null,
  half_open_in_s: null,
  opened_at: null,
  changed_at: null,
}

export default function Providers() {
  const qc = useQueryClient()
  const providers = useQuery({ queryKey: ['providers'], queryFn: api.providers, refetchInterval: 5000 })
  const models = useModels()
  const now = useNow()
  const [forceOpen, setForceOpen] = useState<string | null>(null)
  const [cooldown, setCooldown] = useState('60')

  const setBreaker = useMutation({
    mutationFn: ({ provider, body }: { provider: string; body: BreakerBody }) => api.setBreaker(provider, body),
    onSuccess: (data: ProvidersStatus, vars) => {
      if (data && typeof data === 'object' && 'breakers' in data) qc.setQueryData(['providers'], data)
      qc.invalidateQueries({ queryKey: ['providers'] })
      toast.success(`Breaker for ${vars.provider} set to ${vars.body.state.replace('_', '-')}`)
      setForceOpen(null)
    },
  })

  const breakers = providers.data?.breakers ?? {}
  const latency = useMemo(() => parseLatency(providers.data?.latency_ms), [providers.data])

  const providerNames = useMemo(() => {
    const set = new Set<string>(Object.keys(breakers))
    for (const m of models.data ?? []) set.add(m.provider)
    return [...set].sort()
  }, [breakers, models.data])

  const modelRows = useMemo(
    () =>
      [...(models.data ?? [])].sort((a, b) => a.provider.localeCompare(b.provider) || a.id.localeCompare(b.id)),
    [models.data],
  )

  const fetchedAt = providers.dataUpdatedAt

  return (
    <div>
      <PageHeader
        icon={<Activity className="h-5 w-5 text-tomato-500" />}
        title="Providers & models"
        subtitle="Circuit breakers, live latency (EWMA) and the model catalogue · auto-refresh 5s"
        actions={
          <button className="btn btn-secondary" onClick={() => providers.refetch()} disabled={providers.isFetching}>
            {providers.isFetching ? <Spinner /> : <RefreshCw className="h-4 w-4" />} Refresh
          </button>
        }
      />
      {providers.isError && <ErrorAlert error={providers.error} onRetry={() => providers.refetch()} className="mb-4" />}

      <h2 className="mb-3 text-sm font-semibold text-slate-700">Circuit breakers</h2>
      {providers.isLoading ? (
        <CardsSkeleton count={4} />
      ) : providerNames.length === 0 ? (
        <Card>
          <EmptyState title="No providers reported" />
        </Card>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {providerNames.map((name) => {
            const b = breakers[name] ?? DEFAULT_BREAKER
            const known = !!breakers[name]
            const remaining =
              b.half_open_in_s != null && fetchedAt
                ? Math.max(0, Math.ceil(b.half_open_in_s - (now - fetchedAt) / 1000))
                : null
            const busy = setBreaker.isPending && setBreaker.variables?.provider === name
            const border = b.state === 'open' ? 'border-red-300' : b.state === 'half_open' ? 'border-amber-300' : 'border-slate-200'
            return (
              <div key={name} className={`card border ${border} p-4`}>
                <div className="flex items-center justify-between gap-2">
                  <div className="truncate font-semibold text-slate-800">{name}</div>
                  <BreakerBadge state={b.state} />
                </div>
                <div className="mt-3 space-y-1.5 text-xs text-slate-600">
                  {b.reason && (
                    <div className="break-words rounded bg-slate-50 px-2 py-1 text-slate-700" title="Reason">
                      {b.reason}
                    </div>
                  )}
                  <div className="flex justify-between">
                    <span className="text-slate-500">Times opened</span>
                    <span className="font-medium tabular-nums">{num(b.opens)}</span>
                  </div>
                  {b.cooldown_s != null && (
                    <div className="flex justify-between">
                      <span className="text-slate-500">Cooldown</span>
                      <span className="tabular-nums">{b.cooldown_s}s</span>
                    </div>
                  )}
                  {b.state === 'open' && remaining != null && (
                    <div>
                      <div className="flex justify-between">
                        <span className="text-slate-500">Half-open in</span>
                        <span className="font-medium tabular-nums text-red-600">{remaining}s</span>
                      </div>
                      {b.cooldown_s ? (
                        <ProgressBar value={b.cooldown_s - remaining} max={b.cooldown_s} tone="blue" className="mt-1 h-1.5" />
                      ) : null}
                    </div>
                  )}
                  {b.opened_at && (
                    <div className="flex justify-between">
                      <span className="text-slate-500">Opened</span>
                      <RelTime ts={b.opened_at} />
                    </div>
                  )}
                  {b.changed_at && (
                    <div className="flex justify-between">
                      <span className="text-slate-500">Last change</span>
                      <RelTime ts={b.changed_at} />
                    </div>
                  )}
                  {!known && <div className="text-slate-400">No breaker activity recorded</div>}
                </div>
                <div className="mt-4 flex flex-wrap gap-1.5">
                  <button
                    className="btn btn-secondary btn-sm text-red-600"
                    disabled={busy || b.state === 'open'}
                    onClick={() => {
                      setCooldown(String(b.cooldown_s ?? 60))
                      setForceOpen(name)
                    }}
                  >
                    <Power className="h-3.5 w-3.5" /> Force open
                  </button>
                  <button
                    className="btn btn-secondary btn-sm"
                    disabled={busy || b.state === 'half_open'}
                    onClick={() => setBreaker.mutate({ provider: name, body: { state: 'half_open' } })}
                  >
                    <CircleDot className="h-3.5 w-3.5" /> Half-open
                  </button>
                  <button
                    className="btn btn-secondary btn-sm text-emerald-700"
                    disabled={busy || b.state === 'closed'}
                    onClick={async () => {
                      if (
                        await confirmDialog({
                          title: `Close breaker for ${name}?`,
                          message: 'Traffic will be routed to this provider again immediately.',
                          confirmLabel: 'Close breaker',
                        })
                      )
                        setBreaker.mutate({ provider: name, body: { state: 'closed' } })
                    }}
                  >
                    {busy ? <Spinner className="h-3.5 w-3.5" /> : <CircleCheck className="h-3.5 w-3.5" />} Close
                  </button>
                </div>
              </div>
            )
          })}
        </div>
      )}

      <Card className="mt-6" title="Models" subtitle="Prices in ₹ per 1M tokens · EWMA latency is live from the gateway" bodyClassName="p-0">
        {models.isError ? (
          <ErrorAlert error={models.error} className="m-4" />
        ) : models.isLoading ? (
          <TableSkeleton cols={10} />
        ) : modelRows.length === 0 ? (
          <EmptyState title="No models configured" />
        ) : (
          <TableWrap>
            <table className="tbl">
              <thead>
                <tr>
                  <th>Model</th>
                  <th>Provider</th>
                  <th>Status</th>
                  <th className="text-right">₹/1M in</th>
                  <th className="text-right">₹/1M out</th>
                  <th className="text-right">Quality</th>
                  <th className="text-right">Context</th>
                  <th className="text-center">Tools</th>
                  <th className="text-center">JSON schema</th>
                  <th className="text-center">Last resort</th>
                  <th className="text-right">EWMA total</th>
                  <th className="text-right">EWMA TTFT</th>
                </tr>
              </thead>
              <tbody>
                {modelRows.map((m) => (
                  <ModelRow key={m.id} m={m} lat={latency[m.id]} breaker={breakers[m.provider]} />
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </Card>

      <Modal
        open={!!forceOpen}
        onClose={() => setForceOpen(null)}
        size="sm"
        title={`Force open breaker: ${forceOpen ?? ''}`}
        footer={
          <>
            <button className="btn btn-secondary" onClick={() => setForceOpen(null)}>
              Cancel
            </button>
            <button
              className="btn btn-danger"
              disabled={setBreaker.isPending}
              onClick={() =>
                forceOpen &&
                setBreaker.mutate({
                  provider: forceOpen,
                  body: { state: 'open', cooldown_s: Math.max(1, Number(cooldown) || 60) },
                })
              }
            >
              {setBreaker.isPending && <Spinner />} Force open
            </button>
          </>
        }
      >
        <p className="mb-4 text-sm text-slate-600">
          All requests will skip this provider and fall back to other candidates until the cooldown expires and the breaker
          goes half-open.
        </p>
        <Field label="Cooldown (seconds)">
          <input className="input" type="number" min={1} value={cooldown} onChange={(e) => setCooldown(e.target.value)} />
        </Field>
      </Modal>
    </div>
  )
}

function ModelRow({
  m,
  lat,
  breaker,
}: {
  m: ModelInfo
  lat: { total?: number; ttft?: number } | undefined
  breaker: Breaker | undefined
}) {
  const dot =
    breaker?.state === 'open' ? 'bg-red-500' : breaker?.state === 'half_open' ? 'bg-amber-500' : 'bg-emerald-500'
  return (
    <tr className={m.enabled ? '' : 'opacity-60'}>
      <td className="font-mono text-xs">{m.id}</td>
      <td>
        <span className="inline-flex items-center gap-1.5">
          <span className={`h-1.5 w-1.5 rounded-full ${dot}`} title={`breaker ${breaker?.state ?? 'closed'}`} />
          {m.provider}
        </span>
        {m.upstream && <div className="font-mono text-[10px] text-slate-400">{m.upstream}</div>}
      </td>
      <td>{m.enabled ? <Badge tone="green">enabled</Badge> : <Badge>disabled</Badge>}</td>
      <td className="text-right tabular-nums">{inr(m.price_in_inr_per_m)}</td>
      <td className="text-right tabular-nums">{inr(m.price_out_inr_per_m)}</td>
      <td className="text-right tabular-nums">{m.quality ?? '—'}</td>
      <td className="text-right tabular-nums">{m.context ? `${Math.round(m.context / 1000)}k` : '—'}</td>
      <td>
        <div className="flex justify-center">
          <BoolIcon value={m.tools} />
        </div>
      </td>
      <td>
        <div className="flex justify-center">
          <BoolIcon value={m.json_schema} />
        </div>
      </td>
      <td>
        <div className="flex justify-center">{m.last_resort ? <Badge tone="amber">last resort</Badge> : <span className="text-slate-300">—</span>}</div>
      </td>
      <td className="text-right tabular-nums">{lat?.total != null ? ms(lat.total) : <span className="text-slate-300">—</span>}</td>
      <td className="text-right tabular-nums">{lat?.ttft != null ? ms(lat.ttft) : <span className="text-slate-300">—</span>}</td>
    </tr>
  )
}
