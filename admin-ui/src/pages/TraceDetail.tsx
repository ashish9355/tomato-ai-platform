import { Link, useNavigate, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, Ban, CircleCheck, CircleX, FlaskConical, Shuffle, SkipForward, Wrench } from 'lucide-react'
import type { ReactNode } from 'react'
import { api } from '../api'
import type { TraceAttempt } from '../api'
import { absTime, inr6, ms, num, pretty } from '../lib/format'
import { CacheBadge, ModelChip, StatusBadge } from '../components/badges'
import { Badge, Card, CopyButton, EmptyState, ErrorAlert, InfoAlert, KV, PageHeader, RelTime, Skeleton, cx } from '../components/ui'

function outcomeKind(o: string | null | undefined): 'ok' | 'skipped' | 'error' | 'other' {
  const s = (o ?? '').toLowerCase()
  if (['ok', 'success', 'succeeded', 'served'].includes(s)) return 'ok'
  if (s.includes('skip') || s.includes('breaker') || s.includes('circuit')) return 'skipped'
  if (s.includes('err') || s.includes('fail') || s.includes('timeout') || s.includes('limit')) return 'error'
  return 'other'
}

const outcomeStyles = {
  ok: { dot: 'bg-emerald-500', ring: 'border-emerald-200 bg-emerald-50', tone: 'green' as const, icon: CircleCheck },
  skipped: { dot: 'bg-amber-400', ring: 'border-amber-200 bg-amber-50', tone: 'amber' as const, icon: SkipForward },
  error: { dot: 'bg-red-500', ring: 'border-red-200 bg-red-50', tone: 'red' as const, icon: CircleX },
  other: { dot: 'bg-slate-400', ring: 'border-slate-200 bg-slate-50', tone: 'gray' as const, icon: CircleCheck },
}

function AttemptsTimeline({ attempts }: { attempts: TraceAttempt[] }) {
  if (!attempts.length) return <EmptyState title="No attempts recorded" description="Served from cache or blocked before routing." />
  return (
    <ol className="space-y-0">
      {attempts.map((a, i) => {
        const kind = outcomeKind(a.outcome)
        const st = outcomeStyles[kind]
        const Icon = st.icon
        const last = i === attempts.length - 1
        return (
          <li key={i} className="relative flex gap-3 pb-4 last:pb-0">
            {!last && <span className="absolute left-[11px] top-6 h-full w-px bg-slate-200" />}
            <span className={cx('relative z-10 mt-0.5 flex h-6 w-6 flex-none items-center justify-center rounded-full text-white', st.dot)}>
              <Icon className="h-3.5 w-3.5" />
            </span>
            <div className={cx('min-w-0 flex-1 rounded-md border px-3 py-2', st.ring)}>
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <span className="text-xs font-semibold text-slate-500">#{i + 1}</span>
                <ModelChip model={a.model} />
                <span className="text-xs text-slate-500">{a.provider}</span>
                <Badge tone={st.tone}>{a.outcome}</Badge>
                {a.kind && <Badge>{a.kind}</Badge>}
                {a.status != null && a.status !== '' && <span className="text-xs text-slate-500">HTTP {a.status}</span>}
                <span className="ml-auto text-xs tabular-nums text-slate-600">{ms(a.ms)}</span>
              </div>
              {a.error && <div className="mt-1 break-words font-mono text-xs text-red-700">{a.error}</div>}
            </div>
          </li>
        )
      })}
    </ol>
  )
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div>
      <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">{title}</h3>
      {children}
    </div>
  )
}

export default function TraceDetail() {
  const { id = '' } = useParams()
  const q = useQuery({ queryKey: ['trace', id], queryFn: () => api.trace(id), enabled: !!id })
  const t = q.data

  if (q.isLoading) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-8 w-96" />
        <Skeleton className="h-48" />
        <Skeleton className="h-64" />
      </div>
    )
  }
  if (q.isError || !t) {
    return (
      <div>
        <BackLink />
        <ErrorAlert error={q.error ?? 'Trace not found'} onRetry={() => q.refetch()} />
      </div>
    )
  }

  const attempts = t.attempts ?? []
  const pii = Object.entries(t.pii_counts ?? {}).filter(([, n]) => n)
  const tags = Array.isArray(t.tags) ? t.tags.join(', ') : t.tags && Object.keys(t.tags).length ? JSON.stringify(t.tags) : null

  return (
    <div>
      <BackLink />
      <PageHeader
        title={
          <span className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-base">{t.request_id}</span>
            <StatusBadge status={t.status} httpStatus={t.http_status} />
            {t.is_shadow && <Badge tone="violet">shadow</Badge>}
            {t.fallback && (
              <Badge tone="amber">
                <Shuffle className="h-3 w-3" /> fallback
              </Badge>
            )}
          </span>
        }
        subtitle={
          <span>
            {absTime(t.ts)} · <RelTime ts={t.ts} />
          </span>
        }
        actions={<CopyButton text={t.request_id} label="Copy id" />}
      />

      {t.chaos && (
        <div className="mb-4">
          <InfoAlert>
            <span className="inline-flex items-center gap-1 font-medium">
              <FlaskConical className="h-4 w-4" /> Chaos injection active:
            </span>{' '}
            <code className="font-mono">{t.chaos}</code>
          </InfoAlert>
        </div>
      )}
      {(t.error_message || t.error_code) && (
        <ErrorAlert className="mb-4" title={`Error${t.error_code ? ` (${t.error_code})` : ''}`} error={t.error_message ?? t.error_code} />
      )}
      {t.blocked_reason && (
        <div className="mb-4 flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          <Ban className="mt-0.5 h-4 w-4" />
          <div>
            <div className="font-medium">Blocked</div>
            <div>{t.blocked_reason}</div>
          </div>
        </div>
      )}

      <Card title="Request">
        <KV
          cols={4}
          items={[
            ['Team', t.team_id ? <Link className="link" to={`/teams/${t.team_id}`}>{t.team_name ?? t.team_id}</Link> : t.team_name],
            ['Route', t.route ? `${t.route}${t.strategy ? ` (${t.strategy})` : ''}` : null],
            ['A/B variant', t.ab_variant],
            ['Prompt', t.prompt_ref],
            ['Requested model', t.requested_model && <span className="font-mono text-xs">{t.requested_model}</span>],
            ['Primary model', t.primary_model && <span className="font-mono text-xs">{t.primary_model}</span>],
            ['Served by', t.model && <span className="font-mono text-xs">{t.model}{t.provider ? ` · ${t.provider}` : ''}</span>],
            ['Attempts', num(t.attempt_count)],
            ['Cache', <CacheBadge key="c" cache={t.cache} similarity={t.cache_similarity} />],
            ['Cache reason', t.cache_reason],
            ['Cached tokens', t.cached_tokens ? num(t.cached_tokens) : null],
            ['Stream', t.stream ? 'yes' : 'no'],
            ['Finish reason', t.finish_reason],
            ['HTTP status', t.http_status],
            ['Tokens in / out', `${num(t.tokens_in)} / ${num(t.tokens_out)}${t.usage_estimated ? ' (estimated)' : ''}`],
            ['Cost', <span key="cost" className="font-mono">{inr6(t.cost_inr)}</span>],
            ['Latency', ms(t.latency_ms)],
            ['Provider time', t.provider_ms != null ? ms(t.provider_ms) : null],
            ['TTFT', t.stream ? ms(t.ttft_ms) : '—'],
            ['Gateway overhead', ms(t.overhead_ms)],
            [
              'Session',
              t.session_id ? (
                <Link className="link font-mono text-xs" to={`/traces?session_id=${encodeURIComponent(t.session_id)}&hours=168`}>
                  {t.session_id}
                </Link>
              ) : null,
            ],
            ['Tags', tags],
            ['Chaos', t.chaos],
          ]}
        />
      </Card>

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Card title="Attempts" subtitle="Routing order, breaker skips and fallbacks">
          <AttemptsTimeline attempts={attempts} />
        </Card>
        <Card title="Guardrails & validation">
          <div className="space-y-5">
            <Section title={`PII redactions (${num(t.pii_total ?? pii.reduce((s, [, n]) => s + n, 0))})`}>
              {pii.length ? (
                <div className="flex flex-wrap gap-1.5">
                  {pii.map(([k, n]) => (
                    <Badge key={k} tone="violet">
                      {k}: {n}
                    </Badge>
                  ))}
                </div>
              ) : (
                <p className="text-sm text-slate-400">None detected</p>
              )}
            </Section>
            <Section title="Structured output">
              {t.schema_status ? (
                <div className="space-y-2">
                  <Badge tone={t.schema_status === 'valid' || t.schema_status === 'ok' ? 'green' : t.schema_status === 'repaired' ? 'amber' : t.schema_status === 'none' ? 'gray' : 'red'}>
                    {t.schema_status}
                  </Badge>
                  {(t.schema_errors ?? []).length > 0 && (
                    <ul className="list-disc space-y-0.5 pl-5 font-mono text-xs text-red-700">
                      {(t.schema_errors ?? []).map((e, i) => (
                        <li key={i}>{typeof e === 'string' ? e : JSON.stringify(e)}</li>
                      ))}
                    </ul>
                  )}
                </div>
              ) : (
                <p className="text-sm text-slate-400">No schema requested</p>
              )}
            </Section>
            {(t.tool_errors ?? []).length > 0 && (
              <Section title="Tool errors">
                <ul className="list-disc space-y-0.5 pl-5 font-mono text-xs text-red-700">
                  {(t.tool_errors ?? []).map((e, i) => (
                    <li key={i}>{typeof e === 'string' ? e : JSON.stringify(e)}</li>
                  ))}
                </ul>
              </Section>
            )}
          </div>
        </Card>
      </div>

      {(t.tool_calls ?? []).length > 0 && (
        <Card className="mt-4" title={`Tool calls (${t.tool_calls?.length})`}>
          <div className="space-y-3">
            {(t.tool_calls ?? []).map((tc, i) => (
              <div key={tc.id ?? i} className="overflow-hidden rounded-md border border-slate-200">
                <div className="flex items-center gap-2 border-b border-slate-200 bg-slate-50 px-3 py-1.5 text-sm">
                  <Wrench className="h-3.5 w-3.5 text-slate-500" />
                  <span className="font-mono font-medium">{tc.name}</span>
                  {tc.id && <span className="font-mono text-[11px] text-slate-400">{tc.id}</span>}
                </div>
                <pre className="whitespace-pre-wrap break-words p-3 font-mono text-xs">{pretty(tc.arguments)}</pre>
              </div>
            ))}
          </div>
        </Card>
      )}

      <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Card title="Input preview" subtitle="After PII redaction">
          {t.input_preview ? <pre className="code max-h-[480px] overflow-auto">{pretty(t.input_preview)}</pre> : <p className="text-sm text-slate-400">Not captured</p>}
        </Card>
        <Card title="Output preview">
          {t.output_preview ? <pre className="code max-h-[480px] overflow-auto">{pretty(t.output_preview)}</pre> : <p className="text-sm text-slate-400">Not captured</p>}
        </Card>
      </div>
    </div>
  )
}

function BackLink() {
  const navigate = useNavigate()
  return (
    <button
      type="button"
      onClick={() => ((window.history.state as { idx?: number } | null)?.idx ? navigate(-1) : navigate('/traces'))}
      className="mb-3 inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-800"
    >
      <ArrowLeft className="h-4 w-4" /> Back
    </button>
  )
}
