// Per-session narration targets. Re-filter confirmed lines without replaying
// speech recognition or mixing language units across a bilingual chapter.
import type { Pace, Row } from '../chapters/chapterReview'

export type Targets = Partial<Record<Pace['unit'], number>>

export function measured(entries: { row: Row }[]) {
  const result = []
  for (const unit of ['words', 'han'] as const) {
    let seconds = 0,
      units = 0,
      count = 0
    for (const { row } of entries) {
      const p = row.pace
      if (p?.unit !== unit) continue
      units += p.units
      seconds += p.seconds
      count++
    }
    if (count) result.push({ unit, count, rate: Math.round((60 * units) / seconds) })
  }
  return result
}

export function withPace(row: Row, targets: Targets) {
  if (!row.pace) return row
  const { unit, rate, at_s } = row.pace
  const minimum = targets[unit]
  const issues = (row.issues ?? []).filter((i) => i.code !== 'slow')
  if (minimum && rate < minimum) issues.push({ code: 'slow', at_s })
  return { ...row, issues }
}

export function rateLabel(unit: Pace['unit'], ui: (en: string, zh: string) => string) {
  return unit === 'words' ? ui('words/min', '词/分钟') : ui('Han characters/min', '字/分钟')
}
