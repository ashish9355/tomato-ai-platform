import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Database, Eye, FlaskConical, Play, Plus } from 'lucide-react'
import { SCORER_TYPES, api } from '../api'
import type { CreateDatasetBody, CreateEvalBody, Dataset, DatasetItemInput, EvalRun, ScorerType } from '../api'
import { useDatasets, useModels, usePrompts } from '../lib/queries'
import { duration, oneLine, pct } from '../lib/format'
import { parseJson } from '../lib/json'
import { toast } from '../lib/stores'
import { EvalStatusBadge, ModelChip } from '../components/badges'
import { ModelCheckboxList } from '../components/ModelPicker'
import {
  Badge,
  Card,
  EmptyState,
  ErrorAlert,
  Field,
  InfoAlert,
  Modal,
  PageHeader,
  ProgressBar,
  RelTime,
  Spinner,
  TableSkeleton,
  TableWrap,
} from '../components/ui'

function scorerLabel(s: Dataset['scorer']): string {
  if (!s) return 'exact'
  if (typeof s === 'string') return s
  return s.field ? `${s.type} (${s.field})` : s.type
}

const isActive = (r: EvalRun) => r.status === 'queued' || r.status === 'running'

export default function Evals() {
  const navigate = useNavigate()
  const datasets = useDatasets()
  const runs = useQuery({
    queryKey: ['evals'],
    queryFn: api.evals,
    refetchInterval: (query) => ((query.state.data ?? []).some(isActive) ? 3000 : false),
  })
  const [newDataset, setNewDataset] = useState(false)
  const [newRun, setNewRun] = useState(false)
  const [viewDataset, setViewDataset] = useState<string | null>(null)

  const runRows = useMemo(() => [...(runs.data ?? [])].sort((a, b) => (a.created_at < b.created_at ? 1 : -1)), [runs.data])
  const anyActive = runRows.some(isActive)

  return (
    <div>
      <PageHeader
        icon={<FlaskConical className="h-5 w-5 text-tomato-500" />}
        title="Evals"
        subtitle="Run datasets against prompt versions × models and compare accuracy, latency and cost"
        actions={
          <>
            <button className="btn btn-secondary" onClick={() => setNewDataset(true)}>
              <Database className="h-4 w-4" /> New dataset
            </button>
            <button className="btn btn-primary" onClick={() => setNewRun(true)}>
              <Play className="h-4 w-4" /> New eval run
            </button>
          </>
        }
      />

      <Card
        title="Runs"
        subtitle={anyActive ? 'Auto-refreshing every 3s while runs are active' : undefined}
        bodyClassName="p-0"
        actions={anyActive ? <Spinner className="text-blue-500" /> : undefined}
      >
        {runs.isError ? (
          <ErrorAlert error={runs.error} onRetry={() => runs.refetch()} className="m-4" />
        ) : runs.isLoading ? (
          <TableSkeleton cols={7} />
        ) : runRows.length === 0 ? (
          <EmptyState
            title="No eval runs yet"
            description="Create a dataset, then start a run comparing prompt versions across models."
            action={
              <button className="btn btn-primary" onClick={() => setNewRun(true)}>
                <Play className="h-4 w-4" /> New eval run
              </button>
            }
          />
        ) : (
          <TableWrap>
            <table className="tbl tbl-hover">
              <thead>
                <tr>
                  <th>Created</th>
                  <th>Dataset</th>
                  <th>Prompt</th>
                  <th>Versions</th>
                  <th>Models</th>
                  <th>Status</th>
                  <th>Progress</th>
                  <th>Best</th>
                  <th>Duration</th>
                </tr>
              </thead>
              <tbody>
                {runRows.map((r) => {
                  const best = r.summary?.best
                  const bestCell = best
                    ? r.summary?.cells?.find((c) => c.prompt_version === best.prompt_version && c.model === best.model)
                    : undefined
                  return (
                    <tr key={r.id} onClick={() => navigate(`/evals/${r.id}`)}>
                      <td className="text-xs text-slate-500">
                        <Link to={`/evals/${r.id}`} className="link" onClick={(e) => e.stopPropagation()}>
                          <RelTime ts={r.created_at} />
                        </Link>
                      </td>
                      <td>{r.dataset_name ?? r.dataset_id.slice(0, 8)}</td>
                      <td>{r.prompt_name ?? r.prompt_id.slice(0, 8)}</td>
                      <td className="text-xs">{(r.versions ?? []).map((v) => `v${v}`).join(', ')}</td>
                      <td className="whitespace-normal">
                        <div className="flex max-w-xs flex-wrap gap-1">
                          {(r.models ?? []).map((m) => (
                            <ModelChip key={m} model={m} />
                          ))}
                        </div>
                      </td>
                      <td>
                        <EvalStatusBadge status={r.status} />
                        {r.error && (
                          <div className="mt-0.5 max-w-[200px] truncate text-[11px] text-red-600" title={r.error}>
                            {r.error}
                          </div>
                        )}
                      </td>
                      <td className="min-w-[140px]">
                        <div className="mb-0.5 text-[11px] tabular-nums text-slate-500">
                          {r.progress ?? 0} / {r.total ?? 0}
                        </div>
                        <ProgressBar value={r.progress ?? 0} max={r.total || 1} tone={r.status === 'failed' ? 'tomato' : r.status === 'done' ? 'green' : 'blue'} />
                      </td>
                      <td className="text-xs">
                        {best ? (
                          <span>
                            v{best.prompt_version} · <span className="font-mono">{best.model}</span>
                            {bestCell && <span className="ml-1 font-medium text-emerald-700">{pct(bestCell.accuracy)}</span>}
                          </span>
                        ) : (
                          <span className="text-slate-300">—</span>
                        )}
                      </td>
                      <td className="text-xs tabular-nums text-slate-500">
                        {r.started_at ? duration(r.started_at, r.finished_at) : '—'}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </TableWrap>
        )}
      </Card>

      <Card title="Datasets" className="mt-6" bodyClassName="p-0">
        {datasets.isError ? (
          <ErrorAlert error={datasets.error} onRetry={() => datasets.refetch()} className="m-4" />
        ) : datasets.isLoading ? (
          <TableSkeleton cols={5} rows={4} />
        ) : (datasets.data ?? []).length === 0 ? (
          <EmptyState
            title="No datasets"
            action={
              <button className="btn btn-secondary" onClick={() => setNewDataset(true)}>
                <Plus className="h-4 w-4" /> New dataset
              </button>
            }
          />
        ) : (
          <TableWrap>
            <table className="tbl">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Description</th>
                  <th>Scorer</th>
                  <th className="text-right">Items</th>
                  <th>Created</th>
                  <th className="text-right">Actions</th>
                </tr>
              </thead>
              <tbody>
                {(datasets.data ?? []).map((d) => (
                  <tr key={d.id}>
                    <td className="font-medium">{d.name}</td>
                    <td className="max-w-md truncate text-slate-500">{d.description || '—'}</td>
                    <td>
                      <Badge tone="violet">{scorerLabel(d.scorer)}</Badge>
                    </td>
                    <td className="text-right tabular-nums">{d.item_count}</td>
                    <td className="text-xs text-slate-500">
                      <RelTime ts={d.created_at} />
                    </td>
                    <td className="text-right">
                      <button className="btn btn-ghost btn-sm" onClick={() => setViewDataset(d.id)}>
                        <Eye className="h-3.5 w-3.5" /> Items
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </Card>

      <NewDatasetModal open={newDataset} onClose={() => setNewDataset(false)} />
      <NewRunModal open={newRun} onClose={() => setNewRun(false)} />
      <DatasetItemsModal id={viewDataset} onClose={() => setViewDataset(null)} />
    </div>
  )
}

const EXAMPLE_ITEMS = JSON.stringify(
  [
    { variables: { question: 'Where is my order #123?' }, expected: 'order_status' },
    { variables: { question: 'I want my money back for a cold pizza' }, expected: 'refund' },
  ],
  null,
  2,
)

function validateItems(v: unknown): string | null {
  if (!Array.isArray(v) || v.length === 0) return 'Items must be a non-empty JSON array'
  for (const [i, it] of v.entries()) {
    if (!it || typeof it !== 'object' || Array.isArray(it)) return `Item #${i + 1} must be an object`
    const o = it as Record<string, unknown>
    if (!o.variables || typeof o.variables !== 'object' || Array.isArray(o.variables))
      return `Item #${i + 1} needs a "variables" object`
    if (!('expected' in o)) return `Item #${i + 1} needs an "expected" value`
  }
  return null
}

function NewDatasetModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const qc = useQueryClient()
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [scorer, setScorer] = useState<ScorerType>('exact')
  const [field, setField] = useState('')
  const [items, setItems] = useState(EXAMPLE_ITEMS)
  const [err, setErr] = useState<string | null>(null)

  const close = () => {
    setName('')
    setDescription('')
    setScorer('exact')
    setField('')
    setItems(EXAMPLE_ITEMS)
    setErr(null)
    onClose()
  }

  const m = useMutation({
    mutationFn: (body: CreateDatasetBody) => api.createDataset(body),
    onSuccess: (d) => {
      toast.success(`Dataset "${d?.name ?? name}" created`)
      qc.invalidateQueries({ queryKey: ['datasets'] })
      close()
    },
  })

  const submit = () => {
    if (!name.trim()) return setErr('Name is required')
    const parsed = parseJson<DatasetItemInput[]>(items, 'Items')
    if (!parsed.ok) return setErr(parsed.error)
    const vErr = validateItems(parsed.value)
    if (vErr) return setErr(vErr)
    setErr(null)
    m.mutate({
      name: name.trim(),
      description: description.trim() || undefined,
      scorer: { type: scorer, ...(field.trim() ? { field: field.trim() } : {}) },
      items: parsed.value,
    })
  }

  return (
    <Modal
      open={open}
      onClose={close}
      size="lg"
      title="New dataset"
      footer={
        <>
          <button className="btn btn-secondary" onClick={close}>
            Cancel
          </button>
          <button className="btn btn-primary" onClick={submit} disabled={m.isPending}>
            {m.isPending && <Spinner />} Create dataset
          </button>
        </>
      }
    >
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <Field label="Name" className="sm:col-span-2">
          <input className="input" autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="intent-classification-v1" />
        </Field>
        <Field label="Description" className="sm:col-span-2">
          <input className="input" value={description} onChange={(e) => setDescription(e.target.value)} />
        </Field>
        <Field label="Scorer">
          <select className="input" value={scorer} onChange={(e) => setScorer(e.target.value as ScorerType)}>
            {SCORER_TYPES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Field (optional)" hint={scorer === 'json_match' ? 'JSON key to compare in the output' : 'Compare a specific output field'}>
          <input className="input" value={field} onChange={(e) => setField(e.target.value)} placeholder={scorer === 'json_match' ? 'intent' : ''} />
        </Field>
        <Field label="Items (JSON array of {variables, expected})" className="sm:col-span-2">
          <textarea className="input font-mono text-xs" rows={12} value={items} onChange={(e) => setItems(e.target.value)} spellCheck={false} />
        </Field>
      </div>
      {err && (
        <div className="mt-4">
          <InfoAlert>{err}</InfoAlert>
        </div>
      )}
    </Modal>
  )
}

function DatasetItemsModal({ id, onClose }: { id: string | null; onClose: () => void }) {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['dataset', id], queryFn: () => api.dataset(id as string), enabled: !!id })
  const [adding, setAdding] = useState('')
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => {
    setAdding('')
    setErr(null)
  }, [id])
  const m = useMutation({
    mutationFn: (items: DatasetItemInput[]) => api.addDatasetItems(id as string, items),
    onSuccess: (r) => {
      toast.success(`Added ${r?.added ?? 0} item(s)`)
      setAdding('')
      qc.invalidateQueries({ queryKey: ['dataset', id] })
      qc.invalidateQueries({ queryKey: ['datasets'] })
    },
  })
  const add = () => {
    const parsed = parseJson<DatasetItemInput[]>(adding, 'Items')
    if (!parsed.ok) return setErr(parsed.error)
    const vErr = validateItems(parsed.value)
    if (vErr) return setErr(vErr)
    setErr(null)
    m.mutate(parsed.value)
  }
  const d = q.data
  return (
    <Modal open={!!id} onClose={onClose} size="xl" title={d ? `Dataset: ${d.name}` : 'Dataset'}>
      {q.isLoading ? (
        <TableSkeleton cols={3} rows={4} />
      ) : q.isError ? (
        <ErrorAlert error={q.error} />
      ) : d ? (
        <div className="space-y-4">
          <div className="flex flex-wrap gap-2 text-sm text-slate-600">
            <Badge tone="violet">{scorerLabel(d.scorer)}</Badge>
            <span>{d.items?.length ?? d.item_count} items</span>
            {d.description && <span>· {d.description}</span>}
          </div>
          <TableWrap className="max-h-80 rounded-md border border-slate-200">
            <table className="tbl">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Variables</th>
                  <th>Expected</th>
                  <th>Tags</th>
                </tr>
              </thead>
              <tbody>
                {(d.items ?? []).map((it, i) => (
                  <tr key={it.id ?? i}>
                    <td className="text-xs text-slate-400">{i + 1}</td>
                    <td className="max-w-md truncate font-mono text-xs" title={JSON.stringify(it.variables)}>
                      {oneLine(it.variables, 140)}
                    </td>
                    <td className="max-w-xs truncate font-mono text-xs" title={JSON.stringify(it.expected)}>
                      {oneLine(it.expected, 80)}
                    </td>
                    <td className="text-xs">{(it.tags ?? []).join(', ') || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
          <Field label="Add items (JSON array of {variables, expected})">
            <textarea
              className="input font-mono text-xs"
              rows={5}
              value={adding}
              onChange={(e) => setAdding(e.target.value)}
              placeholder={'[{"variables": {...}, "expected": "..."}]'}
              spellCheck={false}
            />
          </Field>
          {err && <InfoAlert>{err}</InfoAlert>}
          <button className="btn btn-secondary" disabled={!adding.trim() || m.isPending} onClick={add}>
            {m.isPending ? <Spinner /> : <Plus className="h-4 w-4" />} Add items
          </button>
        </div>
      ) : null}
    </Modal>
  )
}

function NewRunModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const datasets = useDatasets()
  const prompts = usePrompts()
  const models = useModels()
  const [datasetId, setDatasetId] = useState('')
  const [promptId, setPromptId] = useState('')
  const [versions, setVersions] = useState<number[]>([])
  const [selModels, setSelModels] = useState<string[]>([])
  const [err, setErr] = useState<string | null>(null)

  const prompt = useQuery({ queryKey: ['prompt', promptId], queryFn: () => api.prompt(promptId), enabled: open && !!promptId })
  const promptVersions = useMemo(
    () => [...(prompt.data?.versions ?? [])].map((v) => v.version).sort((a, b) => b - a),
    [prompt.data],
  )

  useEffect(() => {
    if (!open) return
    setErr(null)
    if (!datasetId && datasets.data?.length) setDatasetId(datasets.data[0].id)
    if (!promptId && prompts.data?.length) setPromptId(prompts.data[0].id)
  }, [open, datasets.data, prompts.data, datasetId, promptId])

  useEffect(() => {
    if (!prompt.data) return
    const prod = prompt.data.labels?.production
    const latest = promptVersions[0]
    setVersions([...new Set([prod, latest].filter((v): v is number => typeof v === 'number'))].sort((a, b) => a - b))
  }, [prompt.data, promptVersions])

  useEffect(() => {
    if (open && selModels.length === 0 && models.data?.length) {
      setSelModels(models.data.filter((m) => m.enabled).slice(0, 2).map((m) => m.id))
    }
  }, [open, models.data, selModels.length])

  const m = useMutation({
    mutationFn: (body: CreateEvalBody) => api.createEval(body),
    onSuccess: (run) => {
      toast.success('Eval run queued')
      qc.invalidateQueries({ queryKey: ['evals'] })
      onClose()
      if (run?.id) navigate(`/evals/${run.id}`)
    },
  })

  const submit = () => {
    if (!datasetId) return setErr('Choose a dataset')
    if (!promptId) return setErr('Choose a prompt')
    if (!versions.length) return setErr('Select at least one prompt version')
    if (!selModels.length) return setErr('Select at least one model')
    setErr(null)
    m.mutate({ dataset_id: datasetId, prompt_id: promptId, versions: [...versions].sort((a, b) => a - b), models: selModels })
  }

  const ds = datasets.data?.find((d) => d.id === datasetId)
  const totalCalls = (ds?.item_count ?? 0) * versions.length * selModels.length

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="lg"
      title="New eval run"
      footer={
        <>
          <span className="mr-auto self-center text-xs text-slate-500">
            {totalCalls > 0 && `${ds?.item_count} items × ${versions.length} versions × ${selModels.length} models = ${totalCalls} calls`}
          </span>
          <button className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" onClick={submit} disabled={m.isPending}>
            {m.isPending ? <Spinner /> : <Play className="h-4 w-4" />} Start run
          </button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <Field label="Dataset">
            <select className="input" value={datasetId} onChange={(e) => setDatasetId(e.target.value)}>
              {!datasets.data?.length && <option value="">No datasets</option>}
              {(datasets.data ?? []).map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name} ({d.item_count} items)
                </option>
              ))}
            </select>
          </Field>
          <Field label="Prompt">
            <select
              className="input"
              value={promptId}
              onChange={(e) => {
                setPromptId(e.target.value)
                setVersions([])
              }}
            >
              {!prompts.data?.length && <option value="">No prompts</option>}
              {(prompts.data ?? []).map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <Field label="Prompt versions">
          {prompt.isLoading ? (
            <Spinner />
          ) : promptVersions.length === 0 ? (
            <p className="text-sm text-slate-400">Select a prompt</p>
          ) : (
            <div className="flex flex-wrap gap-2">
              {promptVersions.map((v) => {
                const labels = Object.entries(prompt.data?.labels ?? {})
                  .filter(([, n]) => n === v)
                  .map(([l]) => l)
                const checked = versions.includes(v)
                return (
                  <label
                    key={v}
                    className={`flex cursor-pointer items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-sm ${
                      checked ? 'border-tomato-300 bg-tomato-50' : 'border-slate-300 bg-white'
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => setVersions(checked ? versions.filter((x) => x !== v) : [...versions, v])}
                    />
                    v{v}
                    {labels.map((l) => (
                      <Badge key={l} tone={l === 'production' ? 'green' : 'amber'}>
                        {l}
                      </Badge>
                    ))}
                  </label>
                )
              })}
            </div>
          )}
        </Field>
        <Field label="Models">
          <ModelCheckboxList models={models.data ?? []} value={selModels} onChange={setSelModels} showPrices />
        </Field>
        {err && <InfoAlert>{err}</InfoAlert>}
      </div>
    </Modal>
  )
}
