import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ArrowRight, Pencil, Plus, Route as RouteIcon, Trash, X } from 'lucide-react'
import { STRATEGIES, api } from '../api'
import type { AbVariant, RouteBody, RouteConfig, RoutePolicy, Strategy } from '../api'
import { useModels, useRoutePolicies, useTeams } from '../lib/queries'
import { confirmDialog, toast } from '../lib/stores'
import { Badge, Card, EmptyState, ErrorAlert, Field, InfoAlert, Modal, PageHeader, Spinner, TableSkeleton, TableWrap, Toggle } from '../components/ui'
import { ModelChip, StrategyBadge } from '../components/badges'
import { OrderedModelPicker } from '../components/ModelPicker'

const STRATEGY_HELP: Record<Strategy, string> = {
  cheapest: 'Pick the lowest-cost healthy candidate; fall back down the list on failure.',
  fastest: 'Pick the candidate with the lowest live EWMA latency.',
  best_quality: 'Pick the highest-quality candidate; cheaper ones are fallbacks.',
  ab: 'Split traffic between weighted variants; candidates act as fallbacks.',
}

export default function RoutingPolicies() {
  const routes = useRoutePolicies()
  const teams = useTeams(true)
  const qc = useQueryClient()
  const [scope, setScope] = useState('')
  const [editing, setEditing] = useState<RoutePolicy | null>(null)
  const [creating, setCreating] = useState(false)

  const del = useMutation({
    mutationFn: (id: string) => api.deleteRoute(id),
    onSuccess: () => {
      toast.success('Routing policy deleted')
      qc.invalidateQueries({ queryKey: ['routes'] })
    },
  })

  const rows = useMemo(() => {
    const list = [...(routes.data ?? [])]
    list.sort((a, b) => {
      if (!a.team_id !== !b.team_id) return a.team_id ? 1 : -1
      return (a.team_name ?? '').localeCompare(b.team_name ?? '') || a.name.localeCompare(b.name)
    })
    if (scope === 'global') return list.filter((r) => !r.team_id)
    if (scope) return list.filter((r) => r.team_id === scope)
    return list
  }, [routes.data, scope])

  const teamName = (id: string | null, fallback: string | null) =>
    fallback ?? teams.data?.find((t) => t.id === id)?.name ?? id ?? '—'

  return (
    <div>
      <PageHeader
        icon={<RouteIcon className="h-5 w-5 text-tomato-500" />}
        title="Routing policies"
        subtitle="Route aliases resolve to a model via strategy, fallbacks, A/B variants and shadow traffic"
        actions={
          <>
            <select className="input w-auto" value={scope} onChange={(e) => setScope(e.target.value)} aria-label="Scope filter">
              <option value="">All scopes</option>
              <option value="global">Global only</option>
              {(teams.data ?? []).map((t) => (
                <option key={t.id} value={t.id}>
                  Team: {t.name}
                </option>
              ))}
            </select>
            <button className="btn btn-primary" onClick={() => setCreating(true)}>
              <Plus className="h-4 w-4" /> New policy
            </button>
          </>
        }
      />
      {routes.isError && <ErrorAlert error={routes.error} onRetry={() => routes.refetch()} className="mb-4" />}
      <Card bodyClassName="p-0">
        {routes.isLoading ? (
          <TableSkeleton cols={6} />
        ) : rows.length === 0 ? (
          <EmptyState
            title="No routing policies"
            description="Create a policy so teams can call a route alias (e.g. model: &quot;default&quot;)."
            action={
              <button className="btn btn-primary" onClick={() => setCreating(true)}>
                <Plus className="h-4 w-4" /> New policy
              </button>
            }
          />
        ) : (
          <TableWrap>
            <table className="tbl">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Scope</th>
                  <th>Strategy</th>
                  <th>Candidates (fallback order)</th>
                  <th>A/B variants</th>
                  <th>Shadow</th>
                  <th>Strict</th>
                  <th className="text-right">Actions</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => {
                  const cfg = r.config ?? {}
                  return (
                    <tr key={r.id}>
                      <td className="font-medium">
                        <Link className="hover:underline" to={`/traces?route=${encodeURIComponent(r.name)}`} title="View traces for this route">
                          {r.name}
                        </Link>
                      </td>
                      <td>
                        {r.team_id ? (
                          <Link to={`/teams/${r.team_id}`}>
                            <Badge tone="blue">{teamName(r.team_id, r.team_name)}</Badge>
                          </Link>
                        ) : (
                          <Badge>global</Badge>
                        )}
                      </td>
                      <td>
                        <StrategyBadge strategy={r.strategy} />
                      </td>
                      <td className="whitespace-normal">
                        <div className="flex max-w-md flex-wrap items-center gap-1">
                          {r.candidates.map((c, i) => (
                            <span key={c} className="inline-flex items-center gap-1">
                              {i > 0 && <ArrowRight className="h-3 w-3 text-slate-300" />}
                              <ModelChip model={c} />
                            </span>
                          ))}
                          {r.candidates.length === 0 && <span className="text-slate-300">—</span>}
                        </div>
                      </td>
                      <td className="whitespace-normal">
                        {cfg.variants?.length ? (
                          <div className="flex flex-col gap-0.5 text-xs">
                            {cfg.variants.map((v) => (
                              <span key={v.name}>
                                <span className="font-medium">{v.name}</span> <span className="font-mono text-slate-500">{v.model}</span>{' '}
                                <span className="text-slate-400">w={v.weight}</span>
                              </span>
                            ))}
                          </div>
                        ) : (
                          <span className="text-slate-300">—</span>
                        )}
                      </td>
                      <td className="text-xs">
                        {cfg.shadow?.model ? (
                          <span>
                            <span className="font-mono">{cfg.shadow.model}</span>{' '}
                            <span className="text-slate-400">@ {Math.round((cfg.shadow.sample_rate ?? 0) * 100)}%</span>
                          </span>
                        ) : (
                          <span className="text-slate-300">—</span>
                        )}
                      </td>
                      <td>{cfg.strict ? <Badge tone="amber">strict</Badge> : <span className="text-slate-300">—</span>}</td>
                      <td className="text-right">
                        <div className="inline-flex gap-1">
                          <button className="btn btn-ghost btn-sm" onClick={() => setEditing(r)}>
                            <Pencil className="h-3.5 w-3.5" /> Edit
                          </button>
                          <button
                            className="btn btn-ghost btn-sm text-red-600"
                            disabled={del.isPending}
                            onClick={async () => {
                              if (
                                await confirmDialog({
                                  title: `Delete policy "${r.name}"?`,
                                  message: 'Requests using this route alias will fail or fall back to the global policy.',
                                  confirmLabel: 'Delete',
                                  danger: true,
                                })
                              )
                                del.mutate(r.id)
                            }}
                          >
                            <Trash className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </TableWrap>
        )}
      </Card>
      <RouteModal
        open={creating || !!editing}
        route={editing}
        onClose={() => {
          setCreating(false)
          setEditing(null)
        }}
      />
    </div>
  )
}

function RouteModal({ open, route, onClose }: { open: boolean; route: RoutePolicy | null; onClose: () => void }) {
  const qc = useQueryClient()
  const models = useModels()
  const teams = useTeams(true)
  const [name, setName] = useState('')
  const [teamId, setTeamId] = useState('')
  const [strategy, setStrategy] = useState<Strategy>('cheapest')
  const [candidates, setCandidates] = useState<string[]>([])
  const [variants, setVariants] = useState<AbVariant[]>([])
  const [shadowOn, setShadowOn] = useState(false)
  const [shadowModel, setShadowModel] = useState('')
  const [shadowRate, setShadowRate] = useState('0.1')
  const [strict, setStrict] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    if (!open) return
    const cfg = route?.config ?? {}
    setName(route?.name ?? '')
    setTeamId(route?.team_id ?? '')
    setStrategy(route?.strategy ?? 'cheapest')
    setCandidates([...(route?.candidates ?? [])])
    setVariants((cfg.variants ?? []).map((v) => ({ ...v })))
    setShadowOn(!!cfg.shadow?.model)
    setShadowModel(cfg.shadow?.model ?? '')
    setShadowRate(String(cfg.shadow?.sample_rate ?? 0.1))
    setStrict(!!cfg.strict)
    setErr(null)
  }, [open, route])

  const m = useMutation({
    mutationFn: (body: RouteBody) => (route ? api.updateRoute(route.id, body) : api.createRoute(body)),
    onSuccess: () => {
      toast.success(route ? 'Routing policy updated' : 'Routing policy created')
      qc.invalidateQueries({ queryKey: ['routes'] })
      onClose()
    },
  })

  const modelList = models.data ?? []
  const weightTotal = variants.reduce((s, v) => s + (Number(v.weight) || 0), 0)

  const submit = () => {
    if (!name.trim()) return setErr('Name is required')
    let cands = candidates
    const config: RouteConfig = { ...(route?.config ?? {}) }
    delete config.variants
    delete config.shadow
    config.strict = strict
    if (strategy === 'ab') {
      const clean = variants.filter((v) => v.name.trim() && v.model)
      if (!clean.length) return setErr('A/B strategy needs at least one variant with a name and model')
      if (clean.some((v) => !(Number(v.weight) > 0))) return setErr('Variant weights must be positive numbers')
      config.variants = clean.map((v) => ({ name: v.name.trim(), model: v.model, weight: Number(v.weight) }))
      if (!cands.length) cands = [...new Set(clean.map((v) => v.model))]
    } else if (!cands.length) {
      return setErr('Add at least one candidate model')
    }
    if (shadowOn) {
      const rate = Number(shadowRate)
      if (!shadowModel) return setErr('Choose a shadow model')
      if (!(rate >= 0 && rate <= 1)) return setErr('Shadow sample rate must be between 0 and 1')
      config.shadow = { model: shadowModel, sample_rate: rate }
    }
    setErr(null)
    m.mutate({ name: name.trim(), team_id: teamId || null, strategy, candidates: cands, config })
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="xl"
      title={route ? `Edit policy "${route.name}"` : 'New routing policy'}
      footer={
        <>
          <button className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" onClick={submit} disabled={m.isPending}>
            {m.isPending && <Spinner />} {route ? 'Save policy' : 'Create policy'}
          </button>
        </>
      }
    >
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="space-y-4">
          <Field label="Name (route alias)" hint="Clients call it with model: &quot;<name>&quot;">
            <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="default" autoFocus />
          </Field>
          <Field label="Scope" hint={route ? 'Scope cannot be changed after creation' : undefined}>
            <select className="input" value={teamId} onChange={(e) => setTeamId(e.target.value)} disabled={!!route}>
              <option value="">Global (all teams)</option>
              {(teams.data ?? []).map((t) => (
                <option key={t.id} value={t.id}>
                  Team: {t.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Strategy" hint={STRATEGY_HELP[strategy]}>
            <select className="input" value={strategy} onChange={(e) => setStrategy(e.target.value as Strategy)}>
              {STRATEGIES.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </Field>
          <Toggle
            checked={strict}
            onChange={setStrict}
            label="Strict"
            description="Never fall back outside the candidate list (no last-resort model)"
          />
          <div className="rounded-md border border-slate-200 p-3">
            <Toggle checked={shadowOn} onChange={setShadowOn} label="Shadow traffic" description="Mirror a sample of requests to a candidate model and compare" />
            {shadowOn && (
              <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
                <Field label="Shadow model" className="sm:col-span-2">
                  <select className="input" value={shadowModel} onChange={(e) => setShadowModel(e.target.value)}>
                    <option value="">Select…</option>
                    {modelList.map((mm) => (
                      <option key={mm.id} value={mm.id}>
                        {mm.id}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label="Sample rate (0–1)">
                  <input
                    className="input"
                    type="number"
                    min={0}
                    max={1}
                    step={0.05}
                    value={shadowRate}
                    onChange={(e) => setShadowRate(e.target.value)}
                  />
                </Field>
              </div>
            )}
          </div>
        </div>
        <div className="space-y-4">
          <Field label="Candidates (priority / fallback order)">
            {models.isError ? <ErrorAlert error={models.error} /> : <OrderedModelPicker models={modelList} value={candidates} onChange={setCandidates} />}
          </Field>
          {strategy === 'ab' && (
            <div>
              <div className="mb-1 flex items-center justify-between">
                <span className="label mb-0">A/B variants</span>
                <span className="text-xs text-slate-500">total weight {weightTotal}</span>
              </div>
              <div className="space-y-2">
                {variants.map((v, i) => (
                  <div key={i} className="flex items-center gap-2">
                    <input
                      className="input w-28"
                      placeholder="name"
                      value={v.name}
                      onChange={(e) => setVariants(variants.map((x, j) => (j === i ? { ...x, name: e.target.value } : x)))}
                    />
                    <select
                      className="input flex-1"
                      value={v.model}
                      onChange={(e) => setVariants(variants.map((x, j) => (j === i ? { ...x, model: e.target.value } : x)))}
                    >
                      <option value="">model…</option>
                      {modelList.map((mm) => (
                        <option key={mm.id} value={mm.id}>
                          {mm.id}
                        </option>
                      ))}
                    </select>
                    <input
                      className="input w-20"
                      type="number"
                      min={0}
                      step="any"
                      title="weight"
                      value={v.weight}
                      onChange={(e) => setVariants(variants.map((x, j) => (j === i ? { ...x, weight: Number(e.target.value) } : x)))}
                    />
                    <span className="w-10 text-right text-xs text-slate-400">
                      {weightTotal > 0 ? `${Math.round(((Number(v.weight) || 0) / weightTotal) * 100)}%` : ''}
                    </span>
                    <button className="btn btn-ghost btn-sm text-red-600" onClick={() => setVariants(variants.filter((_, j) => j !== i))}>
                      <X className="h-3.5 w-3.5" />
                    </button>
                  </div>
                ))}
                <button
                  className="btn btn-secondary btn-sm"
                  onClick={() =>
                    setVariants([...variants, { name: String.fromCharCode(97 + variants.length), model: '', weight: 50 }])
                  }
                >
                  <Plus className="h-3.5 w-3.5" /> Add variant
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
      {err && (
        <div className="mt-4">
          <InfoAlert>{err}</InfoAlert>
        </div>
      )}
    </Modal>
  )
}
