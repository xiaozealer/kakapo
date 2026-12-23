import { afterEach, expect, test, vi } from 'vitest'
import {
  category,
  firstDifference,
  type ChapterReview,
  type Row,
} from '../src/features/chapters/chapterReview'
import {
  activeReview,
  attention,
  changeGoal,
  findingEntry,
  forget,
  publish,
  reconcile,
  recordings,
  recordProject,
  reopen,
  reports,
  retainedPicks,
  resolved,
  reviewed,
  rowFlags,
  same,
  unresolved,
} from '../src/features/production/inbox'
import { previewable } from '../src/features/production/findings'
import { pronunciationTerm } from '../src/features/chapters/memory'
import { measured, withPace } from '../src/features/production/pace'

const url = '/api/books/000000000000/chapters/3/review'
const script = ['The boat came back alone.', 'May closed the door and turned.', '她悄悄地走了。']
const source: ChapterReview = {
  url,
  title: 'Pier',
  references: 'Ann / May',
  advice: (c) => c,
  select: () => {},
  lines: script.map((text, i) => ({
    text,
    id: 'l' + i,
    key: 'k' + i,
    path: i + '.wav',
    role: 'Narrator',
    roleId: 'NARRATOR',
    cast: 'Ann',
  })),
}
const rows = source.lines.map(({ id, key, path }, index): Row => ({
  index,
  id,
  key,
  path,
  state: 'checked',
  complete: true,
  issues: [],
  pace: {
    unit: index === 2 ? 'han' : 'words',
    rate: [100, 180, 180][index],
    units: index ? 6 : 5,
    seconds: index ? 2 : 3,
    at_s: 0.2,
  },
}))
const get = (i: number) => findingEntry(url, i, 'k' + i, i + '.wav')!
afterEach(() => {
  reports.value = new Map()
  recordings.value = new Map()
  activeReview.value = ''
  vi.unstubAllGlobals()
})
test('use duration-weighted rates and only flag the requested unit, even after rechecking', () => {
  activeReview.value = url
  publish(source, rows)
  expect(measured(reports.value.get(url)!.entries)).toEqual([
    { unit: 'words', rate: 132, count: 2 },
    { unit: 'han', rate: 180, count: 1 },
  ])
  changeGoal(url, 'words', 180)
  expect(get(0).row.issues).toEqual([{ code: 'slow', at_s: 0.2 }])
  expect([...rowFlags.value.keys()]).toEqual([0])
  expect(attention('own', 3)).toBe(1)
  expect(attention('own', 2)).toBe(0)
  changeGoal(url, 'han', 200)
  publish(source, rows)
  expect(unresolved.value).toBe(2)
  changeGoal(url, 'words')
  expect([...rowFlags.value.keys()]).toEqual([2])
  expect(withPace({ ...rows[1], pace: null }, { words: 250 }).issues).toEqual([])
  expect(rows[0].issues).toEqual([])
})
test('Keep is reversible and specific to the finding and current take', () => {
  publish(source, [{ ...rows[0], issues: [{ code: 'click', at_s: 1 }] }])
  resolved(url, 0, 'k0', 'old.wav', true)
  expect(unresolved.value).toBe(1)
  resolved(url, 0, 'k0', '0.wav', true)
  expect(unresolved.value).toBe(0)
  const previous = get(0).row
  changeGoal(url, 'words', 120)
  expect(get(0).row.issues?.map((i) => i.code)).toEqual(['click', 'slow'])
  expect(unresolved.value).toBe(1)
  resolved(url, 0, 'k0', '0.wav', true)
  reopen(url, previous)
  expect(unresolved.value).toBe(0)
  reopen(url, get(0).row)
  expect(unresolved.value).toBe(1)
  resolved(url, 0, 'k0', '0.wav', false)
  expect(get(0)).toBeUndefined()
  expect(reports.value.get(url)?.complete).toBe(false)
})
test('localizing a speaker keeps evidence, changing a cast reference withdraws it', () => {
  publish(source, rows)
  const chinese = { ...source, title: '码头', lines: source.lines.map((l) => ({ ...l, role: '旁白' })) }
  reconcile(chinese)
  expect(get(1).source.role).toBe('旁白')
  expect(reports.value.get(url)?.complete).toBe(true)
  for (const key of ['roleId', 'text', 'cast', 'key', 'path', 'id']) {
    const line = source.lines[0]
    expect(same(line, { ...line, [key]: 'updated' })).toBe(false)
  }
  reconcile({ ...chinese, lines: [{ ...chinese.lines[0], cast: 'Ming' }, ...chinese.lines.slice(1)] })
  expect(get(0)).toBeUndefined()
  expect(get(2).row.index).toBe(2)
  reconcile({ ...source, references: 'Ann / Leo' })
  expect(reports.value.get(url)?.entries).toEqual([])
})
test('a changed or removed narration cue invalidates the dialogue check, including a clean result', () => {
  const dialogue = { ...source.lines[1], roleId: 'May', role: 'May' }
  const narrated = (narration?: string) => ({
    ...source,
    lines: [source.lines[0], { ...dialogue, narration }, source.lines[2]],
  })
  publish(narrated('May said.'), rows)
  reconcile(narrated('May whispered.'))
  expect(get(1)).toBeUndefined()
  expect(get(2)).toBeDefined()
  expect(reports.value.get(url)?.complete).toBe(false)
  const issue = { ...rows[1], issues: [{ code: 'script_whisper', at_s: 0.9 }] }
  publish(narrated('May whispered.'), [rows[0], issue, rows[2]])
  expect(attention('own', 3)).toBe(1)
  reconcile(narrated())
  expect(attention('own', 3)).toBe(0)
  expect(get(1)).toBeUndefined()
})
test('an optional second reading is visible without displacing a real defect', () => {
  const readings = {
    ...rows[1],
    issues: [{ code: 'readings_differ', at_s: 0.4 }],
    differences: [{ expected: ['迹'], heard: ['记'] }],
  }
  expect(category(readings)).toBe('wording')
  expect(firstDifference(readings)).toBe('迹 → 记')
  const laugh = {
    ...readings,
    issues: [{ code: 'script_laughter', at_s: 0.1 }],
    differences: [{ expected: [], heard: ['呵', '呵'] }],
  }
  expect(category(laugh)).toBe('wording')
  expect(firstDifference(laugh)).toBe('— → 呵 呵')
  expect(category({ ...laugh, issues: [...laugh.issues, { code: 'words', at_s: 0.5 }] })).toBe('attention')
  const repeat = { ...readings, issues: [...readings.issues, { code: 'repeated_line', at_s: 0.5 }] }
  expect(category(repeat)).toBe('attention')
  expect(category({ ...readings, complete: false })).toBe('attention')
  expect(firstDifference({ ...readings, issues: [{ code: 'voice', at_s: null }] })).toBeUndefined()
  expect(firstDifference({ ...readings, differences: [{ expected: ['no'], heard: [] }] })).toBe('no → —')
  publish(source, [rows[0], repeat, rows[2]])
  expect(reports.value.get(url)?.entries[0].row.index).toBe(1)
})
test('individual reviews protect newer takes and the inbox forgets cleared or expired sessions', () => {
  vi.stubGlobal('chapterReviewSource', () => source)
  const result = { issues: [], checked: ['transcript'], missing: {} }
  expect(reviewed(url, 0, 'old', '0.wav', result)).toBeUndefined()
  const row = reviewed(url, 0, 'k0', '0.wav', result)
  expect(category(row!)).toBe('incomplete')
  expect(reports.value.get(url)?.complete).toBe(false)
  forget(url)
  expect(reports.value.size).toBe(0)
  for (let n = 0; n < 21; n++) recordProject('r' + n, 'Test', [{ id: 'a', title: 'A', detail: 'Click' }])
  expect(attention('r0')).toBe(0)
  expect(attention('r20')).toBe(1)
  expect(unresolved.value).toBe(20)
})

test('a partial edit can retain preview requests only for unchanged open findings', () => {
  const entries = rows.map((row) => ({
    ...row,
    revision: 'r' + row.index,
    issues: [{ code: 'words', at_s: 0.8 }],
  }))
  publish(source, entries)
  const first = reports.value.get(url)!
  const picks = first.entries.map((e) => e.row)
  publish(
    source,
    entries.map((row, i) => (i === 0 ? { ...row, locked: true } : { ...row, reused: true })),
  )
  const updated = reports.value.get(url)!
  const pending = retainedPicks(picks, first, updated)
  expect(pending).toEqual([get(1).row, get(2).row])
  expect(pending[0]).toBe(get(1).row)
  for (const change of [
    { ignored: true },
    { revision: 'changed' },
    { issues: [{ code: 'voice', at_s: 0.8 }] },
  ]) {
    publish(
      source,
      entries.map((r) => ({ ...r, ...change })),
    )
    expect(retainedPicks(picks, first, reports.value.get(url))).toEqual([])
  }
  expect(retainedPicks(picks, first, { ...updated, references: 'other' })).toEqual([])
  expect(retainedPicks(picks, first, { ...updated, targets: { words: 110 } })).toEqual([])
  expect(
    retainedPicks(picks, first, {
      ...updated,
      entries: updated.entries.map((e) => ({ ...e, source: { ...e.source, previousTake: 'new' } })),
    }),
  ).toEqual([])
})

test('pronunciation suggestions use the written form, never the recognizer guess', () => {
  const term = (text: string, ...expected: string[]) =>
    pronunciationTerm(text, [{ expected, heard: ['mistaken'] }])
  expect(term('Call O’Neill later.', "o'neill")).toEqual('O’Neill')
  expect(term('The boat to Port Said.', 'port', 'said')).toEqual('Port Said')
  expect(term('我们路过重庆时停了一晚。', '重', '庆')).toEqual('重庆')
  expect(term('Reread the sentence.', 'read')).toEqual('')
  expect(term('Do not add a term.', 'added')).toEqual('')
  expect(term('No term.')).toEqual('')
  expect(term('a'.repeat(65), 'a'.repeat(65))).toEqual('')
  expect(
    pronunciationTerm('North west.', [
      { expected: ['north'], heard: [] },
      { expected: ['west'], heard: [] },
    ]),
  ).toEqual('')
})

test('the manual path stays available for pronunciation and possible flattened peaks', () => {
  const row = { ...rows[0], revision: 'r', issues: [{ code: 'words', at_s: 0 }] }
  const changed = { kind: 'replace', expected: ['boat'], heard: ['goat'] }
  expect(previewable({ ...row, differences: [changed] })).toBe(false)
  expect(previewable({ ...row, differences: [{ ...changed, kind: 'delete', heard: [] }] })).toBe(true)
  expect(previewable({ ...row, differences: Array(4).fill(changed) })).toBe(true)
  expect(previewable({ ...row, issues: [{ code: 'hidden_clipping', at_s: 0.9 }] })).toBe(false)
})
