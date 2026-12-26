const enIN = 'en-IN'

export function isNum(v: unknown): v is number {
  return typeof v === 'number' && Number.isFinite(v)
}

export type TsInput = string | number | null | undefined

/** Parses backend timestamps: ISO strings (naive = UTC) or epoch seconds/ms. */
export function parseTs(ts: TsInput): Date | null {
  if (ts === null || ts === undefined || ts === '') return null
  if (typeof ts === 'number' || /^\d+(\.\d+)?$/.test(String(ts).trim())) {
    const n = Number(ts)
    if (!Number.isFinite(n) || n <= 0) return null
    return new Date(n < 1e12 ? n * 1000 : n)
  }
  let s = String(ts).trim()
  if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(s)) s = s.replace(' ', 'T') + 'Z'
  const d = new Date(s)
  return Number.isNaN(d.getTime()) ? null : d
}

/** ₹ amount: 2 decimals for >= ₹1, up to 6 decimals for small values. */
export function inr(v: number | null | undefined): string {
  if (!isNum(v)) return '—'
  const abs = Math.abs(v)
  if (abs === 0) return '₹0'
  if (abs >= 1) return '₹' + v.toLocaleString(enIN, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  return '₹' + v.toLocaleString(enIN, { maximumFractionDigits: 6 })
}

/** ₹ amount with a fixed 6 decimals (per-request costs). */
export function inr6(v: number | null | undefined): string {
  if (!isNum(v)) return '—'
  return '₹' + v.toFixed(6)
}

export function num(v: number | null | undefined, maxFrac = 0): string {
  if (!isNum(v)) return '—'
  return v.toLocaleString(enIN, { maximumFractionDigits: maxFrac })
}

export function compact(v: number | null | undefined): string {
  if (!isNum(v)) return '—'
  // Below 1 (small rupee amounts on chart axes) one decimal would print the same label several times.
  const digits = Math.abs(v) < 1 ? { maximumSignificantDigits: 2 } : { maximumFractionDigits: 1 }
  return new Intl.NumberFormat('en', { notation: 'compact', ...digits }).format(v)
}

/** Formats a 0..1 ratio as a percentage. */
export function pct(v: number | null | undefined, digits = 1): string {
  if (!isNum(v)) return '—'
  return (v * 100).toFixed(digits) + '%'
}

export function ms(v: number | null | undefined): string {
  if (!isNum(v)) return '—'
  if (Math.abs(v) >= 10000) return (v / 1000).toFixed(1) + ' s'
  if (Math.abs(v) >= 1000) return (v / 1000).toFixed(2) + ' s'
  if (Math.abs(v) < 10) return v.toFixed(1) + ' ms'
  return Math.round(v) + ' ms'
}

export function absTime(ts: TsInput): string {
  const d = parseTs(ts)
  if (!d) return '—'
  return d.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

export function relTime(ts: TsInput, now = Date.now()): string {
  const d = parseTs(ts)
  if (!d) return '—'
  const diff = Math.round((now - d.getTime()) / 1000)
  const future = diff < 0
  const s = Math.abs(diff)
  let out: string
  if (s < 5) return 'just now'
  if (s < 60) out = `${s}s`
  else if (s < 3600) out = `${Math.floor(s / 60)}m`
  else if (s < 86400) out = `${Math.floor(s / 3600)}h`
  else if (s < 86400 * 30) out = `${Math.floor(s / 86400)}d`
  else if (s < 86400 * 365) out = `${Math.floor(s / (86400 * 30))}mo`
  else out = `${Math.floor(s / (86400 * 365))}y`
  return future ? `in ${out}` : `${out} ago`
}

export function bucketLabel(ts: string, windowHours: number): string {
  const d = parseTs(ts)
  if (!d) return ts
  if (windowHours <= 24) return d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
  if (windowHours <= 72) return d.toLocaleString(undefined, { weekday: 'short', hour: '2-digit', minute: '2-digit' })
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

export function shortId(id: string | null | undefined, len = 8): string {
  if (!id) return '—'
  return id.length > len ? id.slice(0, len) : id
}

export function duration(startTs: TsInput, endTs: TsInput): string {
  const a = parseTs(startTs)
  const b = endTs ? parseTs(endTs) : new Date()
  if (!a || !b) return '—'
  const s = Math.max(0, Math.round((b.getTime() - a.getTime()) / 1000))
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
}

export function pretty(v: unknown): string {
  if (v === undefined) return ''
  if (typeof v === 'string') {
    const t = v.trim()
    if ((t.startsWith('{') && t.endsWith('}')) || (t.startsWith('[') && t.endsWith(']'))) {
      try {
        return JSON.stringify(JSON.parse(t), null, 2)
      } catch {
        return v
      }
    }
    return v
  }
  try {
    return JSON.stringify(v, null, 2)
  } catch {
    return String(v)
  }
}

export function oneLine(v: unknown, max = 120): string {
  let s: string
  if (v === null || v === undefined) s = ''
  else if (typeof v === 'string') s = v
  else {
    try {
      s = JSON.stringify(v)
    } catch {
      s = String(v)
    }
  }
  s = s.replace(/\s+/g, ' ').trim()
  return s.length > max ? s.slice(0, max - 1) + '…' : s
}

/** Parses an optional numeric form field: '' -> null. */
export function parseOptNum(s: string): number | null {
  const t = s.trim()
  if (t === '') return null
  const n = Number(t)
  return Number.isFinite(n) ? n : null
}

export const WINDOW_OPTIONS = [
  { label: '1h', value: 1 },
  { label: '6h', value: 6 },
  { label: '24h', value: 24 },
  { label: '7d', value: 168 },
]
