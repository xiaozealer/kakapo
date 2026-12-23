import { expect, test } from 'vitest'
import {
  passageGroups,
  passageList,
  projectRows,
  type Finding,
} from '../src/features/recording/recordingReview'

const clip = {
  id: 'one',
  name: 'Talk',
  kind: 'audio',
  track: 'speech',
  status: 'ok',
  start_s: 5,
  trim: { start_s: 1 },
  takes: ['first', 'second'],
  chosen: 1,
  checks: {
    transcript: {
      take: 'second',
      segments: [
        { start: 6, end: 9, text: 'Please repeat that.' },
        { start: 1, end: 4.2, text: 'Please repeat that.' },
      ],
    },
  },
}

test('only finished, audible recordings are eligible and stale text is invisible', () => {
  const rows = projectRows({
    id: 'proj',
    tracks: [
      { id: 'speech', kind: 'dialogue', solo: true },
      { id: 'room', kind: 'reference' },
      { id: 'effects', kind: 'effects' },
      { id: 'locked', kind: 'dialogue', locked: 'Do not change' },
    ],
    clips: {
      one: clip,
      two: { ...clip, id: 'two', start_s: 1, track: 'room' },
      three: { ...clip, id: 'three', track: 'effects' },
      four: { ...clip, id: 'four', track: 'locked' },
      five: { ...clip, id: 'five', chosen: 0 },
      six: { ...clip, id: 'six', status: 'stale' },
    },
  })
  expect(rows.map((row) => [row.id, row.state])).toEqual([
    ['two', 'muted'],
    ['one', 'waiting'],
    ['four', 'locked'],
    ['five', 'waiting'],
    ['six', 'missing'],
  ])
  expect(rows[1].from).toBe(1)
  expect(rows[1].segments).toEqual(clip.checks.transcript.segments)
  expect(rows[3].segments).toBeUndefined()
})

test('grouping transcript context preserves every distinct audition and repeated sentence', () => {
  const [row] = projectRows({
    id: 'proj',
    tracks: [{ id: 'speech', kind: 'dialogue' }],
    clips: { one: clip },
  })
  const issue = { examples: [1, 2, 3.2, 6.5, 8.1, 10], ends: [1.5, 2.4, 4.1, 7.2, 8.9, 11] } as Finding
  const groups = passageGroups(passageList(row, issue))
  expect(groups.map((group) => group.map((p) => p.index))).toEqual([[0, 1, 2], [3, 4], [5]])
  expect(groups[0][0].text).toEqual('Please repeat that.')
  expect(groups[2][0].text).toBe('')
  expect(groups[0][1].duration).toBeCloseTo(0.4)
  expect(clip.checks.transcript.segments[0].start).toBe(6)
})
