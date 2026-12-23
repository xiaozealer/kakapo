import { expect, test } from 'vitest'
import { namePrefixes } from './names'

test('duplicate labels stay distinct on reorder and leave the saved names alone', () => {
  const items = [
    { id: 'c10', name: 'Café' },
    { id: 'c2', name: ' cafe\u0301 ' },
    { id: 'c3', name: 'Music' },
  ]
  for (const list of [items, [...items].reverse()]) {
    const labels = namePrefixes(
      list,
      (x) => x.id,
      (x) => x.name,
    )
    expect([...labels]).toEqual([
      ['c2', '#1 '],
      ['c10', '#2 '],
    ])
  }
  expect(items[0].name).toBe('Café')
})
