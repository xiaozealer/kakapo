import { describe, expect, it } from 'vitest'
import { initialPassage, passage, type SceneLine } from '../src/features/production/sceneCopy'

function chapter(n: number, seconds = 2): SceneLine[] {
  return Array.from({ length: n }, (_, i) => ({
    id: 'l' + i,
    text: 'Line ' + i,
    speaker: i % 2 ? 'Nora' : 'NARRATOR',
    seconds,
    gap_s: 0.25,
  }))
}

describe('selecting recorded dialogue', () => {
  it('excludes the leading gap, includes every later pause and counts distinct speakers', () => {
    const lines = chapter(5)
    lines[1].gap_s = 10
    expect(passage(lines, 1, 3)).toEqual({ count: 3, duration: 6.5, speakers: 2 })
    expect(passage(lines, 3, 3)).toEqual({ count: 1, duration: 2, speakers: 1 })
    expect(initialPassage(lines, 2)).toEqual([0, 4])
  })
  it('respects inclusive count and time bounds, even with a long recording', () => {
    const lines = chapter(42)
    expect(initialPassage(lines, 5)).toEqual([5, 36])
    expect(passage(lines, 5, 36).count).toBe(32)
    for (const [start, end] of [
      [-1, 0],
      [20, 19],
      [1, 33],
      [39, 42],
      [2.5, 4],
    ]) {
      expect(passage(lines, start, end).error).toBe('count')
    }
    lines[0].seconds = 87.75
    expect(initialPassage(lines, -1)).toEqual([0, 1])
    expect(passage(lines, 0, 1).duration).toEqual(90)
    expect(passage(lines, 0, 2).error).toBe('duration')
    lines[0].seconds = 1.99
    expect(passage(lines, 0, 0).error).toBe('duration')
  })
  it('stops at incomplete speech without silently skipping a line', () => {
    const lines = chapter(7)
    lines[3].seconds = null
    expect(initialPassage(lines, 1)).toEqual([1, 2])
    expect(initialPassage(lines, 3)).toEqual([3, 3])
    expect(initialPassage(lines, 4)).toEqual([4, 6])
    expect(passage(lines, 2, 6).error).toBe('audio')
    lines[2].gap_s = Number.NaN
    expect(passage(lines, 0, 2).error).toBe('duration')
    expect(passage([], 0, 0).error).toBe('count')
  })
})
