import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, DatabaseZap, KeyRound, Pencil, Plus, Power, RotateCcw, Save, ScrollText, Trash } from 'lucide-react'
import { BUDGET_PERIODS, api } from '../api'
import type { ApiKey, BlockedTopic, BudgetPeriod, CreateKeyResponse, Team, TeamMutable } from '../api'
import { useModels, useRoutePolicies } from '../lib/queries'
import { parseOptNum } from '../lib/format'
import { confirmDialog, toast } from '../lib/stores'
import { BudgetCell, TokenCell } from '../components/TeamUsage'
import { ModelCheckboxList } from '../components/ModelPicker'
import {
  Badge,
  Card,
  EmptyState,
  ErrorAlert,
  Field,
  KV,
  KeyReveal,
  Modal,
  PageHeader,
  RelTime,
  Skeleton,
  Spinner,
  TableWrap,
  TagInput,
  Toggle,
} from '../components/ui'

interface TeamForm {
  name: string
  budget_inr: string
  token_budget: string
  budget_period: BudgetPeriod
  default_route: string
  allowed_models: string[]
  cache_enabled: boolean
  cache_threshold: number
  cache_ttl_s: string
  cache_max_temperature: string
  pii_restore: boolean
  pii_redact_output: boolean
  blocked_topics: string[]
}

const numStr = (v: number | null | undefined) => (v == null ? '' : String(v))

function topicName(t: BlockedTopic): string {
  return typeof t === 'string' ? t : t?.name ?? JSON.stringify(t)
}

function toForm(t: Team): TeamForm {
  return {
    name: t.name,
    budget_inr: numStr(t.budget_inr),
    token_budget: numStr(t.token_budget),
    budget_period: t.budget_period ?? 'monthly',
    default_route: t.default_route ?? 'default',
    allowed_models: [...(t.allowed_models ?? [])],
    cache_enabled: !!t.cache_enabled,
    cache_threshold: t.cache_threshold ?? 0.92,
    cache_ttl_s: numStr(t.cache_ttl_s),
    cache_max_temperature: numStr(t.cache_max_temperature),
    pii_restore: !!t.pii_restore,
    pii_redact_output: !!t.pii_redact_output,
    blocked_topics: (t.blocked_topics ?? []).map(topicName),
  }
}

function toPatch(f: TeamForm, original: Team): TeamMutable {
  // Structured topics ({name, keywords, ...}) are edited by name; keep their full spec when the name is retained.
  const specs = new Map((original.blocked_topics ?? []).map((t) => [topicName(t), t] as const))
  const patch: TeamMutable = {
    name: f.name.trim(),
    budget_inr: parseOptNum(f.budget_inr),
    token_budget: parseOptNum(f.token_budget),
    budget_period: f.budget_period,
    // The gateway treats [] as "no models allowed"; null means every enabled model.
    allowed_models: f.allowed_models.length ? f.allowed_models : null,
    cache_enabled: f.cache_enabled,
    cache_threshold: Math.round(f.cache_threshold * 100) / 100,
    pii_restore: f.pii_restore,
    pii_redact_output: f.pii_redact_output,
    blocked_topics: f.blocked_topics.map((n) => specs.get(n) ?? n),
  }
  if (f.default_route.trim()) patch.default_route = f.default_route.trim()
  const ttl = parseOptNum(f.cache_ttl_s)
  if (ttl != null) patch.cache_ttl_s = ttl
  const maxTemp = parseOptNum(f.cache_max_temperature)
  if (maxTemp != null) patch.cache_max_temperature = maxTemp
  return patch
}

export default function TeamDetail() {
  const { id = '' } = useParams()
  const qc = useQueryClient()
  const navigate = useNavigate()
  const q = useQuery({ queryKey: ['team', id], queryFn: () => api.team(id), enabled: !!id })
  const models = useModels()
  const routes = useRoutePolicies()
  const [form, setForm] = useState<TeamForm | null>(null)
  const [newKeyOpen, setNewKeyOpen] = useState(false)
  const [editKey, setEditKey] = useState<ApiKey | null>(null)

  const team = q.data
  const baseRef = useRef('')
  useEffect(() => {
    if (!team) return
    const next = toForm(team)
    // Only overwrite the form on refetch if the user has no unsaved edits.
    setForm((cur) => (!cur || JSON.stringify(cur) === baseRef.current ? next : cur))
    baseRef.current = JSON.stringify(next)
  }, [team])

  const dirty = useMemo(() => !!team && !!form && JSON.stringify(toForm(team)) !== JSON.stringify(form), [team, form])

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ['team', id] })
    qc.invalidateQueries({ queryKey: ['teams'] })
  }

  const save = useMutation({
    mutationFn: (body: TeamMutable) => api.updateTeam(id, body),
    onSuccess: (updated) => {
      toast.success('Team settings saved')
      if (updated && typeof updated === 'object' && 'id' in updated) {
        const next = toForm({ ...(team as Team), ...updated })
        baseRef.current = JSON.stringify(next)
        setForm(next)
      }
      invalidate()
    },
  })

  const purge = useMutation({
    mutationFn: () => api.purgeCache(id),
    onSuccess: (r) => toast.success(`Purged ${r.purged} cache entr${r.purged === 1 ? 'y' : 'ies'}`),
  })

  const remove = useMutation({
    mutationFn: () => api.deleteTeam(id),
    onSuccess: () => {
      toast.success('Team deleted')
      qc.invalidateQueries({ queryKey: ['teams'] })
      navigate('/teams')
    },
  })

  const keyUpdate = useMutation({
    mutationFn: ({ keyId, body }: { keyId: string; body: Parameters<typeof api.updateKey>[1] }) => api.updateKey(keyId, body),
    onSuccess: () => {
      toast.success('Key updated')
      invalidate()
    },
  })

  const revoke = useMutation({
    mutationFn: (keyId: string) => api.revokeKey(keyId),
    onSuccess: () => {
      toast.success('Key revoked')
      invalidate()
    },
  })

  const routeOptions = useMemo(() => {
    const opts = (routes.data ?? []).filter((r) => !r.team_id || r.team_id === id)
    return opts
  }, [routes.data, id])

  if (q.isLoading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-32" />
        <Skeleton className="h-96" />
      </div>
    )
  }
  if (q.isError || !team) {
    return (
      <div>
        <BackLink />
        <ErrorAlert error={q.error ?? 'Team not found'} onRetry={() => q.refetch()} />
      </div>
    )
  }

  const set = <K extends keyof TeamForm>(k: K, v: TeamForm[K]) => setForm((f) => (f ? { ...f, [k]: v } : f))
  const keys = [...(team.keys ?? [])].sort((a, b) => (a.status === b.status ? 0 : a.status === 'active' ? -1 : 1))

  return (
    <div>
      <BackLink />
      <PageHeader
        title={
          <span className="flex items-center gap-2">
            {team.name}
            {team.is_eval && <Badge tone="violet">eval</Badge>}
          </span>
        }
        subtitle={
          <span className="font-mono text-xs">
            {team.id} · updated <RelTime ts={team.updated_at} />
          </span>
        }
        actions={
          <>
            <Link className="btn btn-secondary" to={`/traces?team_id=${team.id}`}>
              <ScrollText className="h-4 w-4" /> Traces
            </Link>
            <button
              className="btn btn-secondary"
              disabled={purge.isPending}
              onClick={async () => {
                if (
                  await confirmDialog({
                    title: 'Purge semantic cache?',
                    message: `All cached responses for "${team.name}" will be deleted. Subsequent requests will hit providers until the cache warms up.`,
                    confirmLabel: 'Purge cache',
                    danger: true,
                  })
                )
                  purge.mutate()
              }}
            >
              {purge.isPending ? <Spinner /> : <DatabaseZap className="h-4 w-4" />} Purge cache
            </button>
            <button
              className="btn btn-secondary text-red-600"
              disabled={remove.isPending}
              onClick={async () => {
                if (
                  await confirmDialog({
                    title: `Delete team "${team.name}"?`,
                    message: 'This removes the team and revokes all of its API keys. This cannot be undone.',
                    confirmLabel: 'Delete team',
                    danger: true,
                  })
                )
                  remove.mutate()
              }}
            >
              <Trash className="h-4 w-4" /> Delete
            </button>
          </>
        }
      />

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Card title="Current usage" subtitle={team.usage ? `${team.usage.period} · ${team.usage.period_id}` : team.budget_period}>
          <div className="space-y-4">
            <div>
              <div className="label">Spend vs ₹ budget</div>
              <BudgetCell team={team} />
            </div>
            <div>
              <div className="label">Tokens vs token budget</div>
              <TokenCell team={team} />
            </div>
          </div>
        </Card>
        <Card title="Summary" className="lg:col-span-2">
          <KV
            cols={3}
            items={[
              ['Default route', team.default_route ?? 'none'],
              ['Allowed models', team.allowed_models?.length ? `${team.allowed_models.length} models` : 'all models'],
              ['API keys', `${keys.filter((k) => k.status === 'active').length} active / ${keys.length}`],
              ['Cache', team.cache_enabled ? `on · threshold ${team.cache_threshold?.toFixed(2)} · ttl ${team.cache_ttl_s}s` : 'off'],
              ['PII', `${team.pii_restore ? 'restore' : 'no restore'} · ${team.pii_redact_output ? 'redact output' : 'output as-is'}`],
              ['Created', <RelTime key="c" ts={team.created_at} />],
            ]}
          />
        </Card>
      </div>

      {form && (
        <Card
          className="mt-6"
          title="Settings"
          subtitle="Changes apply to new requests immediately after saving"
          actions={
            <>
              {dirty && <span className="text-xs font-medium text-amber-600">Unsaved changes</span>}
              <button className="btn btn-secondary" disabled={!dirty || save.isPending} onClick={() => setForm(toForm(team))}>
                <RotateCcw className="h-4 w-4" /> Reset
              </button>
              <button
                className="btn btn-primary"
                disabled={!dirty || save.isPending || !form.name.trim()}
                onClick={() => save.mutate(toPatch(form, team))}
              >
                {save.isPending ? <Spinner /> : <Save className="h-4 w-4" />} Save changes
              </button>
            </>
          }
        >
          <div className="grid grid-cols-1 gap-8 xl:grid-cols-2">
            <div className="space-y-6">
              <section>
                <h3 className="mb-3 text-xs font-semibold uppercase tracking-wide text-slate-500">General & budget</h3>
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <Field label="Name" className="sm:col-span-2">
                    <input className="input" value={form.name} onChange={(e) => set('name', e.target.value)} />
                  </Field>
                  <Field label="Budget (₹)" hint="Empty = unlimited">
                    <input
                      className="input"
                      type="number"
                      min={0}
                      step="any"
                      value={form.budget_inr}
                      onChange={(e) => set('budget_inr', e.target.value)}
                    />
                  </Field>
                  <Field label="Token budget" hint="Empty = unlimited">
                    <input
                      className="input"
                      type="number"
                      min={0}
                      value={form.token_budget}
                      onChange={(e) => set('token_budget', e.target.value)}
                    />
                  </Field>
                  <Field label="Budget period">
                    <select
                      className="input"
                      value={form.budget_period}
                      onChange={(e) => set('budget_period', e.target.value as BudgetPeriod)}
                    >
                      {BUDGET_PERIODS.map((p) => (
                        <option key={p} value={p}>
                          {p}
                        </option>
                      ))}
                    </select>
                  </Field>
                  <Field label="Default route" hint="Used when clients send model: &quot;auto&quot;">
                    <select className="input" value={form.default_route} onChange={(e) => set('default_route', e.target.value)}>
                      {routeOptions.map((r) => (
                        <option key={r.id} value={r.name}>
                          {r.name} ({r.team_id ? 'team' : 'global'} · {r.strategy})
                        </option>
                      ))}
                      {form.default_route && !routeOptions.some((r) => r.name === form.default_route) && (
                        <option value={form.default_route}>{form.default_route} (no matching policy)</option>
                      )}
                    </select>
                  </Field>
                </div>
              </section>

              <section>
                <h3 className="mb-3 text-xs font-semibold uppercase tracking-wide text-slate-500">Semantic cache</h3>
                <div className="space-y-4">
                  <Toggle
                    checked={form.cache_enabled}
                    onChange={(v) => set('cache_enabled', v)}
                    label="Cache enabled"
                    description="Serve exact & semantically similar prompts from cache"
                  />
                  <Field label={`Similarity threshold: ${form.cache_threshold.toFixed(2)}`} hint="Higher = stricter matching (0.80–0.99)">
                    <input
                      type="range"
                      min={Math.min(0.8, form.cache_threshold)}
                      max={Math.max(0.99, form.cache_threshold)}
                      step={0.01}
                      value={form.cache_threshold}
                      disabled={!form.cache_enabled}
                      onChange={(e) => set('cache_threshold', Number(e.target.value))}
                      className="w-full accent-tomato-500"
                    />
                  </Field>
                  <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                    <Field label="TTL (seconds)">
                      <input
                        className="input"
                        type="number"
                        min={0}
                        value={form.cache_ttl_s}
                        disabled={!form.cache_enabled}
                        onChange={(e) => set('cache_ttl_s', e.target.value)}
                      />
                    </Field>
                    <Field label="Max temperature" hint="Requests above this temperature bypass the cache">
                      <input
                        className="input"
                        type="number"
                        min={0}
                        max={2}
                        step={0.1}
                        value={form.cache_max_temperature}
                        disabled={!form.cache_enabled}
                        onChange={(e) => set('cache_max_temperature', e.target.value)}
                      />
                    </Field>
                  </div>
                </div>
              </section>

              <section>
                <h3 className="mb-3 text-xs font-semibold uppercase tracking-wide text-slate-500">Privacy & guardrails</h3>
                <div className="space-y-4">
                  <Toggle
                    checked={form.pii_restore}
                    onChange={(v) => set('pii_restore', v)}
                    label="Restore PII in responses"
                    description="Re-insert original values for redacted placeholders in model output"
                  />
                  <Toggle
                    checked={form.pii_redact_output}
                    onChange={(v) => set('pii_redact_output', v)}
                    label="Redact PII in output"
                    description="Scan and mask PII generated by the model"
                  />
                  <Field label="Blocked topics" hint="Requests about these topics are rejected">
                    <TagInput value={form.blocked_topics} onChange={(v) => set('blocked_topics', v)} placeholder="Add topic…" />
                  </Field>
                </div>
              </section>
            </div>

            <section>
              <h3 className="mb-3 text-xs font-semibold uppercase tracking-wide text-slate-500">Allowed models</h3>
              <p className="mb-2 text-xs text-slate-500">
                {form.allowed_models.length === 0
                  ? 'No restriction — the team may use every enabled model.'
                  : `Restricted to ${form.allowed_models.length} model(s).`}
              </p>
              {models.isError ? (
                <ErrorAlert error={models.error} />
              ) : (
                <ModelCheckboxList
                  models={models.data ?? []}
                  value={form.allowed_models}
                  onChange={(v) => set('allowed_models', v)}
                  maxHeight="max-h-[420px]"
                  showPrices
                />
              )}
            </section>
          </div>
        </Card>
      )}

      <Card
        className="mt-6"
        title="API keys"
        subtitle="Keys are hashed at rest; plaintext is only shown on creation"
        bodyClassName="p-0"
        actions={
          <button className="btn btn-primary" onClick={() => setNewKeyOpen(true)}>
            <Plus className="h-4 w-4" /> New key
          </button>
        }
      >
        {keys.length === 0 ? (
          <EmptyState icon={<KeyRound className="h-6 w-6" />} title="No API keys" description="Create a key to start sending traffic." />
        ) : (
          <TableWrap>
            <table className="tbl">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Prefix</th>
                  <th className="text-right">RPM limit</th>
                  <th>Status</th>
                  <th>Created</th>
                  <th>Last used</th>
                  <th className="text-right">Actions</th>
                </tr>
              </thead>
              <tbody>
                {keys.map((k) => (
                  <tr key={k.id} className={k.status !== 'active' ? 'opacity-60' : ''}>
                    <td>{k.name || <span className="text-slate-400">unnamed</span>}</td>
                    <td className="font-mono text-xs">{k.key_prefix}…</td>
                    <td className="text-right tabular-nums">{k.rpm_limit ?? '∞'}</td>
                    <td>
                      <Badge tone={k.status === 'active' ? 'green' : 'red'}>{k.status}</Badge>
                    </td>
                    <td className="text-xs text-slate-500">
                      <RelTime ts={k.created_at} />
                    </td>
                    <td className="text-xs text-slate-500">
                      {k.last_used_at ? <RelTime ts={k.last_used_at} /> : 'never'}
                    </td>
                    <td className="text-right">
                      <div className="inline-flex gap-1">
                        <button className="btn btn-ghost btn-sm" onClick={() => setEditKey(k)} title="Edit RPM limit">
                          <Pencil className="h-3.5 w-3.5" /> RPM
                        </button>
                        {k.status === 'active' ? (
                          <button
                            className="btn btn-ghost btn-sm text-red-600"
                            disabled={revoke.isPending}
                            onClick={async () => {
                              if (
                                await confirmDialog({
                                  title: 'Revoke API key?',
                                  message: `Key ${k.key_prefix}… will stop working immediately.`,
                                  confirmLabel: 'Revoke',
                                  danger: true,
                                })
                              )
                                revoke.mutate(k.id)
                            }}
                          >
                            <Power className="h-3.5 w-3.5" /> Revoke
                          </button>
                        ) : (
                          <button
                            className="btn btn-ghost btn-sm"
                            disabled={keyUpdate.isPending}
                            onClick={() => keyUpdate.mutate({ keyId: k.id, body: { status: 'active' } })}
                          >
                            <RotateCcw className="h-3.5 w-3.5" /> Reactivate
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </Card>

      <NewKeyModal open={newKeyOpen} teamId={id} onClose={() => setNewKeyOpen(false)} onCreated={invalidate} />
      <EditKeyModal
        apiKey={editKey}
        onClose={() => setEditKey(null)}
        busy={keyUpdate.isPending}
        onSave={(rpm) =>
          editKey &&
          keyUpdate.mutate({ keyId: editKey.id, body: { rpm_limit: rpm } }, { onSuccess: () => setEditKey(null) })
        }
      />
    </div>
  )
}

function BackLink() {
  return (
    <Link to="/teams" className="mb-3 inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-800">
      <ArrowLeft className="h-4 w-4" /> Teams
    </Link>
  )
}

function NewKeyModal({
  open,
  teamId,
  onClose,
  onCreated,
}: {
  open: boolean
  teamId: string
  onClose: () => void
  onCreated: () => void
}) {
  const [name, setName] = useState('')
  const [rpm, setRpm] = useState('60')
  const [created, setCreated] = useState<CreateKeyResponse | null>(null)
  const m = useMutation({
    mutationFn: () => api.createKey(teamId, { name: name.trim() || undefined, rpm_limit: parseOptNum(rpm) }),
    onSuccess: (res) => {
      setCreated(res)
      onCreated()
    },
  })
  const close = () => {
    setName('')
    setRpm('60')
    setCreated(null)
    m.reset()
    onClose()
  }
  return (
    <Modal
      open={open}
      onClose={close}
      title={created ? 'API key created' : 'New API key'}
      footer={
        created ? (
          <button className="btn btn-primary" onClick={close}>
            I've copied the key
          </button>
        ) : (
          <>
            <button className="btn btn-secondary" onClick={close}>
              Cancel
            </button>
            <button className="btn btn-primary" onClick={() => m.mutate()} disabled={m.isPending}>
              {m.isPending && <Spinner />} Create key
            </button>
          </>
        )
      }
    >
      {created ? (
        <KeyReveal apiKey={created.api_key} />
      ) : (
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault()
            m.mutate()
          }}
        >
          <Field label="Name (optional)">
            <input className="input" autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. prod-backend" />
          </Field>
          <Field label="RPM limit" hint="Requests per minute; leave empty for unlimited">
            <input className="input" type="number" min={1} value={rpm} onChange={(e) => setRpm(e.target.value)} />
          </Field>
        </form>
      )}
    </Modal>
  )
}

function EditKeyModal({
  apiKey,
  onClose,
  onSave,
  busy,
}: {
  apiKey: ApiKey | null
  onClose: () => void
  onSave: (rpm: number | null) => void
  busy: boolean
}) {
  const [rpm, setRpm] = useState('')
  useEffect(() => {
    if (apiKey) setRpm(apiKey.rpm_limit == null ? '' : String(apiKey.rpm_limit))
  }, [apiKey])
  return (
    <Modal
      open={!!apiKey}
      onClose={onClose}
      size="sm"
      title={`Edit key ${apiKey?.key_prefix ?? ''}…`}
      footer={
        <>
          <button className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" disabled={busy} onClick={() => onSave(parseOptNum(rpm))}>
            {busy && <Spinner />} Save
          </button>
        </>
      }
    >
      <form
        onSubmit={(e) => {
          e.preventDefault()
          onSave(parseOptNum(rpm))
        }}
      >
        <Field label="RPM limit" hint="Requests per minute; leave empty for unlimited">
          <input className="input" type="number" min={1} autoFocus value={rpm} onChange={(e) => setRpm(e.target.value)} />
        </Field>
      </form>
    </Modal>
  )
}
