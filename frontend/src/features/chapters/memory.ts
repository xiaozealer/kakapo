import type { Row } from './chapterReview'

// Suggest only one unambiguous term from the script. The recognizer's alternative
// can be wrong, and the listener still supplies the actual pronunciation.
export function pronunciationTerm(text: string, differences: Row['differences']) {
  const words = differences?.length === 1 && differences[0].expected
  if (!words || !words.length) return ''
  const han = words.every((word) => /^[\u3400-\u9fff]+$/.test(word))
  const term = words.join(han ? '' : ' ')
  if (!term || term.length > 64) return ''
  const normalize = (s: string) => s.toLowerCase().replaceAll('’', "'")
  const start = normalize(text).indexOf(normalize(term))
  const end = start + term.length
  if (start < 0 || normalize(text.slice(start, end)) !== normalize(term)) return ''
  if (!han && /[\p{L}\p{M}\p{N}'’]/u.test(text.slice(start - 1, start) + text.slice(end, end + 1)))
    return ''
  return text.slice(start, end)
}

export type Kind = 'performance' | 'character' | 'arc' | 'relationship' | 'pronunciation' | 'transition'

interface Slot {
  speaker: string
  kind: Kind
  subject?: string
}
export interface Note extends Slot {
  chapter: number
  note: string
  voice?: string
  after?: number
}

export interface MemorySource {
  pronunciation?: string
  speaker: string
  book: string
  data: {
    chapter: number
    cast: Record<string, string[]>
    notes: Note[]
    context: string
    comparisons: {
      decisive: number
      ties: number
      neither: number
      lines: number
      reasons: Record<string, number>
    } | null
    undo?: Slot & { ticket: string }
  }
  save: (edit: (Slot & { note: string; stop?: boolean }) | { undo: string }) => Promise<void>
}

// The newest row wins. An explicit stop has empty text but still masks an earlier note.
export function revisions(notes: Note[], kind: Kind, subject: string) {
  const key = subject.trim().replace(/\s+/g, ' ').toLowerCase()
  return notes.filter((r) => r.kind === kind && (r.subject || '').toLowerCase() === key)
}
