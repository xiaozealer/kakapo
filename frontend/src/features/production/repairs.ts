import { computed, shallowRef, watch } from 'vue'
import { serverText } from '../../api/shared'
import { dirty, targetReviewLine } from '../assistant/scope'
import { localAudio } from '../assistant/protocol'
import type { ChapterReview, Row, SourceLine } from '../chapters/chapterReview'
import { ui } from '../chapters/review'
import { activeReview, findingEntry, narrationTargets, same, setIgnored } from './inbox'
import { previewable, requestText } from './findings'
import { production } from './workspace'

export const maxPreviews = 12
type Identity = Pick<Row, 'index' | 'key' | 'path' | 'revision'>
export interface Candidate extends Identity {
  state: 'ready' | 'manual' | 'unavailable' | 'protected' | 'failed'
  action?: string
  ticket?: string
  url?: string
  reason?: string
  review?: {
    issues?: Row['issues']
    heard?: string
    similarity?: number
    missing?: Record<string, string> | string[]
  }
}
export interface Receipt {
  indices: number[]
  undo: string
}
export interface Selection {
  source: ChapterReview
  rows: Row[]
  targets: ReturnType<typeof narrationTargets>
  resume?: { context: ChapterReview; receipt: Receipt }
}
export const selection = shallowRef<Selection>()
// One session-only receipt. Keep just the approved lines, never audio, the
// chapter's editor closures, unapproved previews or consumed apply tickets.
const latest = shallowRef<{
  url: string
  receipt: Receipt
  lines: { row: Row; before: SourceLine; after: SourceLine }[]
}>()
export const canReopen = computed(() => latest.value?.url === activeReview.value)
watch(
  activeReview,
  () => {
    latest.value = undefined
  },
  { flush: 'sync' },
)

export function rememberRepair(request: Selection, receipt: Receipt, fresh: ChapterReview) {
  const { source, rows } = request
  if (source.url !== fresh.url || fresh.url !== activeReview.value) return
  const lines = rows
    .filter((r) => receipt.indices.includes(r.index))
    .map((row) => ({
      row,
      before: source.lines[row.index],
      after: fresh.lines[row.index],
    }))
  latest.value = { url: fresh.url, lines, receipt }
}
export function reopenRepair() {
  const saved = latest.value
  const context = production.source()
  if (
    !saved ||
    selection.value ||
    !context ||
    context.url !== saved.url ||
    dirty() ||
    document.querySelector('dialog[open]')
  )
    throw changed()
  // The live saved audio is B, even when the preview URL was temporary.
  // The server still checks the full chapter version on explicit Undo.
  const lines = context.lines.slice()
  for (const { row, before, after } of saved.lines) {
    if (!same(lines[row.index], after)) {
      latest.value = undefined
      throw changed()
    }
    lines[row.index] = before
  }
  selection.value = {
    source: { ...context, lines },
    rows: saved.lines.map((l) => l.row),
    targets: narrationTargets(context.url),
    resume: { context, receipt: saved.receipt },
  }
}
const saving = shallowRef<Row>()
export const ignoring = saving
export function changed() {
  return new Error(
    ui(
      'The recording or review changed. Check the saved chapter again.',
      '录音或复听结果已变化，请重新检查已保存的章节。',
    ),
  )
}
function identity({ index, key, path, revision }: Row): Identity {
  return { index, key, path, revision }
}
// Re-read the editor before each request. A repaint may already be queued for
// an edit that is absent from the last Vue snapshot.
export function valid(source: ChapterReview, rows: Row[]) {
  const current = production.source()
  if (!current || current.url !== source.url || current.references !== source.references || dirty())
    return false
  return rows.every((row) => {
    const entry = findingEntry(source.url, row.index, row.key, row.path)
    return entry?.row === row && same(current.lines[row.index], entry.source)
  })
}
async function post<T>(url: string, body: object, signal?: AbortSignal): Promise<T> {
  const result = await fetch(url, {
    method: 'POST',
    signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    cache: 'no-store',
  })
  const data = await result.json().catch(() => null)
  if (!result.ok || !data) {
    if (typeof data?.detail === 'string') throw new Error(serverText(data.detail))
    throw changed()
  }
  return data
}
export async function ignore(row: Row) {
  const source = production.source()
  if (!source || !row.path || !row.revision || row.locked || saving.value || !valid(source, [row]))
    throw changed()
  saving.value = row
  try {
    const response = await post<{ ignored: boolean; revision: string }>(
      source.url.replace(/\/review$/, '/listen'),
      {
        choice: row.ignored ? 'reopen' : 'ignore',
        ...identity(row),
      },
    )
    if (
      response.ignored !== !row.ignored ||
      response.revision !== row.revision ||
      !valid(source, [row]) ||
      !setIgnored(source.url, row, response.ignored)
    )
      throw changed()
  } finally {
    saving.value = undefined
  }
}
export function ask(row: Row) {
  const source = production.source()
  if (!source || !valid(source, [row]) || document.querySelector('dialog[open]')) throw changed()
  source.select(row.index, false)
  if (!targetReviewLine(row.index)) throw changed()
  window.dispatchEvent(new CustomEvent('studio:assistant', { detail: { message: requestText(row) } }))
}
export function preview(rows: Row[]) {
  const source = production.source()
  if (
    selection.value ||
    !source ||
    !rows.length ||
    rows.length > maxPreviews ||
    !rows.every(previewable) ||
    !valid(source, rows) ||
    document.querySelector('dialog[open]')
  )
    throw changed()
  selection.value = { source, rows, targets: narrationTargets(source.url) }
}
export function matches(row: Identity, item: Candidate) {
  return (
    row.index === item.index &&
    row.key === item.key &&
    row.path === item.path &&
    !!row.revision &&
    row.revision === item.revision
  )
}
export function canApply(item: Candidate) {
  return item.state === 'ready' && !!item.url && localAudio(item.url) && !!item.ticket
}
function current({ source, rows, targets }: Selection) {
  return valid(source, rows) && JSON.stringify(narrationTargets(source.url)) === JSON.stringify(targets)
}
export async function prepare(request: Selection, signal: AbortSignal) {
  if (!current(request)) throw changed()
  const response = await post<{ items: Candidate[] }>(
    request.source.url + '/repairs',
    {
      action: 'preview',
      items: request.rows.map(identity),
      narration_targets: request.targets,
    },
    signal,
  )
  if (!current(request) || !Array.isArray(response.items) || response.items.length !== request.rows.length)
    throw changed()
  const tickets = new Set<string>()
  return request.rows.map((row) => {
    const item = response.items.find((result) => matches(row, result))
    if (!item || (item.ticket && tickets.has(item.ticket))) throw changed()
    if (item.ticket) tickets.add(item.ticket)
    return item
  })
}
export async function apply(request: Selection, items: Candidate[]) {
  if (
    !current(request) ||
    !items.length ||
    !items.every((item) => canApply(item) && request.rows.some((row) => matches(row, item)))
  )
    throw changed()
  const result = await post<Receipt>(request.source.url + '/repairs', {
    action: 'apply',
    tickets: items.map((item) => item.ticket),
  })
  latest.value = undefined
  if (
    !result.undo ||
    !sameIndices(
      result.indices,
      items.map((item) => item.index),
    )
  )
    throw changed()
  return result
}
function sameIndices(actual: number[], expected: number[]) {
  return (
    Array.isArray(actual) && actual.length === expected.length && expected.every((i) => actual.includes(i))
  )
}
export async function undo(source: ChapterReview, receipt: Receipt) {
  if (!valid(source, []) || !receipt.undo) throw changed()
  if (latest.value?.receipt.undo === receipt.undo) latest.value = undefined
  const result = await post<{ indices: number[] }>(source.url + '/repairs', {
    action: 'undo',
    undo: receipt.undo,
  })
  if (!sameIndices(result.indices, receipt.indices)) throw changed()
}
