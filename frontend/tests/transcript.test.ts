import { expect, test } from 'vitest'
import {
  options,
  previousCuts,
  seconds,
  selection,
  visibleRows,
  wording,
} from '../src/features/timeline/transcript'

test('preview keeps the full wording and marks code points after emoji', () => {
  const text = '🎙️ No, 15:50. 不。' + '继续'.repeat(120)
  const result = wording({
    text,
    marks: [
      [3, 5],
      [7, 12],
      [14, 15],
    ],
  })
  expect(result.parts.filter((p) => p.mark).map((p) => p.value)).toEqual(['No', '15:50', '不'])
  expect(result.parts.map((p) => p.value).join('')).toEqual(text)
  expect(result.summary).toContain(' … ')
  expect(wording({ text: 'OK', marks: [] }).summary).toBe('')
  const long = 'word '.repeat(70)
  expect(wording({ text: long, marks: [] }).summary).toContain('word … word')
})

const rows = options({
  revision: 'recording',
  ripple: false,
  hints: [
    { segment: 'middle', kind: 'restart' },
    { segment: 'middle', kind: 'pause' },
  ],
  segments: [
    { id: 'first', text: '因为？', speaker: '主持人', start: 0, end: 1 },
    { id: 'middle', text: 'We can, we can do this.', speaker: 'Guest', start: 3, end: 5 },
    { id: 'last', text: '好。', speaker: '主持人', start: 6, end: 7 },
  ],
})
test('search preserves original boundaries, hints and selection across filters', () => {
  const chosen = new Map([['middle', 'restarts' as const]])
  expect(visibleRows(rows, chosen, '主持', false, false).map((r) => r.interior)).toEqual([false, false])
  expect(visibleRows(rows, chosen, '好', false, true)).toHaveLength(0)
  expect(visibleRows(rows, chosen, ' CAN ', true, true)[0]).toMatchObject({
    index: 1,
    interior: true,
    hints: ['restart', 'pause'],
  })
  expect(visibleRows(rows, chosen, 'gUesT', false, false).map((r) => r.id)).toEqual(['middle'])
  expect(chosen.size).toBe(1)
})
test('reusing selections never carries an approval or changes the original', () => {
  const prior = { remove: ['s6', 's7'], pauses: ['s3'], restarts: ['s2'], approval: 'old' }
  const chosen = previousCuts(prior)
  chosen.set('s6', 'pauses')
  expect(selection(chosen)).toEqual({ remove: ['s7'], pauses: ['s6', 's3'], restarts: ['s2'] })
  expect(prior.remove).toEqual(['s6', 's7'])
})
test('long audio uses the same minute timebase across hour boundaries', () => {
  expect(seconds(3599.98)).toEqual('60:00.0')
  expect(seconds(5401.216)).toEqual('90:01.2')
})
