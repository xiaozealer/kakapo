import { expect, test } from 'vitest'
import { overview, adjacent } from '../src/features/chapters/navigation'
import { filterGroups } from '../src/features/exports/catalog'
test('search wraps, skips a busy row, and includes failed and flagged lines for review', () => {
  const row = { text: '一句话', voice: 'narrator', ready: false, review: false, busy: false }
  const data = overview(
    [
      { ...row, busy: true },
      { ...row, ready: true, review: true },
      { ...row, label: '王明', review: true },
    ],
    '明',
  )
  expect(data).toEqual({ matches: [2], missing: [2], ready: 1, review: [1, 2] })
  expect(adjacent(data.review, 2)).toBe(1)
  expect(adjacent(data.review, 1, true)).toBe(2)
  expect(adjacent([], 0)).toBeUndefined()
  expect(overview([row], 'NARR').matches).toEqual([0])
})
test('filter and sort leave the original export order intact', () => {
  const item = { name: '10', id: '10', made: 1, kind: 'book', url: '', title: 'Novel', bytes: 123 }
  const items = [item, { ...item, id: '2', name: '2', made: 2, stale: true }]
  const groups = [{ key: 'id', title: 'Title', items }]
  expect(filterGroups(groups, 'TITLE', false, 'name')[0].items[0].id).toBe('2')
  expect(filterGroups(groups, 'novel', true, 'recent')[0].items).toEqual([items[1]])
  expect(items[0]).toBe(item)
})
