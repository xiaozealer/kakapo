// The scan can end early on cancellation or a chapter change. A count of
// received lines alone cannot establish that the server verified the snapshot.
import { serverText } from '../../api/shared'

export interface SourceLine {
  id: string | null
  key: string | null
  path: string | null
  url?: string
  text: string
  role: string
  roleId?: string
  cast?: string
  narration?: string
  previousTake?: string
}
export interface Finding {
  code: string
  at_s: number | null
}
export interface Pace {
  unit: 'words' | 'han'
  units: number
  seconds: number
  rate: number
  at_s: number
}
export interface Row {
  revision?: string
  ignored?: boolean
  locked?: boolean
  reused?: boolean
  index: number
  id: string | null
  key: string | null
  path: string | null
  state: 'checked' | 'missing' | 'unavailable'
  issues?: Finding[]
  missing?: string[]
  coverage?: string[]
  heard?: string | null
  confirmation?: { model: string; heard: string } | null
  differences?: { kind?: string; expected: string[]; heard: string[] }[]
  pace?: Pace | null
  complete?: boolean
  closer_voice?: string
}
export interface ChapterReview {
  title: string
  references?: string
  book?: string
  url: string
  lines: SourceLine[]
  advice: (code: string, voice?: string) => string
  select: (i: number, inspect?: boolean) => void
}

export const categories = ['attention', 'wording', 'incomplete', 'clear'] as const
export type Category = (typeof categories)[number]
const variants = new Set(['homophone', 'contraction', 'readings_differ', 'script_laughter'])
export function category(row: Row): Category {
  if (row.complete && row.issues?.length && row.issues.every((i) => variants.has(i.code))) return 'wording'
  if (row.issues?.length) return 'attention'
  return row.state === 'checked' && row.complete ? 'clear' : 'incomplete'
}
export function firstDifference(row: Row) {
  const diff = row.differences?.[0]
  if (!diff || !row.issues?.some((i) => i.code === 'words' || variants.has(i.code))) return
  const text = (words: string[]) =>
    words.length ? words.slice(0, 5).join(' ') + (words.length > 5 ? '…' : '') : '—'
  return text(diff.expected) + ' → ' + text(diff.heard)
}
const important = new Set([
  'silent',
  'nonfinite',
  'saturation',
  'repeated_line',
  'reference_audio',
  'cast',
  'ambiguous_cast',
  'role_voice',
])
export function priority(row: Row) {
  return row.issues?.some((x) => important.has(x.code)) ? 0 : 1
}
export function rank(a: Row, b: Row) {
  return priority(a) - priority(b) || a.index - b.index
}
export class ScanError extends Error {
  constructor(public readonly kind: 'changed' | 'interrupted') {
    super(kind)
  }
}
type Event = Row | { state: 'start'; total: number } | { state: 'changed' | 'complete' | 'stopped' }
export async function consume(
  body: ReadableStream<Uint8Array>,
  lines: SourceLine[],
  receive: (row: Row) => void,
) {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  let buffer = '',
    seen = 0,
    started = false,
    ended = false
  function record(raw: string) {
    const event: Event = JSON.parse(raw)
    if (!started) {
      if (event.state !== 'start' || event.total !== lines.length) throw new ScanError('changed')
      started = true
      return
    }
    if (ended) throw new ScanError('interrupted')
    if (event.state === 'changed') throw new ScanError('changed')
    if (event.state === 'complete' && seen === lines.length) {
      ended = true
      return
    }
    if (!('index' in event) || event.index !== seen || !lines[seen]) throw new ScanError('interrupted')
    const current = lines[seen++]
    if (event.id !== current.id || event.path !== current.path || event.key !== current.key)
      throw new ScanError('changed')
    receive(event)
  }
  try {
    while (true) {
      const { value, done } = await reader.read()
      buffer += decoder.decode(value, { stream: !done })
      const parts = buffer.split('\n')
      buffer = parts.pop()!
      for (const part of parts) if (part) record(part)
      if (done) break
    }
    if (buffer) record(buffer)
    if (!ended) throw new ScanError('interrupted')
  } finally {
    await reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}

export async function scan(
  source: ChapterReview,
  signal: AbortSignal,
  receive: (row: Row) => void,
  changedOnly = false,
) {
  const res = await fetch(source.url, {
    method: 'POST',
    signal,
    cache: 'no-store',
    ...(changedOnly && {
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ changed_only: true }),
    }),
  })
  if (!res.ok) {
    const info = await res.json().catch(() => null)
    if (typeof info?.detail === 'string') throw new Error(serverText(info.detail))
    throw new ScanError('interrupted')
  }
  if (!res.body) throw new ScanError('interrupted')
  await consume(res.body, source.lines, receive)
}
