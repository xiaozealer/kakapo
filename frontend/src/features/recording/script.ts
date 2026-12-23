export interface Operation {
  kind: string
  start: number
  end: number
  text?: string
  act?: string
  level?: number
  say?: unknown
  emo?: unknown
}
export type Selection = { p: number; a?: never; b?: never } | { a: number; b: number; p?: never }
export interface Token {
  a: number
  b: number
}

// Offsets in edit requests count Unicode code points, including for mixed Chinese and emoji.
export function pieces(text: string, tokens: Token[], ops: Operation[], sel: Selection | null) {
  const chars = Array.from(text)
  const cuts = new Set([0, chars.length])
  for (const t of tokens) {
    cuts.add(t.a)
    cuts.add(t.b)
  }
  for (const op of ops) {
    cuts.add(op.start)
    cuts.add(op.end)
  }
  const indexed = ops.map((op, k) => ({ ...op, k }))
  const sorted = Array.from(cuts).sort((a, b) => a - b)
  return sorted.map((a, i) => {
    const b = sorted[i + 1]
    const covers = indexed.filter((o) => o.start <= a && o.end >= b)
    const pills = indexed.filter(
      (o) =>
        (o.kind === 'replace' && o.end === a) || (['insert', 'pause'].includes(o.kind) && o.start === a),
    )
    return {
      a,
      b,
      pills,
      covers,
      badges: covers.filter((o) => o.start === a),
      text: b === undefined ? '' : chars.slice(a, b).join(''),
      strike: covers.some((o) => ['replace', 'delete'].includes(o.kind)),
      selected: sel?.a != null && sel.a <= a && b <= sel.b,
      before: chars.slice(Math.max(0, a - 6), a).join(''),
      after: chars.slice(a, a + 6).join(''),
    }
  })
}
