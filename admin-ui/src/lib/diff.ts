// Minimal LCS-based line diff with side-by-side row alignment.

export type DiffOp =
  | { type: 'equal'; a: string; b: string; aNo: number; bNo: number }
  | { type: 'delete'; a: string; aNo: number }
  | { type: 'insert'; b: string; bNo: number }

export function diffLines(aText: string, bText: string): DiffOp[] {
  const a = aText.split('\n')
  const b = bText.split('\n')
  const n = a.length
  const m = b.length
  // lcs[i][j] = LCS length of a[i..] and b[j..]
  const lcs: Uint32Array[] = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1))
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      lcs[i][j] = a[i] === b[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1])
    }
  }
  const ops: DiffOp[] = []
  let i = 0
  let j = 0
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      ops.push({ type: 'equal', a: a[i], b: b[j], aNo: i + 1, bNo: j + 1 })
      i++
      j++
    } else if (lcs[i + 1][j] >= lcs[i][j + 1]) {
      ops.push({ type: 'delete', a: a[i], aNo: i + 1 })
      i++
    } else {
      ops.push({ type: 'insert', b: b[j], bNo: j + 1 })
      j++
    }
  }
  while (i < n) {
    ops.push({ type: 'delete', a: a[i], aNo: i + 1 })
    i++
  }
  while (j < m) {
    ops.push({ type: 'insert', b: b[j], bNo: j + 1 })
    j++
  }
  return ops
}

export interface SideCell {
  text: string
  no: number
  kind: 'equal' | 'delete' | 'insert'
}

export interface SideRow {
  left: SideCell | null
  right: SideCell | null
}

/** Pairs consecutive delete/insert runs so changed lines sit next to each other. */
export function sideBySide(ops: DiffOp[]): SideRow[] {
  const rows: SideRow[] = []
  let k = 0
  while (k < ops.length) {
    const op = ops[k]
    if (op.type === 'equal') {
      rows.push({
        left: { text: op.a, no: op.aNo, kind: 'equal' },
        right: { text: op.b, no: op.bNo, kind: 'equal' },
      })
      k++
      continue
    }
    const dels: SideCell[] = []
    const ins: SideCell[] = []
    while (k < ops.length && ops[k].type !== 'equal') {
      const o = ops[k]
      if (o.type === 'delete') dels.push({ text: o.a, no: o.aNo, kind: 'delete' })
      else if (o.type === 'insert') ins.push({ text: o.b, no: o.bNo, kind: 'insert' })
      k++
    }
    const len = Math.max(dels.length, ins.length)
    for (let x = 0; x < len; x++) rows.push({ left: dels[x] ?? null, right: ins[x] ?? null })
  }
  return rows
}

export function diffStats(ops: DiffOp[]): { added: number; removed: number } {
  let added = 0
  let removed = 0
  for (const o of ops) {
    if (o.type === 'insert') added++
    else if (o.type === 'delete') removed++
  }
  return { added, removed }
}
