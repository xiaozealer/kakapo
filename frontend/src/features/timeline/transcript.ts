import { serverText } from '../../api/shared'
import type { Segment } from './layout'

export type Edit = 'remove' | 'restarts' | 'pauses'
type Selection = Record<Edit, string[]>
export type Hint = 'restart' | 'pause' | 'filler' | 'duplicate'
export interface Source {
  base: string
  title: string
  take: string
  audio: string
  reload: () => void
}
export interface Inspection {
  revision: string
  ripple: boolean
  previous?: Selection | null
  segments: (Segment & { id: string })[]
  hints: { segment: string; kind: Hint; seconds?: number }[]
}
interface Cut {
  text: string
  start: number
  end: number
  join_s: number
  attention: boolean
  segments: string[]
  marks: [number, number][]
  kind: 'pause' | 'restart' | 'passage'
}
export interface Preview {
  approval: string
  before_s: number
  after_s: number
  cuts: Cut[]
}

// The server reports Unicode code points. String.slice uses UTF-16 offsets.
export function wording({ text, marks }: Pick<Cut, 'text' | 'marks'>) {
  const chars = Array.from(text)
  const parts: { value: string; mark: boolean }[] = []
  let offset = 0
  for (const [a, b] of marks) {
    if (a > offset) parts.push({ value: chars.slice(offset, a).join(''), mark: false })
    parts.push({ value: chars.slice(a, b).join(''), mark: true })
    offset = b
  }
  if (offset < chars.length) parts.push({ value: chars.slice(offset).join(''), mark: false })
  const terms = [...new Set(parts.filter((p) => p.mark).map((p) => p.value.toLowerCase()))]
  let summary = ''
  if (chars.length > 220) {
    let a = 68,
      b = chars.length - 30
    const splitsWord = (i: number) =>
      /[\p{Script=Latin}\d’'-]/u.test(chars[i - 1]) && /[\p{Script=Latin}\d’'-]/u.test(chars[i])
    while (a < 84 && splitsWord(a)) a++
    while (b > chars.length - 46 && splitsWord(b)) b--
    summary = chars.slice(0, a).join('').trimEnd() + ' … ' + chars.slice(b).join('').trimStart()
  }
  return { parts, summary, terms }
}

export function options({ segments, hints }: Inspection) {
  const byId = new Map<string, Hint[]>()
  for (const h of hints) byId.set(h.segment, [...(byId.get(h.segment) || []), h.kind])
  return segments.map((row, i) => ({
    ...row,
    hints: byId.get(row.id) || [],
    index: i,
    interior: i > 0 && i < segments.length - 1,
  }))
}

export function previousCuts(actions: Selection) {
  const selected = new Map<string, Edit>()
  for (const kind of ['remove', 'restarts', 'pauses'] as const) {
    for (const id of actions[kind]) selected.set(id, kind)
  }
  return selected
}

export function visibleRows(
  rows: ReturnType<typeof options>,
  selected: Map<string, Edit>,
  query: string,
  hints: boolean,
  chosen: boolean,
) {
  const term = query.trim().toLowerCase()
  return rows.filter((r) => {
    if (chosen && !selected.has(r.id)) return false
    if (hints && !r.hints.length) return false
    return !term || r.text.toLowerCase().includes(term) || r.speaker?.toLowerCase().includes(term)
  })
}

export function selection(selected: Map<string, Edit>) {
  const result: Selection = { remove: [], restarts: [], pauses: [] }
  selected.forEach((kind, id) => result[kind].push(id))
  return result
}

export { seconds } from '../../components/audioTime'

export async function request(source: Source, action: string, params: object) {
  const res = await fetch(source.base + action, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ take: source.take, ...params }),
  })
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    throw new Error(serverText(body.detail || res.statusText))
  }
  return res
}
