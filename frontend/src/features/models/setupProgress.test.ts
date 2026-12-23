import { describe, expect, it } from 'vitest'
import { bytes, duration, progressFraction, progressParts, type SetupProgress } from './setupProgress'

const tr = (text: string, vars: Record<string, string | number> = {}) =>
  text.replace(/\{(\w+)\}/g, (_, k: string) => String(vars[k]))

describe('setup progress', () => {
  it('fills a bar only from measured bytes against a total', () => {
    expect(
      progressFraction({ source: 'measured', stage: 'download', completed: 25, total: 100, unit: 'bytes' }),
    ).toBe(0.25)
    expect(progressFraction({ source: 'unknown', stage: 'environment' })).toBeUndefined()
    expect(
      progressFraction({ source: 'unknown', stage: 'download', completed: 5, unit: 'bytes' }),
    ).toBeUndefined()
    expect(progressFraction({ source: 'estimated', stage: 'worker', fraction: 0.5 })).toBeUndefined()
    expect(progressFraction(undefined)).toBeUndefined()
  })

  it('says bytes, rate and time left only where the server measured them', () => {
    const p: SetupProgress = {
      source: 'measured',
      stage: 'download',
      completed: 1.2e9,
      total: 4e9,
      unit: 'bytes',
      bytes_per_second: 25e6,
      estimated_remaining_seconds: 130,
    }
    expect(progressParts(p, tr)).toEqual(['1.20 GB of 4.00 GB', '25 MB/s', 'about 2 min 10 s left'])
    expect(
      progressParts({ source: 'unknown', stage: 'download', completed: 3e6, unit: 'bytes' }, tr),
    ).toEqual(['3.0 MB downloaded'])
    expect(progressParts({ source: 'unknown', stage: 'packages' }, tr)).toEqual([])
  })

  it('formats sizes and durations', () => {
    expect(bytes(512)).toBe('1 KB')
    expect(bytes(42e6)).toBe('42 MB')
    expect(duration(59.6)).toBe('1 min 00 s')
    expect(duration(3725)).toBe('1 h 02 min')
  })
})
