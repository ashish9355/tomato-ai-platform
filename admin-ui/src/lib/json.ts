import type { PromptMessage, PromptParams, PromptVariable } from '../api'

export type JsonResult<T> = { ok: true; value: T } | { ok: false; error: string }

export function parseJson<T = unknown>(text: string, label: string, opts: { allowEmpty?: T } = {}): JsonResult<T> {
  const t = text.trim()
  if (!t) {
    if ('allowEmpty' in opts) return { ok: true, value: opts.allowEmpty as T }
    return { ok: false, error: `${label} is required` }
  }
  try {
    return { ok: true, value: JSON.parse(t) as T }
  } catch (e) {
    return { ok: false, error: `${label}: invalid JSON (${e instanceof Error ? e.message : String(e)})` }
  }
}

export function validateTemplate(v: unknown): string | null {
  if (!Array.isArray(v) || v.length === 0) return 'Template must be a non-empty JSON array of {role, content} messages'
  for (const [i, m] of v.entries()) {
    if (!m || typeof m !== 'object') return `Template message #${i + 1} must be an object`
    const msg = m as Record<string, unknown>
    if (typeof msg.role !== 'string' || !msg.role) return `Template message #${i + 1} needs a "role" string`
    if (typeof msg.content !== 'string') return `Template message #${i + 1} needs a "content" string`
  }
  return null
}

export function validateVariables(v: unknown): string | null {
  if (!Array.isArray(v)) return 'Variables must be a JSON array of {name, description?, default?}'
  for (const [i, x] of v.entries()) {
    if (!x || typeof x !== 'object' || typeof (x as Record<string, unknown>).name !== 'string')
      return `Variable #${i + 1} needs a "name" string`
  }
  return null
}

export function validateParams(v: unknown): string | null {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return 'Params must be a JSON object'
  return null
}

export interface PromptJsonInput {
  template: string
  variables: string
  params: string
}

export type PromptJsonParsed = { template: PromptMessage[]; variables: PromptVariable[]; params: PromptParams }

export function parsePromptJson(input: PromptJsonInput): JsonResult<PromptJsonParsed> {
  const tpl = parseJson<PromptMessage[]>(input.template, 'Template')
  if (!tpl.ok) return tpl
  const tErr = validateTemplate(tpl.value)
  if (tErr) return { ok: false, error: tErr }
  const vars = parseJson<PromptVariable[]>(input.variables, 'Variables', { allowEmpty: [] })
  if (!vars.ok) return vars
  const vErr = validateVariables(vars.value)
  if (vErr) return { ok: false, error: vErr }
  const params = parseJson<PromptParams>(input.params, 'Params', { allowEmpty: {} })
  if (!params.ok) return params
  const pErr = validateParams(params.value)
  if (pErr) return { ok: false, error: pErr }
  return { ok: true, value: { template: tpl.value, variables: vars.value, params: params.value } }
}

/** Finds {{var}} placeholders in a template. */
export function extractPlaceholders(messages: PromptMessage[]): string[] {
  const found = new Set<string>()
  for (const m of messages) {
    for (const match of String(m.content ?? '').matchAll(/\{\{\s*([\w.-]+)\s*\}\}/g)) found.add(match[1])
  }
  return [...found]
}

/** Variables may be declared as plain strings or {name, description?, default?} objects. */
export function normalizeVariables(vars: unknown): PromptVariable[] {
  if (!Array.isArray(vars)) return []
  return vars
    .map((v) => (typeof v === 'string' ? { name: v } : v && typeof v === 'object' ? (v as PromptVariable) : null))
    .filter((v): v is PromptVariable => !!v && typeof v.name === 'string')
}
