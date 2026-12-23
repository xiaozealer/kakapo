import { test, expect } from 'vitest'
import { stackClips } from './layout'

test('overlaid waveforms use separate lanes and touching clips reuse space without changing DOM order', () => {
  const clips = [
    { left: 3, width: 1 },
    { left: 0, width: 3 },
    { left: 0, width: 4 },
    { left: 1, width: 1 },
  ]
  const { clips: rows, lanes } = stackClips(clips)
  expect(lanes).toBe(3)
  expect(rows.map((c) => c.lane)).toEqual([0, 0, 1, 2])
  expect(rows.map((c) => c.left)).toEqual([3, 0, 0, 1])
  expect(stackClips([]).lanes).toBe(1)
})
