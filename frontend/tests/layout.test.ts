import { expect, test } from 'vitest'
import { pieces } from '../src/features/recording/script'
import { captions, ruler } from '../src/features/timeline/layout'
test('caption positions follow trims, gaps, and zoom', () => {
  const cues = [
    { start: 0, end: 2, text: 'A' },
    { start: 3, end: 4, text: 'B' },
  ]
  expect(captions(cues, 1, 3, 40, 3.5)).toEqual([
    { ...cues[0], active: false, left: 1, width: 78 },
    { ...cues[1], active: true, left: 81, width: 38 },
  ])
  expect(ruler(1, 800)).toHaveLength(11)
})
test('stacked edits use Unicode positions and preserve insertion boundaries', () => {
  const parts = pieces(
    'a🌲山谷',
    [{ a: 0, b: 4 }],
    [
      { kind: 'rate', start: 0, end: 4 },
      { kind: 'replace', start: 1, end: 2, text: '树' },
      { kind: 'pause', start: 2, end: 2 },
    ],
    { a: 1, b: 2 },
  )
  expect(parts.map((x) => x.text)).toEqual(['a', '🌲', '山谷', ''])
  expect(parts[1].covers).toHaveLength(2)
  expect(parts[1].strike && parts[1].selected).toBe(true)
  expect(parts[2].pills.map((p) => p.kind)).toEqual(['replace', 'pause'])
})
