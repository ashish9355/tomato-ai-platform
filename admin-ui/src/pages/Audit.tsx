import { Fragment, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronDown, ChevronRight, Logs } from 'lucide-react'
import { api } from '../api'
import { oneLine, pretty } from '../lib/format'
import { Badge, Card, EmptyState, ErrorAlert, PageHeader, RelTime, TableSkeleton, TableWrap } from '../components/ui'
import type { Tone } from '../components/ui'

function actionTone(action: string): Tone {
  const a = action.toLowerCase()
  if (a.includes('delete') || a.includes('revoke') || a.includes('purge')) return 'red'
  if (a.includes('create') || a.includes('add')) return 'green'
  if (a.includes('promote')) return 'violet'
  if (a.includes('breaker')) return 'amber'
  return 'blue'
}

export default function Audit() {
  const [limit, setLimit] = useState(100)
  const [filter, setFilter] = useState('')
  const [open, setOpen] = useState<string | number | null>(null)
  const q = useQuery({ queryKey: ['audit', limit], queryFn: () => api.audit(limit), refetchInterval: 30_000 })

  const rows = useMemo(() => {
    const list = q.data ?? []
    if (!filter) return list
    const s = filter.toLowerCase()
    return list.filter((r) =>
      [r.actor, r.action, r.target, typeof r.details === 'string' ? r.details : JSON.stringify(r.details)]
        .filter(Boolean)
        .some((x) => String(x).toLowerCase().includes(s)),
    )
  }, [q.data, filter])

  return (
    <div>
      <PageHeader
        icon={<Logs className="h-5 w-5 text-tomato-500" />}
        title="Audit log"
        subtitle="Every admin change made through the control plane"
        actions={
          <>
            <input className="input w-56" placeholder="Filter…" value={filter} onChange={(e) => setFilter(e.target.value)} />
            <select className="input w-auto" value={limit} onChange={(e) => setLimit(Number(e.target.value))} aria-label="Limit">
              {[50, 100, 250, 500].map((n) => (
                <option key={n} value={n}>
                  last {n}
                </option>
              ))}
            </select>
          </>
        }
      />
      {q.isError && <ErrorAlert error={q.error} onRetry={() => q.refetch()} className="mb-4" />}
      <Card bodyClassName="p-0">
        {q.isLoading ? (
          <TableSkeleton cols={5} />
        ) : rows.length === 0 ? (
          <EmptyState title="No audit entries" />
        ) : (
          <TableWrap>
            <table className="tbl">
              <thead>
                <tr>
                  <th />
                  <th>When</th>
                  <th>Actor</th>
                  <th>Action</th>
                  <th>Target</th>
                  <th>Details</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => {
                  const isOpen = open === r.id
                  const hasDetails = r.details != null && !(typeof r.details === 'object' && Object.keys(r.details as object).length === 0)
                  return (
                    <Fragment key={r.id}>
                      <tr className={hasDetails ? 'cursor-pointer hover:bg-slate-50' : ''} onClick={() => hasDetails && setOpen(isOpen ? null : r.id)}>
                        <td className="w-6 text-slate-400">
                          {hasDetails ? isOpen ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" /> : null}
                        </td>
                        <td className="text-xs text-slate-500">
                          <RelTime ts={r.at} />
                        </td>
                        <td>{r.actor ?? <span className="text-slate-300">—</span>}</td>
                        <td>
                          <Badge tone={actionTone(r.action)}>{r.action}</Badge>
                        </td>
                        <td className="max-w-[260px] truncate font-mono text-xs" title={r.target ?? ''}>
                          {r.target ?? '—'}
                        </td>
                        <td className="max-w-[420px] truncate font-mono text-xs text-slate-500">{hasDetails ? oneLine(r.details, 120) : '—'}</td>
                      </tr>
                      {isOpen && (
                        <tr className="bg-slate-50/60">
                          <td />
                          <td colSpan={5} className="whitespace-normal">
                            <pre className="code my-2 max-h-80 overflow-auto">{pretty(r.details)}</pre>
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
