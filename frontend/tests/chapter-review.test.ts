import { expect, test } from 'vitest'
import { category, consume, rank, type Row } from '../src/features/chapters/chapterReview'

const source = { id: 'l1', key: 'request1', path: 'render.wav', text: '回家。', role: 'Narrator' }
const row: Row = {
  index: 0,
  id: source.id,
  key: source.key,
  path: source.path,
  state: 'checked',
  complete: true,
  heard: source.text,
}
const start = { state: 'start', total: 1 },
  end = { state: 'complete' }
function stream(...messages: unknown[]) {
  const bytes = new TextEncoder().encode(messages.map((m) => JSON.stringify(m)).join('\n'))
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const n of bytes) controller.enqueue(Uint8Array.of(n))
      controller.close()
    },
  })
}

test('handles split multibyte text and a record without a final newline', async () => {
  const events: Row[] = []
  await consume(stream(start, row, end), [source], (r) => events.push(r))
  expect(events).toEqual([row])
})

test('refuses stale line keys, substituted audio and reordered or truncated events', async () => {
  for (const edit of [{ key: 'other' }, { path: 'other.wav' }, { id: 'other' }]) {
    const seen: Row[] = []
    await expect(
      consume(stream(start, { ...row, ...edit }, end), [source], (r) => seen.push(r)),
    ).rejects.toMatchObject({ kind: 'changed' })
    expect(seen).toEqual([])
  }
  for (const sequence of [
    [start, row, row, end],
    [start, row],
    [start, end],
    [start, { state: 'stopped' }],
    [start, row, end, end],
  ]) {
    await expect(consume(stream(...sequence), [source], () => {})).rejects.toMatchObject({
      kind: 'interrupted',
    })
  }
})

test('puts technical failures and cast conflicts first without passing missing checks', () => {
  const issue = (index: number, code: string) => ({ ...row, index, issues: [{ code, at_s: 0.2 }] })
  expect(
    [issue(1, 'words'), issue(3, 'silent'), issue(4, 'cast'), issue(2, 'reference_audio')]
      .sort(rank)
      .map((r) => r.index),
  ).toEqual([2, 3, 4, 1])
  expect(category(row)).toBe('clear')
  expect(category({ ...row, state: 'missing' })).toBe('incomplete')
  expect(category({ ...row, complete: false })).toBe('incomplete')
  expect(category({ ...issue(3, 'saturation'), complete: false })).toBe('attention')
})
