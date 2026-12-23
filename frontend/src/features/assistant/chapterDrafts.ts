// Chapter subagents' drafts (docs/ASSISTANT_MODELS.md, Subagents): one row per draft, approved through the same
// single approval as any card. "Approve all" is only a sequence of those single approvals; the server still takes one
// ticket at a time. Each row keeps its own reply: its preview, measurements, warnings, the receipt's outcome with
// the records it changed, and its own Undo. A failure in one row never stops or hides the others.
import { AssistantError, type Context, type EditSubject, type Reply } from './protocol'

type Lang = 'en' | 'zh'

/** The outcome Studio's receipt decided for an approved action (commits.py), or this row's progress. */
export type Outcome = 'applied' | 'rendered' | 'unknown' | 'refused' | 'failed'
export type RowState = 'running' | 'next' | Outcome | 'undoing' | 'undone'

/** A finished reply's state, from the receipt's explicit outcome only: applied when saved records changed within the
 * approval, rendered when a private preview saved nothing, else unknown. A reply without an outcome is never applied. */
export function outcomeOf(reply: Reply): Outcome {
  return reply.outcome === 'applied' || reply.outcome === 'rendered' ? reply.outcome : 'unknown'
}

export interface ChapterDraft {
  subagent: string
  /** The chapters Studio computed from the card's subjects, and its scope line. Never the subagent's assignment. */
  chapters?: number[]
  scope?: string
  title: string
  detail?: string
  subjects?: EditSubject[]
  /** Where the card's own turn lives (book, chapter, enhance), to listen to its auditions. */
  context?: Pick<Context, 'book' | 'chapter' | 'enhance'>
  /** The approval button's label and its one-use approval. Gone once used; a further approval replaces it. */
  confirm?: string
  token?: string
  turn?: string
  /** Set in the panel: this row's own reply and progress. */
  state?: RowState
  reply?: Reply
  undo?: string
  changed?: EditSubject[]
  note?: string
  heard?: string
}

/** What the panel needs from the server: the same endpoints as any card. */
export interface Transport {
  act(action: 'confirm' | 'undo', token: string): Promise<Reply>
  poll(job: string): Promise<Reply>
  pause(ms: number): Promise<void>
  stopped?(): boolean
}

/** A job's final reply: poll while it runs. */
export async function settle(transport: Transport, reply: Reply): Promise<Reply> {
  while (reply.job && !transport.stopped?.()) {
    await transport.pause(1000)
    reply = await transport.poll(reply.job)
  }
  return reply
}

/** The row's state from its own reply. A further approval (a rendered preview's Apply) stays pending in the row. */
export function replied(row: ChapterDraft, reply: Reply) {
  row.reply = reply
  row.title = reply.title || row.title
  row.token = reply.token
  row.confirm = reply.token ? reply.confirm : undefined
  row.turn = reply.turn ?? row.turn
  row.undo = reply.undo
  row.changed = reply.changed ?? []
  row.note = undefined
  row.heard = undefined
  row.state = reply.token ? 'next' : outcomeOf(reply)
}

/** The user's sentence for a failure: the server's, or the panel's own when Studio could not be reached. */
export type Explain = (error: unknown) => string

/** A failed approval or Undo: the receipt's outcome and changed records from the server, else failed. */
function failed(row: ChapterDraft, error: unknown, explain: Explain, undoing = false) {
  row.token = undefined
  row.confirm = undefined
  const known = error instanceof AssistantError ? error : undefined
  row.note = explain(error)
  row.changed = known?.changed ?? []
  const outcome = known?.outcome ?? 'failed'
  // A failed Undo leaves the action applied, unless it stopped after changing records.
  row.state = undoing && outcome !== 'unknown' ? 'applied' : outcome
}

function waiting(row: ChapterDraft) {
  const position = row.reply?.auditionRequired
  if (position === undefined) return false
  const target = row.reply?.audio?.[position - 1]?.url
  return !target || target !== row.heard
}

/** Whether the row's approval button may be clicked now. A preview that must be heard first waits for it. */
export function canApprove(row: ChapterDraft) {
  return !!row.token && !!row.confirm && row.state !== 'running' && row.state !== 'undoing' && !waiting(row)
}

/** The row played audio: a required audition counts once its take plays. */
export function heard(row: ChapterDraft, url: string) {
  const position = row.reply?.auditionRequired
  if (position && row.reply?.audio?.[position - 1]?.url === url) row.heard = url
}

/** One single approval of one row: exactly what clicking its button sends. */
export async function approveRow(row: ChapterDraft, transport: Transport, explain: Explain) {
  const token = row.token
  if (!token || !canApprove(row)) return
  row.token = undefined // single use, whatever happens next
  row.state = 'running'
  try {
    replied(row, await settle(transport, await transport.act('confirm', token)))
  } catch (error) {
    failed(row, error, explain)
  }
}

/** The row's own Undo. It changes back only what that row's action changed. */
export async function undoRow(row: ChapterDraft, transport: Transport, explain: Explain) {
  const token = row.undo
  if (!token || row.state === 'running' || row.state === 'undoing') return
  row.undo = undefined
  row.state = 'undoing'
  try {
    const reply = await settle(transport, await transport.act('undo', token))
    row.reply = reply
    row.changed = reply.changed ?? []
    row.token = undefined
    row.confirm = undefined
    row.note = undefined
    // An Undo is itself an approved action: undone only when its receipt says it applied.
    row.state = outcomeOf(reply) === 'applied' ? 'undone' : 'unknown'
  } catch (error) {
    failed(row, error, explain, true)
  }
}

/** The rows Approve all starts: each one not yet approved. A row waiting for its preview's Apply is left to its click. */
export function pending(rows: readonly ChapterDraft[]) {
  return rows.filter((row) => !row.state && canApprove(row))
}

/** Approve all: the same single approvals, one at a time, in order. A failed row does not stop the others. */
export async function approveAll(rows: readonly ChapterDraft[], transport: Transport, explain: Explain) {
  for (const row of pending(rows)) {
    if (transport.stopped?.()) return
    await approveRow(row, transport, explain)
  }
}

const STATES: Record<RowState, [string, string]> = {
  running: ['Working', '正在处理'],
  next: ['Waiting for your approval', '等待你的确认'],
  applied: ['Applied', '已应用'],
  rendered: ['Preview only: nothing saved', '仅预览：未保存任何更改'],
  unknown: ['Result unknown: check before continuing', '结果未知：继续前请检查'],
  refused: ['Not applied', '未应用'],
  failed: ['Not finished', '未完成'],
  undoing: ['Undoing', '正在撤销'],
  undone: ['Undone', '已撤销'],
}

export function draftState(draft: ChapterDraft, lang: Lang): string {
  if (!draft.state) return ''
  const label = STATES[draft.state][lang === 'zh' ? 1 : 0]
  return draft.note && ['refused', 'failed', 'unknown'].includes(draft.state)
    ? `${label} · ${draft.note}`
    : label
}

/** The row's heading: Studio's scope line for the card, or the chapters it computed. */
export function draftScope(draft: ChapterDraft, lang: Lang): string {
  if (draft.scope) return draft.scope
  const chapters = draft.chapters ?? []
  if (!chapters.length) return draft.title
  return lang === 'zh'
    ? `第 ${chapters.join('、')} 章`
    : (chapters.length > 1 ? 'Chapters ' : 'Chapter ') + chapters.join(', ')
}
