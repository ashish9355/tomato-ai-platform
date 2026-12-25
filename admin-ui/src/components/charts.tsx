import type { CSSProperties, ReactElement } from 'react'
import { ResponsiveContainer } from 'recharts'

export const COLORS = {
  tomato: '#e23744',
  slate: '#94a3b8',
  blue: '#3b82f6',
  amber: '#f59e0b',
  green: '#10b981',
  violet: '#8b5cf6',
  sky: '#0ea5e9',
  red: '#ef4444',
}

export const PALETTE = ['#e23744', '#3b82f6', '#10b981', '#f59e0b', '#8b5cf6', '#0ea5e9', '#f97316', '#14b8a6', '#ec4899']

export const tooltipStyle: CSSProperties = {
  borderRadius: 8,
  border: '1px solid #e2e8f0',
  boxShadow: '0 4px 12px rgba(15,23,42,0.08)',
  fontSize: 12,
  padding: '6px 10px',
}

export const axisTick = { fontSize: 11, fill: '#64748b' }

export function ChartBox({ height = 'h-64', children }: { height?: string; children: ReactElement }) {
  return (
    <div className={`${height} w-full`}>
      <ResponsiveContainer width="100%" height="100%">
        {children}
      </ResponsiveContainer>
    </div>
  )
}
