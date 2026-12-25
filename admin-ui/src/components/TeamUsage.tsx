import type { Team } from '../api'
import { compact, inr } from '../lib/format'
import { ProgressBar } from './ui'

export function BudgetCell({ team }: { team: Team }) {
  const spent = team.usage?.spent_inr ?? 0
  const budget = team.usage?.budget_inr ?? team.budget_inr
  if (budget == null || budget <= 0) {
    return (
      <div className="text-xs text-slate-500">
        <span className="font-medium text-slate-700">{inr(spent)}</span> spent · no ₹ budget
      </div>
    )
  }
  const ratio = spent / budget
  return (
    <div className="min-w-[180px]">
      <div className="mb-1 flex justify-between gap-2 text-xs">
        <span className="font-medium tabular-nums text-slate-700">
          {inr(spent)} <span className="font-normal text-slate-400">/ {inr(budget)}</span>
        </span>
        <span className={ratio >= 0.9 ? 'font-medium text-red-600' : 'text-slate-500'}>{Math.round(ratio * 100)}%</span>
      </div>
      <ProgressBar value={spent} max={budget} />
    </div>
  )
}

export function TokenCell({ team }: { team: Team }) {
  const used = team.usage?.tokens ?? 0
  const budget = team.usage?.token_budget ?? team.token_budget
  if (budget == null || budget <= 0) return <span className="text-xs text-slate-500">{compact(used)} tokens</span>
  return (
    <div className="min-w-[120px]">
      <div className="mb-1 text-xs tabular-nums text-slate-600">
        {compact(used)} / {compact(budget)}
      </div>
      <ProgressBar value={used} max={budget} tone="auto" />
    </div>
  )
}
