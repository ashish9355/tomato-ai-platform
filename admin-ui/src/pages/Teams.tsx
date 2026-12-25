import { useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Plus, Users } from 'lucide-react'
import { BUDGET_PERIODS, api } from '../api'
import type { BudgetPeriod, CreateTeamBody, CreateTeamResponse } from '../api'
import { useRoutePolicies, useTeams } from '../lib/queries'
import { parseOptNum } from '../lib/format'
import { toast } from '../lib/stores'
import { BudgetCell, TokenCell } from '../components/TeamUsage'
import {
  Badge,
  Card,
  EmptyState,
  ErrorAlert,
  Field,
  KeyReveal,
  Modal,
  PageHeader,
  RelTime,
  Spinner,
  TableSkeleton,
  TableWrap,
  TagInput,
  Toggle,
} from '../components/ui'

export default function Teams() {
  const [showEval, setShowEval] = useState(false)
  const [creating, setCreating] = useState(false)
  const teams = useTeams(showEval)
  const navigate = useNavigate()
  const rows = useMemo(() => [...(teams.data ?? [])].sort((a, b) => a.name.localeCompare(b.name)), [teams.data])

  return (
    <div>
      <PageHeader
        icon={<Users className="h-5 w-5 text-tomato-500" />}
        title="Teams & keys"
        subtitle="Budgets, rate limits, routing defaults and API keys per team"
        actions={
          <>
            <Toggle checked={showEval} onChange={setShowEval} label="Show eval teams" />
            <button className="btn btn-primary" onClick={() => setCreating(true)}>
              <Plus className="h-4 w-4" /> New team
            </button>
          </>
        }
      />
      {teams.isError && <ErrorAlert error={teams.error} onRetry={() => teams.refetch()} className="mb-4" />}
      <Card bodyClassName="p-0">
        {teams.isLoading ? (
          <TableSkeleton cols={7} />
        ) : rows.length === 0 ? (
          <EmptyState
            title="No teams yet"
            description="Create a team to issue API keys and set budgets."
            action={
              <button className="btn btn-primary" onClick={() => setCreating(true)}>
                <Plus className="h-4 w-4" /> New team
              </button>
            }
          />
        ) : (
          <TableWrap>
            <table className="tbl tbl-hover">
              <thead>
                <tr>
                  <th>Team</th>
                  <th>Budget usage</th>
                  <th>Tokens</th>
                  <th>Period</th>
                  <th className="text-right">Keys</th>
                  <th>Default route</th>
                  <th>Cache</th>
                  <th>Created</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((t) => (
                  <tr key={t.id} onClick={() => navigate(`/teams/${t.id}`)}>
                    <td>
                      <Link className="link" to={`/teams/${t.id}`} onClick={(e) => e.stopPropagation()}>
                        {t.name}
                      </Link>
                      {t.is_eval && (
                        <Badge tone="violet" className="ml-2">
                          eval
                        </Badge>
                      )}
                    </td>
                    <td>
                      <BudgetCell team={t} />
                    </td>
                    <td>
                      <TokenCell team={t} />
                    </td>
                    <td className="text-xs text-slate-600">
                      {t.budget_period}
                      {t.usage?.period_id && <div className="text-[11px] text-slate-400">{t.usage.period_id}</div>}
                    </td>
                    <td className="text-right tabular-nums">{t.key_count}</td>
                    <td>{t.default_route ? <Badge tone="blue">{t.default_route}</Badge> : <span className="text-slate-300">—</span>}</td>
                    <td>
                      {t.cache_enabled ? (
                        <Badge tone="green">on · {t.cache_threshold?.toFixed(2)}</Badge>
                      ) : (
                        <Badge>off</Badge>
                      )}
                    </td>
                    <td className="text-xs text-slate-500">
                      <RelTime ts={t.created_at} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </Card>
      <NewTeamModal open={creating} onClose={() => setCreating(false)} />
    </div>
  )
}

function NewTeamModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const routes = useRoutePolicies()
  const [name, setName] = useState('')
  const [budget, setBudget] = useState('')
  const [tokenBudget, setTokenBudget] = useState('')
  const [period, setPeriod] = useState<BudgetPeriod>('monthly')
  const [rpm, setRpm] = useState('60')
  const [topics, setTopics] = useState<string[]>([])
  const [defaultRoute, setDefaultRoute] = useState('')
  const [created, setCreated] = useState<CreateTeamResponse | null>(null)
  const [err, setErr] = useState<string | null>(null)

  const globalRoutes = (routes.data ?? []).filter((r) => !r.team_id)

  const reset = () => {
    setName('')
    setBudget('')
    setTokenBudget('')
    setPeriod('monthly')
    setRpm('60')
    setTopics([])
    setDefaultRoute('')
    setCreated(null)
    setErr(null)
  }

  const close = () => {
    reset()
    onClose()
  }

  const m = useMutation({
    mutationFn: (body: CreateTeamBody) => api.createTeam(body),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: ['teams'] })
      setCreated(res)
      toast.success(`Team "${res.team.name}" created`)
    },
  })

  const submit = () => {
    if (!name.trim()) {
      setErr('Name is required')
      return
    }
    setErr(null)
    const body: CreateTeamBody = {
      name: name.trim(),
      budget_inr: parseOptNum(budget),
      token_budget: parseOptNum(tokenBudget),
      budget_period: period,
      rpm: parseOptNum(rpm),
      blocked_topics: topics,
      default_route: defaultRoute || undefined,
    }
    m.mutate(body)
  }

  if (created) {
    return (
      <Modal
        open={open}
        onClose={close}
        title={`Team "${created.team.name}" created`}
        footer={
          <>
            <button className="btn btn-secondary" onClick={close}>
              Close
            </button>
            <button
              className="btn btn-primary"
              onClick={() => {
                const id = created.team.id
                close()
                navigate(`/teams/${id}`)
              }}
            >
              Open team
            </button>
          </>
        }
      >
        <p className="mb-3 text-sm text-slate-600">
          An initial API key (<code className="font-mono">{created.key?.key_prefix}…</code>) was issued for this team.
        </p>
        <KeyReveal apiKey={created.api_key} />
      </Modal>
    )
  }

  return (
    <Modal
      open={open}
      onClose={close}
      title="New team"
      size="lg"
      footer={
        <>
          <button className="btn btn-secondary" onClick={close}>
            Cancel
          </button>
          <button className="btn btn-primary" onClick={submit} disabled={m.isPending}>
            {m.isPending && <Spinner />} Create team
          </button>
        </>
      }
    >
      <form
        className="grid grid-cols-1 gap-4 sm:grid-cols-2"
        onSubmit={(e) => {
          e.preventDefault()
          submit()
        }}
      >
        <Field label="Name" error={err} className="sm:col-span-2">
          <input className="input" autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. support-bot" />
        </Field>
        <Field label="Budget (₹)" hint="Leave empty for no spend limit">
          <input className="input" type="number" min={0} step="any" value={budget} onChange={(e) => setBudget(e.target.value)} placeholder="5000" />
        </Field>
        <Field label="Token budget" hint="Leave empty for no token limit">
          <input className="input" type="number" min={0} value={tokenBudget} onChange={(e) => setTokenBudget(e.target.value)} placeholder="1000000" />
        </Field>
        <Field label="Budget period">
          <select className="input" value={period} onChange={(e) => setPeriod(e.target.value as BudgetPeriod)}>
            {BUDGET_PERIODS.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Rate limit (RPM)" hint="Applied to the initial API key">
          <input className="input" type="number" min={1} value={rpm} onChange={(e) => setRpm(e.target.value)} />
        </Field>
        <Field label="Default route" className="sm:col-span-2" hint="Policy used when clients send model: &quot;auto&quot;">
          <select className="input" value={defaultRoute} onChange={(e) => setDefaultRoute(e.target.value)}>
            <option value="">Server default (&quot;default&quot;)</option>
            {globalRoutes.map((r) => (
              <option key={r.id} value={r.name}>
                {r.name} ({r.strategy})
              </option>
            ))}
          </select>
        </Field>
        <Field label="Blocked topics" className="sm:col-span-2" hint="Press Enter or comma to add a topic">
          <TagInput value={topics} onChange={setTopics} placeholder="e.g. politics, medical advice" />
        </Field>
        <button type="submit" className="hidden" />
      </form>
    </Modal>
  )
}
