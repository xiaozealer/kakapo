// Session-only evidence. Keep no audio, user text or assessments in browser storage.
// A scan is published atomically after the server verifies the last snapshot.
import { computed, shallowRef } from 'vue'
import { type ChapterReview, type Row, type SourceLine, category, rank } from '../chapters/chapterReview'
import { withPace, type Targets } from './pace'
import { previewable } from './findings'

export interface Entry {
  source: SourceLine
  row: Row
  kept: boolean
}
interface Report {
  title: string
  references?: string
  targets: Targets
  entries: Entry[]
  complete: boolean
}
export interface ClipIssue {
  id: string
  title: string
  detail: string
}
interface TakeResult extends Pick<Row, 'revision' | 'ignored' | 'locked'> {
  review?: { evidence?: { pace?: Row['pace'] } }
  heard?: string
  confirmation?: Row['confirmation']
  differences?: Row['differences']
  closer_voice?: string
  issues: Row['issues']
  checked: string[]
  missing: Record<string, string>
}
declare function chapterReviewSource(): ChapterReview | undefined

export const reports = shallowRef(new Map<string, Report>())
export const activeReview = shallowRef('')
// A session changes on report replacement, even when a fresh scan has identical findings.
// Send only a local ordinal to the action catalog. No transcript or file handles leave this store.
const versions = new WeakMap<Report, number>()
let nextVersion = 0
export function sessionVersion(book: string, chapter: number) {
  const url = activeReview.value
  if (url !== `/api/books/${book}/chapters/${chapter}/review`) return
  const report = reports.value.get(url)
  if (!report) return
  if (!versions.has(report)) versions.set(report, ++nextVersion)
  return versions.get(report)
}

export function editReport(url: string, change: () => void) {
  const previous = reports.value.get(url)
  if (!previous || url !== activeReview.value) return
  change()
  const updated = reports.value.get(url)
  if (previous === updated) return
  return () => {
    const s = chapterReviewSource()
    if (
      !s ||
      s.url !== url ||
      url !== activeReview.value ||
      reports.value.get(url) !== updated ||
      s.references !== previous.references ||
      !previous.entries.every((e) => same(s.lines[e.row.index], e.source))
    )
      return false
    reports.value = replace(reports.value, url, previous)
    return true
  }
}
export const rowFlags = computed(() => {
  const items = reports.value.get(activeReview.value)?.entries || []
  return new Map(
    items.filter((e) => !e.kept && !e.row.ignored && e.row.issues?.length).map((e) => [e.row.index, e]),
  )
})
export const recordings = shallowRef(new Map<string, { title: string; issues: ClipIssue[] }>())
const maxReports = 20
function replace<T>(map: Map<string, T>, id: string, value: T) {
  const copy = new Map(map)
  copy.delete(id)
  copy.set(id, value)
  if (copy.size > maxReports) copy.delete(copy.keys().next().value!)
  return copy
}
export function recordProject(id: string, title: string, issues: ClipIssue[]) {
  recordings.value = replace(recordings.value, id, { title, issues })
}
export function pending(report: Report) {
  return report.entries.filter((e) => !e.kept && !e.row.ignored && category(e.row) === 'attention')
}
const counts = computed(() => {
  const result = new Map<string, number>()
  for (const [url, report] of reports.value) result.set(url, pending(report).length)
  for (const [id, report] of recordings.value) result.set(id, report.issues.length)
  return result
})
export const unresolved = computed(() => [...counts.value.values()].reduce((n, value) => n + value, 0))
export function attention(id: string, chapter?: number) {
  const book = id === 'own' ? '000000000000' : encodeURIComponent(id)
  return counts.value.get(chapter == null ? id : `/api/books/${book}/chapters/${chapter}/review`) ?? 0
}

export function same(a?: SourceLine, b?: SourceLine) {
  return (
    !!a &&
    !!b &&
    a.id === b.id &&
    a.path === b.path &&
    a.key === b.key &&
    a.cast === b.cast &&
    a.text === b.text &&
    a.narration === b.narration &&
    a.previousTake === b.previousTake &&
    (a.roleId ?? a.role) === (b.roleId ?? b.role)
  )
}
// A check mark requests a preview, never approves an alternative. Preserve
// pending work after an unrelated Ignore or partial Apply, but don't transfer a
// selection to a new recording, cue, voice assignment, target or finding.
export function retainedPicks(picks: Row[], previous?: Report, next?: Report): Row[] {
  if (
    !previous ||
    !next ||
    previous.references !== next.references ||
    previous.targets.words !== next.targets.words ||
    previous.targets.han !== next.targets.han
  )
    return []
  return picks.flatMap((pick) => {
    const old = previous.entries.find((e) => e.row === pick)
    const current = next.entries.find((e) => e.row.index === pick.index)
    if (
      !old ||
      !current ||
      current.kept ||
      !previewable(current.row) ||
      !same(old.source, current.source) ||
      current.row.revision !== pick.revision ||
      JSON.stringify(current.row.issues) !== JSON.stringify(pick.issues)
    )
      return []
    return [current.row]
  })
}
function title(s: ChapterReview) {
  return [s.book, s.title].filter(Boolean).join(' · ')
}
export function publish(s: ChapterReview, rows: Row[]) {
  const targets = reports.value.get(s.url)?.targets ?? {}
  const entries = [...rows]
    .sort(rank)
    .map((row) => ({ source: s.lines[row.index], row: withPace(row, targets), kept: false }))
  reports.value = replace(reports.value, s.url, {
    title: title(s),
    references: s.references,
    targets,
    entries,
    complete: true,
  })
}
// A line check can propose a correction only for this chapter's explicit
// minimums. A cleared field and the timeline's playback speed are not goals.
export function narrationTargets(url: string): Targets | undefined {
  const settings = reports.value.get(url)?.targets
  if (!settings) return
  const targets: Targets = {}
  for (const unit of ['words', 'han'] as const) {
    const value = settings[unit]
    if (value !== undefined && Number.isFinite(value) && value > 0) targets[unit] = value
  }
  return Object.keys(targets).length ? targets : undefined
}
export function changeGoal(url: string, unit: keyof Targets, value?: number) {
  const report = reports.value.get(url)
  if (!report || report.targets[unit] === value) return
  const targets = { ...report.targets, [unit]: value }
  const entries = report.entries.map((e) => {
    if (e.row.pace?.unit !== unit) return e
    const row = withPace(e.row, targets)
    // A decision about a click cannot dismiss a new finding about pace.
    const slow = (r: Row) => r.issues?.some((i) => i.code === 'slow')
    return { ...e, row, kept: e.kept && !!row.issues?.length && (!slow(row) || !!slow(e.row)) }
  })
  reports.value = replace(reports.value, url, { ...report, entries, targets })
}
export function reconcile(s: ChapterReview) {
  const report = reports.value.get(s.url)
  if (!report) return
  // A cast comparison depends on other lines, even if this take didn't move.
  const entries =
    report.references === s.references
      ? report.entries
          .filter((e) => same(e.source, s.lines[e.row.index]))
          .map((e) => {
            const line = s.lines[e.row.index]
            return line.role === e.source.role ? e : { ...e, source: line }
          })
      : []
  if (
    entries.length !== report.entries.length ||
    entries.some((e, i) => e !== report.entries[i]) ||
    report.references !== s.references ||
    report.title !== title(s) ||
    (report.complete && entries.length !== s.lines.length)
  ) {
    reports.value = replace(reports.value, s.url, {
      ...report,
      references: s.references,
      title: title(s),
      entries,
      complete: report.complete && entries.length === s.lines.length,
    })
  }
}
export function finding(url: string, index: number, key: string | null, path: string | null) {
  return findingEntry(url, index, key, path)?.row
}
export function findingEntry(url: string, index: number, key: string | null, path: string | null) {
  return reports.value
    .get(url)
    ?.entries.find((e) => e.row.index === index && e.source.key === key && e.source.path === path)
}
export function reviewed(url: string, index: number, key: string | null, path: string, result: TakeResult) {
  const s = chapterReviewSource()
  const source = s?.lines[index]
  if (!s || s.url !== url || !source || source.key !== key || source.path !== path) return
  reconcile(s)
  const previous = reports.value.get(url)
  const targets = previous?.targets ?? {}
  const missing = Object.keys(result.missing ?? {})
  const row: Row = withPace(
    {
      index,
      key,
      path,
      id: source.id,
      state: 'checked',
      revision: result.revision,
      ignored: result.ignored,
      locked: result.locked,
      issues: result.issues,
      heard: result.heard,
      confirmation: result.confirmation,
      differences: result.differences?.slice(0, 4),
      pace: result.review?.evidence?.pace,
      closer_voice: result.closer_voice,
      missing,
      coverage: result.checked,
      complete: !missing.length && ['speaker', 'transcript'].every((name) => result.checked.includes(name)),
    },
    targets,
  )
  const entries =
    previous?.entries.filter((e) => e.row.index !== index && same(e.source, s.lines[e.row.index])) ?? []
  entries.push({ source, row, kept: false })
  entries.sort((a, b) => rank(a.row, b.row))
  reports.value = replace(reports.value, url, {
    title: title(s),
    references: s.references,
    targets,
    entries,
    complete: entries.length === s.lines.length,
  })
  return row
}
export function resolved(url: string, index: number, key: string | null, path: string, keep: boolean) {
  const report = reports.value.get(url)
  if (!report) return
  const entry = report.entries.find(
    (e) => e.row.index === index && e.source.key === key && e.source.path === path,
  )
  if (!entry) return
  const entries = keep
    ? report.entries.map((e) => (e === entry ? { ...e, kept: true } : e))
    : report.entries.filter((e) => e !== entry)
  reports.value = replace(reports.value, url, { ...report, entries, complete: keep && report.complete })
}
export function reopen(url: string, row: Row) {
  const report = reports.value.get(url)
  if (!report || !report.entries.some((e) => e.row === row && e.kept)) return
  const entries = report.entries.map((e) => (e.row === row ? { ...e, kept: false } : e))
  reports.value = replace(reports.value, url, { ...report, entries })
}
// A late ignore response must never hide evidence from a newer check or another take.
export function setIgnored(url: string, row: Row, ignored: boolean) {
  const report = reports.value.get(url)
  if (!report || !row.revision || !report.entries.some((e) => e.row === row)) return false
  const entries = report.entries.map((e) =>
    e.row === row ? { ...e, kept: false, row: { ...row, ignored } } : e,
  )
  reports.value = replace(reports.value, url, { ...report, entries })
  return true
}
export function forget(url: string) {
  const remaining = new Map(reports.value)
  remaining.delete(url)
  reports.value = remaining
}
