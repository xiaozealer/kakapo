import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { findingTime } from '../src/features/chapters/findingTime'
import { activeReview, type Entry } from '../src/features/production/inbox'
import { syncStrip } from '../src/features/production/workspace'

const url = '/api/books/harbor/chapters/6/review'
const source = { id: 'line', key: 'k', path: 'one.wav', text: 'Listen.', role: 'Narrator' }
const slot = { ...source, n: 1, start_s: 0, dur_s: 59, estimated: false }
const next = { ...slot, n: 2, start_s: 59.76, path: 'two.wav', key: 'b' }
const issue: Entry = {
  kept: false,
  source: next,
  row: {
    ...next,
    state: 'checked',
    index: 1,
    issues: [{ code: 'click', at_s: 0.2 }],
  },
}

vi.mock('../src/stores/studio', () => ({
  useStudio: () => ({ chapter: { rows: [slot, next] } }),
}))
function load(lines = [slot, next], sig = 'current') {
  vi.stubGlobal('AB', { lay: { lines }, sig, open: false })
  syncStrip()
}

beforeEach(() => {
  activeReview.value = url
  vi.stubGlobal('LANG', 'en')
  vi.stubGlobal('abAsk', () => ({ ch: {}, sig: 'current' }))
  vi.stubGlobal('abUrl', () => url)
  for (const name of ['abLive', 'abPj', 'abHasMix']) vi.stubGlobal(name, () => false)
})
afterEach(() => {
  activeReview.value = ''
  vi.unstubAllGlobals()
})

test('one chapter clock per layout, including minute rollover and repeated repaints', () => {
  const ask = vi.fn(() => ({ ch: {}, sig: 'current' }))
  vi.stubGlobal('abAsk', ask)
  load()
  expect(findingTime(issue)).toEqual({ stamp: '1:00.0', label: '1:00.0 in chapter' })
  syncStrip()
  expect(findingTime(issue).stamp).toBe('1:00.0')
  expect(ask).toHaveBeenCalledTimes(1)
  expect(issue.row.issues![0].at_s).toBe(0.2)
})

test('no precise chapter time from older snapshots, mismatched takes or estimated gaps', () => {
  const local = { stamp: '0.2 s', label: '0.2 s into this line' }
  load([slot, next], 'obsolete')
  expect(findingTime(issue)).toEqual(local)
  load([{ ...slot, estimated: true }, next])
  expect(findingTime(issue)).toEqual(local)
  load([slot, { ...next, path: 'stale.wav' }])
  expect(findingTime(issue)).toEqual(local)
  load([slot, { ...next, start_s: Number.NaN }])
  expect(findingTime(issue)).toEqual(local)
  load()
  activeReview.value = '/api/books/harbor/chapters/7/review'
  expect(findingTime(issue)).toEqual(local)
  vi.stubGlobal('LANG', 'zh')
  expect(findingTime(issue).label).toBe('句内 0.2 秒')
})

test('individual inspector links use their own local offsets and reject stale row identity', () => {
  load()
  expect(findingTime(issue, 1.1).label).toBe('1:00.9 in chapter')
  expect(findingTime({ ...issue, row: { ...issue.row, path: 'another.wav' } }, 1.1).label).toBe(
    '1.1 s into this line',
  )
  expect(findingTime({ ...issue, row: { ...issue.row, key: 'older' } }, 1.1).label).toBe(
    '1.1 s into this line',
  )
  expect(
    findingTime({ ...issue, row: { ...issue.row, issues: [{ code: 'homophone', at_s: null }] } }).label,
  ).toBe('Line starts at 0:59.8 in chapter')
})
