import { expect, test } from 'vitest'
import { waveform } from '../src/components/waveform'

test('short auditions preserve relative gain when using a full-scale display', () => {
  const quiet = new Float32Array([0.25])
  const loud = new Float32Array([0.75])
  expect(waveform(quiet, false)).toContain(' 15V25')
  expect(waveform(loud, false)).toContain(' 5V35')
  expect(waveform(quiet, true)).toEqual(waveform(loud, true))
})

test('a transient and the very last sample each appear once', () => {
  const peaks = new Float32Array(203)
  peaks[2] = 1
  peaks[202] = 0.5
  const path = waveform(peaks, true)
  expect(path.match(/ 0V40/g)).toHaveLength(1)
  expect(path).toMatch(/ 10V30$/)
})

test('missing or invalid measurements do not produce bogus peaks', () => {
  expect(waveform(new Float32Array(0), true)).toBe('')
  const silent = waveform(new Float32Array([0]), true)
  expect(waveform(new Float32Array([NaN, Infinity, -1]), true)).toBe(silent)
  expect(silent).not.toMatch(/NaN|Infinity/)
})
