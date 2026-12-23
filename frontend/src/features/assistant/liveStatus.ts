import { stageProgress } from '../../progress'
// What the panel says about a run, derived only from its folded events (activity.ts) or its saved summary.
// Nothing here invents a step, a count or a duration: anything not measured is left out.
import type { Progress, RunState, StepKind, StepState, StepStatus, Summary, SummaryStep } from './activity'

export type Lang = 'en' | 'zh'
const say = (lang: Lang, en: string, zh: string) => (lang === 'zh' ? zh : en)

type Labelled = { kind: StepKind; name: string; label?: string; label_zh?: string }

// 'read_chapter' → 'Read chapter', 'listModels' → 'List models'.
export function humanize(name: string) {
  const words = name
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/[_\-.]+/g, ' ')
    .trim()
    .toLowerCase()
  return words ? words[0].toUpperCase() + words.slice(1) : name
}

function ownLabel(step: Labelled, lang: Lang) {
  return (lang === 'zh' && step.label_zh) || step.label || humanize(step.name)
}

export function stepLabel(step: Labelled, lang: Lang) {
  if (step.kind === 'load') return say(lang, 'Loading ', '正在加载 ') + ownLabel(step, lang)
  if (step.kind === 'model') {
    if (step.name === 'decide') return say(lang, 'Thinking', '思考中')
    if (step.name === 'write') return say(lang, 'Writing', '撰写回复')
  }
  return ownLabel(step, lang)
}

export function statusWord(status: StepStatus, lang: Lang) {
  return {
    running: say(lang, 'In progress', '进行中'),
    ok: say(lang, 'Done', '完成'),
    failed: say(lang, 'Failed', '失败'),
    refused: say(lang, 'Refused', '已拒绝'),
    interrupted: say(lang, 'Interrupted', '已中断'),
    unknown: say(lang, 'Result unknown · check the saved state', '结果未知 · 请检查已保存的内容'),
  }[status]
}

export function attemptText(attempt: number | undefined, lang: Lang) {
  return attempt && attempt > 1 ? say(lang, `Retry · attempt ${attempt}`, `重试 · 第 ${attempt} 次`) : ''
}

const measured = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)

// "14 / 24", or a measured fraction as a percentage. Nothing when neither was measured.
export function progressText(progress: Progress, lang: Lang = 'en') {
  if (progress.work) return stageProgress(progress.work, lang).text
  if (measured(progress.done) && measured(progress.total) && progress.total > 0)
    return `${progress.done} / ${progress.total}`
  if (measured(progress.frac)) return Math.round(Math.min(1, Math.max(0, progress.frac)) * 100) + '%'
  return ''
}

// A determinate fraction, only when one was measured.
export function progressFraction(progress: Progress): number | undefined {
  if (progress.work) return stageProgress(progress.work).value
  if (measured(progress.frac)) return Math.min(1, Math.max(0, progress.frac))
  if (measured(progress.done) && measured(progress.total) && progress.total > 0)
    return Math.min(1, Math.max(0, progress.done / progress.total))
  return undefined
}

// "13 completed · 1 failed · 10 remaining", only from measured counts. `done` includes failed items.
export function countsText(progress: Progress, lang: Lang) {
  const { done, total, failed } = progress
  if (!measured(done) || !measured(total) || total <= 0) return ''
  const bad = measured(failed) ? failed : 0
  const parts = [say(lang, `${done - bad} completed`, `已完成 ${done - bad}`)]
  if (bad > 0) parts.push(say(lang, `${bad} failed`, `失败 ${bad}`))
  parts.push(say(lang, `${Math.max(0, total - done)} remaining`, `剩余 ${Math.max(0, total - done)}`))
  return parts.join(' · ')
}

// Per-row elapsed time: "0.2s", "12s", "1:05".
export function shortSeconds(seconds: number) {
  if (!measured(seconds) || seconds < 0) return ''
  if (seconds < 10) return seconds.toFixed(1) + 's'
  if (seconds < 60) return Math.floor(seconds) + 's'
  const whole = Math.floor(seconds)
  return Math.floor(whole / 60) + ':' + String(whole % 60).padStart(2, '0')
}

function duration(seconds: number, lang: Lang) {
  const whole = Math.max(1, Math.round(seconds))
  const m = Math.floor(whole / 60)
  const s = whole % 60
  if (lang === 'zh') return m ? `${m} 分${s ? ` ${s} 秒` : '钟'}` : `${s} 秒`
  const unit = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`
  return m ? unit(m, 'minute') + (s ? ' ' + unit(s, 'second') : '') : unit(s, 'second')
}

// "Worked for 42 seconds · 12 actions" / "处理了 42 秒 · 12 个操作".
export function summaryLine(summary: Pick<Summary, 'elapsed' | 'actions'>, lang: Lang) {
  const parts = [say(lang, 'Worked for ', '处理了 ') + duration(summary.elapsed, lang)]
  if (summary.actions > 0)
    parts.push(
      lang === 'zh'
        ? `${summary.actions} 个操作`
        : `${summary.actions} action${summary.actions === 1 ? '' : 's'}`,
    )
  return parts.join(' · ')
}

export interface Row {
  id: string
  kind: StepKind
  name: string
  label?: string
  label_zh?: string
  status: StepStatus
  attempt?: number
  cancelable?: boolean
  /** Server time the step started (live rows only). */
  started?: number
  elapsed?: number
  detail?: string
  code?: string
  progress: Progress
  children: Row[]
}

type AnyStep = (StepState | SummaryStep) & {
  step?: string
  id?: string
  started?: number
  cancelable?: boolean
}

function row(step: AnyStep): Row {
  const { done, total, failed, frac, current, stage } = step
  return {
    id: step.step ?? step.id ?? '',
    kind: step.kind,
    name: step.name,
    label: step.label,
    label_zh: step.label_zh,
    status: step.status,
    attempt: step.attempt,
    cancelable: step.cancelable,
    started: step.started,
    elapsed: step.elapsed,
    detail: step.detail,
    code: step.code,
    progress: { done, total, failed, frac, current, stage, work: step.work },
    children: [],
  }
}

// Steps in order, as a tree: a step whose parent is known nests under it.
export function stepRows(steps: AnyStep[]): Row[] {
  const byId = new Map<string, Row>()
  const top: Row[] = []
  for (const step of steps) {
    const entry = row(step)
    byId.set(entry.id, entry)
    const parent = step.parent && byId.get(step.parent)
    if (parent) parent.children.push(entry)
    else top.push(entry)
  }
  return top
}

export function liveRows(state: RunState) {
  return stepRows(state.order.map((id) => state.steps[id]).filter(Boolean))
}

// Rows anyone should see without expanding anything: failures, refusals, interruptions and unverified results.
export function notable(rows: Row[]): Row[] {
  return rows.flatMap((entry) => [
    ...(['failed', 'refused', 'interrupted', 'unknown'].includes(entry.status)
      ? [{ ...entry, children: [] }]
      : []),
    ...notable(entry.children),
  ])
}

export function countRows(rows: Row[]): number {
  return rows.reduce((n, entry) => n + 1 + countRows(entry.children), 0)
}

// The step the run is busy with: the most recently started step still running.
export function activeStep(state: RunState | undefined): StepState | undefined {
  if (!state || state.status !== 'running') return
  for (let i = state.order.length - 1; i >= 0; i--) {
    const step = state.steps[state.order[i]]
    if (step?.status === 'running') return step
  }
}

// The composer's status: the active step (model name while loading, tool label, job progress),
// or today's phase text when no event has arrived.
export function composerStatus(state: RunState | undefined, fallback: string, lang: Lang) {
  const step = activeStep(state)
  if (!step) return fallback
  const progress =
    step.kind === 'job' || step.kind === 'tool' || step.kind === 'subagent' ? progressText(step, lang) : ''
  return stepLabel(step, lang) + (progress ? ' · ' + progress : '')
}

// After Stop: a step that cannot be cancelled finishes first. Say so instead of implying it stopped.
export function finishingStep(state: RunState | undefined) {
  const step = activeStep(state)
  return !!step && step.cancelable === false
}

// The compact record of a run, built from its live state when the server's summary did not arrive.
export function summarize(state: RunState): Summary {
  const steps: SummaryStep[] = []
  let last = state.started
  for (const id of state.order) {
    const step = state.steps[id]
    // A step still running has no outcome yet: the server ends every step before the run ends, so only a
    // log cut short has one, and the summary does not guess how it went.
    if (!step || step.status === 'running') continue
    const { step: _id, started, cancelable: _c, status, ...rest } = step
    steps.push({ ...rest, id, status })
    if (measured(step.elapsed)) last = Math.max(last, started + step.elapsed * 1000)
  }
  const elapsed = state.ended ? (state.ended - state.started) / 1000 : (last - state.started) / 1000
  const actions = steps.filter((s) => ['tool', 'job', 'code', 'subagent'].includes(s.kind)).length
  return { elapsed: Math.max(0, elapsed), actions, steps }
}

export type TimelineItem =
  { type: 'step'; key: string; row: Row } | { type: 'text'; key: string; text: string; streaming: boolean }

// Steps and streamed text in the order they happened. Text that no step followed is the reply being
// written: it is returned as `tail`, shown where the reply will appear. Discarded text never shows.
export function timeline(state: RunState): {
  items: TimelineItem[]
  tail?: Extract<TimelineItem, { type: 'text' }>
} {
  const rows = liveRows(state)
  const topOf = new Map<string, string>()
  const mark = (entry: Row, top: string) => {
    topOf.set(entry.id, top)
    entry.children.forEach((child) => mark(child, top))
  }
  rows.forEach((entry) => mark(entry, entry.id))
  const after = new Map<string | null, Extract<TimelineItem, { type: 'text' }>[]>()
  for (const [id, message] of Object.entries(state.messages)) {
    if (message.status === 'discarded' || !message.text.trim()) continue
    const anchor = (message.after && topOf.get(message.after)) ?? null
    const list = after.get(anchor) ?? []
    list.push({
      type: 'text',
      key: 'm:' + id,
      text: message.text,
      streaming: message.status === 'streaming',
    })
    after.set(anchor, list)
  }
  const items: TimelineItem[] = [...(after.get(null) ?? [])]
  for (const entry of rows) {
    items.push({ type: 'step', key: 's:' + entry.id, row: entry })
    items.push(...(after.get(entry.id) ?? []))
  }
  const end = items.at(-1)
  if (end?.type === 'text') {
    items.pop()
    return { items, tail: end }
  }
  return { items }
}

const plain = (text: string) =>
  text
    .replace(/[*_`#>~]|\[|\]\([^)]*\)/g, '')
    .replace(/\s+/g, ' ')
    .trim()

// Whether streamed text is the reply the card now shows, so the same words never appear twice.
export function sameText(streamed: string, prose: string | undefined) {
  if (!prose) return false
  const a = plain(streamed)
  const b = plain(prose)
  if (!a || !b) return false
  return a === b || (a.length >= 12 && b.includes(a)) || (b.length >= 12 && a.includes(b))
}
