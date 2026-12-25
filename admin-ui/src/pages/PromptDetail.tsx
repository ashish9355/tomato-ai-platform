import { useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, ArrowRight, Eye, GitCompare, ListClock, Play, Plus, Rocket } from 'lucide-react'
import { api } from '../api'
import type { NewVersionBody, PromptDetail as PromptDetailT, PromptVersion, RenderBody, RenderResponse } from '../api'
import { diffLines, diffStats, sideBySide } from '../lib/diff'
import { extractPlaceholders, normalizeVariables, parseJson, parsePromptJson } from '../lib/json'
import { pretty } from '../lib/format'
import { confirmDialog, toast } from '../lib/stores'
import { LabelBadges } from '../components/badges'
import {
  Badge,
  Card,
  EmptyState,
  ErrorAlert,
  Field,
  InfoAlert,
  Modal,
  PageHeader,
  RelTime,
  Skeleton,
  Spinner,
  TableWrap,
  Tabs,
  cx,
} from '../components/ui'
import type { Tone } from '../components/ui'

type Tab = 'versions' | 'diff' | 'render' | 'history'

const roleTone = (role: string): Tone =>
  role === 'system' ? 'violet' : role === 'user' ? 'blue' : role === 'assistant' ? 'green' : 'gray'

function labelsFor(labels: Record<string, number> | undefined, version: number): string[] {
  return Object.entries(labels ?? {})
    .filter(([, v]) => v === version)
    .map(([l]) => l)
}

function versionText(v: PromptVersion | undefined): string {
  if (!v) return ''
  const lines: string[] = []
  for (const m of v.template ?? []) {
    lines.push(`### ${m.role}`)
    lines.push(...String(m.content ?? '').split('\n'))
    lines.push('')
  }
  lines.push('### variables')
  lines.push(...JSON.stringify(v.variables ?? [], null, 2).split('\n'))
  lines.push('')
  lines.push('### params')
  lines.push(...JSON.stringify(v.params ?? {}, null, 2).split('\n'))
  return lines.join('\n')
}

export default function PromptDetail() {
  const { id = '' } = useParams()
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['prompt', id], queryFn: () => api.prompt(id), enabled: !!id })
  const [tab, setTab] = useState<Tab>('versions')
  const [selected, setSelected] = useState<number | null>(null)
  const [diffA, setDiffA] = useState<number | null>(null)
  const [diffB, setDiffB] = useState<number | null>(null)
  const [newOpen, setNewOpen] = useState(false)
  const [renderVersion, setRenderVersion] = useState<string>('label:production')

  const data = q.data
  const versions = useMemo(() => [...(data?.versions ?? [])].sort((a, b) => b.version - a.version), [data])
  const latest = versions[0]

  useEffect(() => {
    if (!versions.length) return
    if (selected == null || !versions.some((v) => v.version === selected)) {
      setSelected(data?.labels?.production ?? versions[0].version)
    }
    if (diffB == null) setDiffB(versions[0].version)
    if (diffA == null) setDiffA(versions[1]?.version ?? versions[0].version)
  }, [versions, data, selected, diffA, diffB])

  const promote = useMutation({
    mutationFn: ({ version, label }: { version: number; label: string }) => api.promote(id, version, label),
    onSuccess: (r, vars) => {
      toast.success(`v${r?.version ?? vars.version} is now ${r?.label ?? vars.label} — live instantly`)
      qc.invalidateQueries({ queryKey: ['prompt', id] })
      qc.invalidateQueries({ queryKey: ['prompts'] })
    },
  })

  const doPromote = async (version: number, label: 'production' | 'staging') => {
    const current = data?.labels?.[label]
    const ok = await confirmDialog({
      title: `Promote v${version} to ${label}?`,
      message:
        `${current != null ? `"${label}" currently points to v${current}. ` : ''}` +
        `Clients resolving ${data?.name}@${label} will get v${version} immediately — no deploy needed.`,
      confirmLabel: `Promote to ${label}`,
      danger: label === 'production',
    })
    if (ok) promote.mutate({ version, label })
  }

  if (q.isLoading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-8 w-72" />
        <Skeleton className="h-96" />
      </div>
    )
  }
  if (q.isError || !data) {
    return (
      <div>
        <BackLink />
        <ErrorAlert error={q.error ?? 'Prompt not found'} onRetry={() => q.refetch()} />
      </div>
    )
  }

  const selectedVersion = versions.find((v) => v.version === selected)

  return (
    <div>
      <BackLink />
      <PageHeader
        title={
          <span className="flex flex-wrap items-center gap-2">
            {data.name} <LabelBadges labels={data.labels} />
          </span>
        }
        subtitle={data.description || <span className="font-mono text-xs">{data.id}</span>}
        actions={
          <button className="btn btn-primary" onClick={() => setNewOpen(true)}>
            <Plus className="h-4 w-4" /> New version
          </button>
        }
      />

      <Tabs<Tab>
        active={tab}
        onChange={setTab}
        tabs={[
          { id: 'versions', label: `Versions (${versions.length})` },
          { id: 'diff', label: 'Diff' },
          { id: 'render', label: 'Render preview' },
          { id: 'history', label: `Label history (${data.history?.length ?? 0})` },
        ]}
      />

      {tab === 'versions' && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-[280px_1fr]">
          <Card bodyClassName="p-0" title="Versions">
            <ul className="max-h-[70vh] divide-y divide-slate-100 overflow-y-auto">
              {versions.map((v) => {
                const ls = labelsFor(data.labels, v.version)
                return (
                  <li key={v.version}>
                    <button
                      className={cx(
                        'w-full px-4 py-3 text-left transition-colors hover:bg-slate-50',
                        v.version === selected && 'bg-tomato-50/60 ring-1 ring-inset ring-tomato-200',
                      )}
                      onClick={() => setSelected(v.version)}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold text-slate-800">v{v.version}</span>
                        <span className="flex gap-1">
                          {ls.map((l) => (
                            <Badge key={l} tone={l === 'production' ? 'green' : l === 'staging' ? 'amber' : 'gray'}>
                              {l}
                            </Badge>
                          ))}
                        </span>
                      </div>
                      {v.notes && <div className="mt-0.5 line-clamp-2 text-xs text-slate-600">{v.notes}</div>}
                      <div className="mt-1 text-[11px] text-slate-400">
                        <RelTime ts={v.created_at} />
                        {v.created_by && ` · ${v.created_by}`}
                      </div>
                    </button>
                  </li>
                )
              })}
            </ul>
          </Card>
          {selectedVersion ? (
            <VersionView
              prompt={data}
              version={selectedVersion}
              busy={promote.isPending}
              onPromote={doPromote}
              onDiff={() => {
                setDiffA(data.labels?.production ?? versions[versions.length - 1].version)
                setDiffB(selectedVersion.version)
                setTab('diff')
              }}
              onRender={() => {
                setRenderVersion(`version:${selectedVersion.version}`)
                setTab('render')
              }}
            />
          ) : (
            <Card>
              <EmptyState title="Select a version" />
            </Card>
          )}
        </div>
      )}

      {tab === 'diff' && (
        <DiffView
          versions={versions}
          a={diffA}
          b={diffB}
          setA={setDiffA}
          setB={setDiffB}
          labels={data.labels}
        />
      )}

      {tab === 'render' && (
        <RenderPreview promptId={id} prompt={data} versions={versions} source={renderVersion} setSource={setRenderVersion} />
      )}

      {tab === 'history' && <HistoryTimeline prompt={data} />}

      <NewVersionModal
        open={newOpen}
        onClose={() => setNewOpen(false)}
        promptId={id}
        base={latest}
        onCreated={(v) => {
          setSelected(v)
          setTab('versions')
        }}
      />
    </div>
  )
}

function BackLink() {
  return (
    <Link to="/prompts" className="mb-3 inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-800">
      <ArrowLeft className="h-4 w-4" /> Prompts
    </Link>
  )
}

function VersionView({
  prompt,
  version,
  busy,
  onPromote,
  onDiff,
  onRender,
}: {
  prompt: PromptDetailT
  version: PromptVersion
  busy: boolean
  onPromote: (v: number, label: 'production' | 'staging') => void
  onDiff: () => void
  onRender: () => void
}) {
  const isProd = prompt.labels?.production === version.version
  const isStaging = prompt.labels?.staging === version.version
  return (
    <Card
      title={
        <span className="flex items-center gap-2">
          Version {version.version}
          {labelsFor(prompt.labels, version.version).map((l) => (
            <Badge key={l} tone={l === 'production' ? 'green' : l === 'staging' ? 'amber' : 'gray'}>
              {l}
            </Badge>
          ))}
        </span>
      }
      subtitle={
        <span>
          created <RelTime ts={version.created_at} />
          {version.created_by && ` by ${version.created_by}`}
        </span>
      }
      actions={
        <>
          <button className="btn btn-secondary btn-sm" onClick={onDiff}>
            <GitCompare className="h-3.5 w-3.5" /> Diff
          </button>
          <button className="btn btn-secondary btn-sm" onClick={onRender}>
            <Eye className="h-3.5 w-3.5" /> Render
          </button>
          <button className="btn btn-secondary btn-sm" disabled={busy || isStaging} onClick={() => onPromote(version.version, 'staging')}>
            <Rocket className="h-3.5 w-3.5 text-amber-600" /> Promote to staging
          </button>
          <button className="btn btn-primary btn-sm" disabled={busy || isProd} onClick={() => onPromote(version.version, 'production')}>
            <Rocket className="h-3.5 w-3.5" /> Promote to production
          </button>
        </>
      }
    >
      {version.notes && <p className="mb-4 rounded-md bg-slate-50 px-3 py-2 text-sm text-slate-700">{version.notes}</p>}
      <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">Template</h3>
      <div className="space-y-3">
        {(version.template ?? []).map((m, i) => (
          <div key={i} className="overflow-hidden rounded-md border border-slate-200">
            <div className="border-b border-slate-200 bg-slate-50 px-3 py-1.5">
              <Badge tone={roleTone(m.role)}>{m.role}</Badge>
            </div>
            <pre className="whitespace-pre-wrap break-words p-3 font-mono text-xs leading-relaxed text-slate-800">{m.content}</pre>
          </div>
        ))}
      </div>
      <div className="mt-6 grid grid-cols-1 gap-6 xl:grid-cols-2">
        <div>
          <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">Variables</h3>
          {(version.variables ?? []).length === 0 ? (
            <p className="text-sm text-slate-400">No variables declared</p>
          ) : (
            <TableWrap className="rounded-md border border-slate-200">
              <table className="tbl">
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Description</th>
                    <th>Default</th>
                  </tr>
                </thead>
                <tbody>
                  {(version.variables ?? []).map((v) => (
                    <tr key={v.name}>
                      <td className="font-mono text-xs">{`{{${v.name}}}`}</td>
                      <td className="whitespace-normal text-slate-600">{v.description || '—'}</td>
                      <td className="font-mono text-xs text-slate-500">{v.default === undefined ? '—' : JSON.stringify(v.default)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableWrap>
          )}
        </div>
        <div>
          <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">Params</h3>
          <pre className="code">{pretty(version.params ?? {})}</pre>
        </div>
      </div>
    </Card>
  )
}

function DiffView({
  versions,
  a,
  b,
  setA,
  setB,
  labels,
}: {
  versions: PromptVersion[]
  a: number | null
  b: number | null
  setA: (v: number) => void
  setB: (v: number) => void
  labels: Record<string, number>
}) {
  const va = versions.find((v) => v.version === a)
  const vb = versions.find((v) => v.version === b)
  const ops = useMemo(() => diffLines(versionText(va), versionText(vb)), [va, vb])
  const rows = useMemo(() => sideBySide(ops), [ops])
  const stats = diffStats(ops)
  const [onlyChanges, setOnlyChanges] = useState(false)

  const opt = (v: PromptVersion) => {
    const ls = labelsFor(labels, v.version)
    return `v${v.version}${ls.length ? ` (${ls.join(', ')})` : ''}`
  }

  const cellCls = (kind: string | undefined) =>
    kind === 'delete' ? 'bg-red-50 text-red-900' : kind === 'insert' ? 'bg-emerald-50 text-emerald-900' : kind ? '' : 'bg-slate-50'

  const visible = onlyChanges ? rows.filter((r) => r.left?.kind !== 'equal') : rows

  return (
    <Card
      title={
        <span className="flex flex-wrap items-center gap-2">
          <select className="input w-auto py-1" value={a ?? ''} onChange={(e) => setA(Number(e.target.value))}>
            {versions.map((v) => (
              <option key={v.version} value={v.version}>
                {opt(v)}
              </option>
            ))}
          </select>
          <ArrowRight className="h-4 w-4 text-slate-400" />
          <select className="input w-auto py-1" value={b ?? ''} onChange={(e) => setB(Number(e.target.value))}>
            {versions.map((v) => (
              <option key={v.version} value={v.version}>
                {opt(v)}
              </option>
            ))}
          </select>
        </span>
      }
      actions={
        <>
          <span className="text-xs">
            <span className="font-medium text-emerald-700">+{stats.added}</span>{' '}
            <span className="font-medium text-red-700">−{stats.removed}</span>
          </span>
          <label className="flex items-center gap-1.5 text-xs text-slate-600">
            <input type="checkbox" checked={onlyChanges} onChange={(e) => setOnlyChanges(e.target.checked)} /> Only changes
          </label>
        </>
      }
      bodyClassName="p-0"
    >
      {stats.added === 0 && stats.removed === 0 ? (
        <EmptyState title="No differences" description="The selected versions are identical." />
      ) : (
        <TableWrap>
          <table className="w-full table-fixed border-collapse font-mono text-xs">
            <colgroup>
              <col className="w-10" />
              <col />
              <col className="w-10" />
              <col />
            </colgroup>
            <tbody>
              {visible.map((r, i) => (
                <tr key={i} className="align-top">
                  <td className="select-none border-r border-slate-100 px-2 py-0.5 text-right text-slate-400">{r.left?.no ?? ''}</td>
                  <td className={cx('whitespace-pre-wrap break-words border-r border-slate-200 px-2 py-0.5', cellCls(r.left?.kind))}>
                    {r.left ? (r.left.kind === 'delete' ? '- ' : '  ') + r.left.text : ''}
                  </td>
                  <td className="select-none border-r border-slate-100 px-2 py-0.5 text-right text-slate-400">{r.right?.no ?? ''}</td>
                  <td className={cx('whitespace-pre-wrap break-words px-2 py-0.5', cellCls(r.right?.kind))}>
                    {r.right ? (r.right.kind === 'insert' ? '+ ' : '  ') + r.right.text : ''}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </Card>
  )
}

function defaultVars(v: PromptVersion | undefined): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  const vars = normalizeVariables(v?.variables)
  for (const x of vars) out[x.name] = x.default ?? ''
  if (!vars.length) for (const name of extractPlaceholders(v?.template ?? [])) out[name] = ''
  return out
}

function RenderPreview({
  promptId,
  prompt,
  versions,
  source,
  setSource,
}: {
  promptId: string
  prompt: PromptDetailT
  versions: PromptVersion[]
  source: string
  setSource: (s: string) => void
}) {
  const resolveVersion = (s: string): PromptVersion | undefined => {
    const [kind, val] = s.split(':')
    const n = kind === 'label' ? prompt.labels?.[val] : Number(val)
    return versions.find((v) => v.version === n)
  }
  const [varsText, setVarsText] = useState(() => JSON.stringify(defaultVars(resolveVersion(source)), null, 2))
  const [err, setErr] = useState<string | null>(null)
  const [result, setResult] = useState<RenderResponse | null>(null)

  const m = useMutation({
    mutationFn: (body: RenderBody) => api.render(promptId, body),
    onSuccess: (r) => setResult(r),
  })

  const run = () => {
    const parsed = parseJson<Record<string, unknown>>(varsText, 'Variables', { allowEmpty: {} })
    if (!parsed.ok) return setErr(parsed.error)
    if (!parsed.value || typeof parsed.value !== 'object' || Array.isArray(parsed.value)) return setErr('Variables must be a JSON object')
    setErr(null)
    const [kind, val] = source.split(':')
    const body: RenderBody = { variables: parsed.value }
    if (kind === 'label') body.label = val
    else body.version = Number(val)
    m.mutate(body)
  }

  const labelNames = Object.keys(prompt.labels ?? {})

  return (
    <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
      <Card title="Inputs">
        <div className="space-y-4">
          <Field label="Version / label">
            <select
              className="input"
              value={source}
              onChange={(e) => {
                setSource(e.target.value)
                setVarsText(JSON.stringify(defaultVars(resolveVersion(e.target.value)), null, 2))
              }}
            >
              {labelNames.map((l) => (
                <option key={l} value={`label:${l}`}>
                  label: {l} (v{prompt.labels[l]})
                </option>
              ))}
              {versions.map((v) => (
                <option key={v.version} value={`version:${v.version}`}>
                  version {v.version}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Variables (JSON object)">
            <textarea
              className="input font-mono text-xs"
              rows={10}
              value={varsText}
              onChange={(e) => setVarsText(e.target.value)}
              spellCheck={false}
            />
          </Field>
          {err && <InfoAlert>{err}</InfoAlert>}
          <button className="btn btn-primary" onClick={run} disabled={m.isPending}>
            {m.isPending ? <Spinner /> : <Play className="h-4 w-4" />} Render
          </button>
        </div>
      </Card>
      <Card title={result?.version != null ? `Rendered messages (v${result.version})` : 'Rendered messages'}>
        {m.isError ? (
          <ErrorAlert error={m.error} />
        ) : !result ? (
          <EmptyState icon={<Eye className="h-6 w-6" />} title="Nothing rendered yet" description="Fill in variables and click Render." />
        ) : (
          <div className="space-y-3">
            {(result.messages ?? []).map((msg, i) => (
              <div key={i} className="overflow-hidden rounded-md border border-slate-200">
                <div className="border-b border-slate-200 bg-slate-50 px-3 py-1.5">
                  <Badge tone={roleTone(msg.role)}>{msg.role}</Badge>
                </div>
                <pre className="whitespace-pre-wrap break-words p-3 font-mono text-xs leading-relaxed">{msg.content}</pre>
              </div>
            ))}
            <div>
              <div className="label">Params</div>
              <pre className="code">{pretty(result.params ?? {})}</pre>
            </div>
          </div>
        )}
      </Card>
    </div>
  )
}

function HistoryTimeline({ prompt }: { prompt: PromptDetailT }) {
  const history = [...(prompt.history ?? [])].sort((a, b) => (a.at < b.at ? 1 : -1))
  if (!history.length) {
    return (
      <Card>
        <EmptyState icon={<ListClock className="h-6 w-6" />} title="No label changes yet" />
      </Card>
    )
  }
  return (
    <Card title="Label history">
      <ol className="relative ml-2 border-l border-slate-200">
        {history.map((h, i) => (
          <li key={i} className="mb-5 ml-5 last:mb-0">
            <span
              className={cx(
                'absolute -left-[7px] mt-1 h-3 w-3 rounded-full ring-4 ring-white',
                h.label === 'production' ? 'bg-emerald-500' : h.label === 'staging' ? 'bg-amber-500' : 'bg-slate-400',
              )}
            />
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <Badge tone={h.label === 'production' ? 'green' : h.label === 'staging' ? 'amber' : 'gray'}>{h.label}</Badge>
              <span className="font-mono text-slate-700">
                {h.from_version != null ? `v${h.from_version}` : '∅'} → v{h.to_version}
              </span>
              {h.actor && <span className="text-slate-500">by {h.actor}</span>}
            </div>
            <div className="mt-0.5 text-xs text-slate-400">
              <RelTime ts={h.at} />
            </div>
          </li>
        ))}
      </ol>
    </Card>
  )
}

function NewVersionModal({
  open,
  onClose,
  promptId,
  base,
  onCreated,
}: {
  open: boolean
  onClose: () => void
  promptId: string
  base: PromptVersion | undefined
  onCreated: (v: number) => void
}) {
  const qc = useQueryClient()
  const [template, setTemplate] = useState('')
  const [variables, setVariables] = useState('')
  const [params, setParams] = useState('')
  const [notes, setNotes] = useState('')
  const [toStaging, setToStaging] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    if (!open) return
    setTemplate(JSON.stringify(base?.template ?? [{ role: 'user', content: '' }], null, 2))
    setVariables(JSON.stringify(base?.variables ?? [], null, 2))
    setParams(JSON.stringify(base?.params ?? {}, null, 2))
    setNotes('')
    setToStaging(false)
    setErr(null)
  }, [open, base])

  const m = useMutation({
    mutationFn: async (body: NewVersionBody) => {
      const res = await api.createVersion(promptId, body)
      if (toStaging && res?.version != null) await api.promote(promptId, res.version, 'staging')
      return res
    },
    onSuccess: (res) => {
      toast.success(`Created v${res.version}${toStaging ? ' and labelled it staging' : ''}`)
      qc.invalidateQueries({ queryKey: ['prompt', promptId] })
      qc.invalidateQueries({ queryKey: ['prompts'] })
      onCreated(res.version)
      onClose()
    },
  })

  const submit = () => {
    const parsed = parsePromptJson({ template, variables, params })
    if (!parsed.ok) return setErr(parsed.error)
    setErr(null)
    m.mutate({ ...parsed.value, notes: notes.trim() || undefined })
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="xl"
      title={`New version${base ? ` (based on v${base.version})` : ''}`}
      footer={
        <>
          <button className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" onClick={submit} disabled={m.isPending}>
            {m.isPending && <Spinner />} Create version
          </button>
        </>
      }
    >
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <Field label="Template (JSON array of {role, content})" className="md:col-span-2">
          <textarea className="input font-mono text-xs" rows={12} value={template} onChange={(e) => setTemplate(e.target.value)} spellCheck={false} />
        </Field>
        <Field label="Variables (JSON)">
          <textarea className="input font-mono text-xs" rows={6} value={variables} onChange={(e) => setVariables(e.target.value)} spellCheck={false} />
        </Field>
        <Field label="Params (JSON)">
          <textarea className="input font-mono text-xs" rows={6} value={params} onChange={(e) => setParams(e.target.value)} spellCheck={false} />
        </Field>
        <Field label="Notes" className="md:col-span-2" hint="What changed and why">
          <input className="input" value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="e.g. tighten refund policy wording" />
        </Field>
        <label className="flex items-center gap-2 text-sm text-slate-700 md:col-span-2">
          <input type="checkbox" checked={toStaging} onChange={(e) => setToStaging(e.target.checked)} />
          Also label the new version as <Badge tone="amber">staging</Badge>
        </label>
      </div>
      {err && (
        <div className="mt-4">
          <InfoAlert>{err}</InfoAlert>
        </div>
      )}
    </Modal>
  )
}
