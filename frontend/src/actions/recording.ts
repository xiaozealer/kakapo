import { guardCurrent, localGuard, type Command } from '../api/commands'
import type { Context } from '../features/assistant/protocol'
import { canChangeLine } from './book'

declare function edStagePhrase(i: number, text: string, op: object, current: () => boolean): Promise<void>
declare function abBook(): { book: { id: string }; chapter: { n: number } } | null
declare function edIsOpen(): boolean
declare function lines(): {
  id?: string
  key?: string
  text: string
  res?: { edit?: unknown; path?: string }
}[]

function phrase(value: unknown, text: string) {
  if (!value || typeof value !== 'object') return
  const { kind, start, end, desc, text: words, factor, semitones } = value as Record<string, unknown>
  if (
    typeof start !== 'number' ||
    typeof end !== 'number' ||
    !Number.isSafeInteger(start) ||
    !Number.isSafeInteger(end) ||
    start < 0 ||
    end <= start ||
    end > Array.from(text).length
  )
    return
  const range = { kind, start, end }
  if (kind === 'emotion' && typeof desc === 'string' && desc.length > 0 && Array.from(desc).length <= 120)
    return { ...range, desc }
  if (
    kind === 'replace' &&
    typeof words === 'string' &&
    words.length > 0 &&
    Array.from(words).length <= 500
  )
    return { ...range, text: words }
  if (kind === 'rate' && typeof factor === 'number' && factor >= 0.55 && factor <= 1.95)
    return { ...range, factor }
  if (kind === 'pitch' && typeof semitones === 'number' && [5, 7, 9].includes(Math.abs(semitones)))
    return { ...range, semitones }
  if (kind === 'delete') return range
}

export function recordingCommands(ctx: Context, menu: Map<string, Command>) {
  if (
    !ctx.book ||
    !ctx.chapter ||
    ctx.project ||
    !ctx.line ||
    ctx.workspace !== 'script' ||
    ctx.direct ||
    ctx.dirty
  )
    return
  const i = ctx.line - 1
  const ui = (en: string, zh: string) => (ctx.lang === 'zh' ? zh : en)
  menu.set('line_phrase_handoff', {
    title: ui('Edit phrase', '编辑短语'),
    proposalOnly: true,
    run: () => {},
    forProposal(reply) {
      if (
        reply.action !== 'edit_line_phrase' ||
        !reply.commandArgs ||
        typeof reply.commandArgs !== 'object' ||
        !canChangeLine(i) ||
        edIsOpen()
      )
        return
      const { line, lineId, takeKey, text, edit } = reply.commandArgs as Record<string, unknown>
      const chapter = abBook()
      const row = lines()[i]
      if (!row) return
      const guard = localGuard(row, 'script.take', row.id, row.key, row.res?.path)
      if (
        !chapter ||
        chapter.book.id !== ctx.book ||
        chapter.chapter.n !== ctx.chapter ||
        !row.res?.path ||
        row.res.edit ||
        line !== ctx.line ||
        text !== row.text ||
        (row.id ?? null) !== lineId ||
        (row.key ?? null) !== takeKey
      )
        return
      const path = row.res.path
      const current = () =>
        abBook() === chapter &&
        canChangeLine(i) &&
        lines()[i] === row &&
        (row.id ?? null) === lineId &&
        (row.key ?? null) === takeKey &&
        row.res?.path === path &&
        guardCurrent(row, 'script.take', guard, row.id, row.key, path)
      const op = phrase(edit, row.text)
      if (!op) return
      return {
        guard,
        title: ui(`Review phrase on line ${line}`, `核对第 ${line} 行短语编辑`),
        run: () => edStagePhrase(i, text, op, current),
      }
    },
  })
}
