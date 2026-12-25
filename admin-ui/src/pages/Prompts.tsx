import { useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { FileText, Plus } from 'lucide-react'
import { api } from '../api'
import type { CreatePromptBody } from '../api'
import { usePrompts, useTeams } from '../lib/queries'
import { parsePromptJson } from '../lib/json'
import { toast } from '../lib/stores'
import { LabelBadges } from '../components/badges'
import { Badge, Card, EmptyState, ErrorAlert, Field, InfoAlert, Modal, PageHeader, RelTime, Spinner, TableSkeleton, TableWrap } from '../components/ui'

const DEFAULT_TEMPLATE = JSON.stringify(
  [
    { role: 'system', content: 'You are a helpful assistant for Tomato customers. Answer concisely.' },
    { role: 'user', content: '{{question}}' },
  ],
  null,
  2,
)
const DEFAULT_VARIABLES = JSON.stringify([{ name: 'question', description: 'The customer question' }], null, 2)
const DEFAULT_PARAMS = JSON.stringify({ temperature: 0.2, max_tokens: 512 }, null, 2)

export default function Prompts() {
  const prompts = usePrompts()
  const teams = useTeams(true)
  const navigate = useNavigate()
  const [creating, setCreating] = useState(false)
  const [q, setQ] = useState('')

  const rows = useMemo(() => {
    const list = [...(prompts.data ?? [])].sort((a, b) => a.name.localeCompare(b.name))
    if (!q) return list
    const s = q.toLowerCase()
    return list.filter((p) => p.name.toLowerCase().includes(s) || (p.description ?? '').toLowerCase().includes(s))
  }, [prompts.data, q])

  const teamName = (id: string | null) => (id ? teams.data?.find((t) => t.id === id)?.name ?? id.slice(0, 8) : null)

  return (
    <div>
      <PageHeader
        icon={<FileText className="h-5 w-5 text-tomato-500" />}
        title="Prompt registry"
        subtitle="Versioned prompt templates with production / staging labels — promotions go live instantly"
        actions={
          <>
            <input className="input w-56" placeholder="Search prompts…" value={q} onChange={(e) => setQ(e.target.value)} />
            <button className="btn btn-primary" onClick={() => setCreating(true)}>
              <Plus className="h-4 w-4" /> New prompt
            </button>
          </>
        }
      />
      {prompts.isError && <ErrorAlert error={prompts.error} onRetry={() => prompts.refetch()} className="mb-4" />}
      <Card bodyClassName="p-0">
        {prompts.isLoading ? (
          <TableSkeleton cols={5} />
        ) : rows.length === 0 ? (
          <EmptyState
            title={q ? 'No prompts match your search' : 'No prompts yet'}
            description="Prompts are referenced by clients as prompt: {name, label}."
            action={
              <button className="btn btn-primary" onClick={() => setCreating(true)}>
                <Plus className="h-4 w-4" /> New prompt
              </button>
            }
          />
        ) : (
          <TableWrap>
            <table className="tbl tbl-hover">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Description</th>
                  <th>Scope</th>
                  <th>Labels</th>
                  <th className="text-right">Latest</th>
                  <th>Created</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((p) => (
                  <tr key={p.id} onClick={() => navigate(`/prompts/${p.id}`)}>
                    <td>
                      <Link className="link" to={`/prompts/${p.id}`} onClick={(e) => e.stopPropagation()}>
                        {p.name}
                      </Link>
                    </td>
                    <td className="max-w-md truncate text-slate-500">{p.description || '—'}</td>
                    <td>{p.team_id ? <Badge tone="blue">{teamName(p.team_id)}</Badge> : <Badge>global</Badge>}</td>
                    <td>
                      <LabelBadges labels={p.labels} />
                    </td>
                    <td className="text-right tabular-nums">v{p.latest_version}</td>
                    <td className="text-xs text-slate-500">
                      <RelTime ts={p.created_at} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </Card>
      <NewPromptModal open={creating} onClose={() => setCreating(false)} />
    </div>
  )
}

function NewPromptModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const teams = useTeams(true)
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [teamId, setTeamId] = useState('')
  const [template, setTemplate] = useState(DEFAULT_TEMPLATE)
  const [variables, setVariables] = useState(DEFAULT_VARIABLES)
  const [params, setParams] = useState(DEFAULT_PARAMS)
  const [notes, setNotes] = useState('Initial version')
  const [err, setErr] = useState<string | null>(null)

  const close = () => {
    setName('')
    setDescription('')
    setTeamId('')
    setTemplate(DEFAULT_TEMPLATE)
    setVariables(DEFAULT_VARIABLES)
    setParams(DEFAULT_PARAMS)
    setNotes('Initial version')
    setErr(null)
    onClose()
  }

  const m = useMutation({
    mutationFn: (body: CreatePromptBody) => api.createPrompt(body),
    onSuccess: (p) => {
      toast.success(`Prompt "${p.name ?? name}" created (v1 → production)`)
      qc.invalidateQueries({ queryKey: ['prompts'] })
      close()
      if (p?.id) navigate(`/prompts/${p.id}`)
    },
  })

  const submit = () => {
    if (!name.trim()) return setErr('Name is required')
    const parsed = parsePromptJson({ template, variables, params })
    if (!parsed.ok) return setErr(parsed.error)
    setErr(null)
    m.mutate({
      name: name.trim(),
      description: description.trim() || undefined,
      team_id: teamId || null,
      template: parsed.value.template,
      variables: parsed.value.variables,
      params: parsed.value.params,
      notes: notes.trim() || undefined,
    })
  }

  return (
    <Modal
      open={open}
      onClose={close}
      size="xl"
      title="New prompt"
      footer={
        <>
          <button className="btn btn-secondary" onClick={close}>
            Cancel
          </button>
          <button className="btn btn-primary" onClick={submit} disabled={m.isPending}>
            {m.isPending && <Spinner />} Create prompt
          </button>
        </>
      }
    >
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <Field label="Name">
          <input className="input" autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="refund-triage" />
        </Field>
        <Field label="Scope">
          <select className="input" value={teamId} onChange={(e) => setTeamId(e.target.value)}>
            <option value="">Global</option>
            {(teams.data ?? []).map((t) => (
              <option key={t.id} value={t.id}>
                Team: {t.name}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Description" className="md:col-span-2">
          <input className="input" value={description} onChange={(e) => setDescription(e.target.value)} />
        </Field>
        <Field label="Template (JSON array of {role, content}; use {{variable}} placeholders)" className="md:col-span-2">
          <textarea className="input font-mono text-xs" rows={10} value={template} onChange={(e) => setTemplate(e.target.value)} spellCheck={false} />
        </Field>
        <Field label="Variables (JSON)">
          <textarea className="input font-mono text-xs" rows={6} value={variables} onChange={(e) => setVariables(e.target.value)} spellCheck={false} />
        </Field>
        <Field label="Params (JSON)">
          <textarea className="input font-mono text-xs" rows={6} value={params} onChange={(e) => setParams(e.target.value)} spellCheck={false} />
        </Field>
        <Field label="Notes" className="md:col-span-2">
          <input className="input" value={notes} onChange={(e) => setNotes(e.target.value)} />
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
