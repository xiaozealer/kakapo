import { expect, test } from 'vitest'
import { stageProgress, type Work } from './progress'

test('only counts determine measured progress, and estimates stay visibly labelled', () => {
  const p: Work = { source: 'measured', stage: 'working', completed: 2, total: 5, unit: 'chunks', fraction: 0.9 }
  expect(stageProgress(p)).toEqual({ value: 0.4, text: '2 / 5 chunks' })
  expect(stageProgress(p, 'zh').text).toContain('块')
  expect(stageProgress({ ...p, completed: 6 }).value).toBeUndefined()
  expect(stageProgress({ ...p, source: 'unknown' }).value).toBeUndefined()
  expect(stageProgress({ ...p, source: 'estimated' }).text).toContain('Est.')
  expect(stageProgress({ ...p, source: 'estimated' }, 'zh').text).toContain('预计')
  expect(stageProgress({ ...p, unit: 'seconds', completed: 2.01, total: 2.09 }).text).toBe('96%')
})
