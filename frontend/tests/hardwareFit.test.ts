import { afterEach, expect, test, vi } from 'vitest'
import { fitLookup } from '../src/features/models/hardwareFit'
import type { Hardware } from '../src/features/models/catalog'

const estimate = (memory_gb: number): Hardware => ({
  fit: 'fits',
  fit_label: { en: 'Should fit', zh: '应该放得下' },
  memory_gb,
  room_gb: 7,
  measured: false,
})
const settle = () => new Promise((resolve) => setTimeout(resolve))
/** A server that answers only when told to. */
function server() {
  const calls: {
    repo: string
    signal: AbortSignal
    answer: (h: Hardware) => void
    fail: () => void
  }[] = []
  const fetch = vi.fn(
    (repo: string, signal: AbortSignal) =>
      new Promise<Hardware>((resolve, reject) =>
        calls.push({ repo, signal, answer: resolve, fail: () => reject(new Error('offline')) }),
      ),
  )
  return { calls, fetch }
}
afterEach(() => vi.restoreAllMocks())

test('two estimates are asked for at a time and each model once', async () => {
  const { calls, fetch } = server()
  const lookup = fitLookup(fetch)
  lookup.want(['a', 'b', 'c', 'd'])
  lookup.want(['a', 'c'])
  expect(calls.map((c) => c.repo)).toEqual(['a', 'b'])
  calls[1].answer(estimate(2))
  await settle()
  expect(calls.map((c) => c.repo)).toEqual(['a', 'b', 'c'])
  calls[0].answer(estimate(1))
  calls[2].answer(estimate(3))
  await settle()
  calls[3].answer(estimate(4))
  await settle()
  lookup.want(['a', 'b', 'c', 'd'])
  expect(fetch).toHaveBeenCalledTimes(4)
  expect(lookup.found.get('d')?.memory_gb).toBe(4)
})

test('a failed estimate is unknown and does not hold up the next', async () => {
  const { calls, fetch } = server()
  const lookup = fitLookup(fetch, 1)
  lookup.want(['a', 'b'])
  calls[0].fail()
  await settle()
  expect(lookup.found.get('a')).toBeNull()
  expect(calls.map((c) => c.repo)).toEqual(['a', 'b'])
})

test('a new search stops the old one, whose late answers are ignored', async () => {
  const { calls, fetch } = server()
  const lookup = fitLookup(fetch)
  lookup.want(['a', 'b', 'c'])
  lookup.reset()
  expect(calls.every((c) => c.signal.aborted)).toBe(true)
  lookup.want(['a', 'x', 'y'])
  expect(calls.map((c) => c.repo)).toEqual(['a', 'b', 'a', 'x']) // never c, and two at a time again
  calls[0].answer(estimate(99))
  calls[1].fail()
  await settle()
  expect(lookup.found.size).toBe(0)
  expect(calls).toHaveLength(4)
  calls[2].answer(estimate(1))
  await settle()
  expect(lookup.found.get('a')?.memory_gb).toBe(1)
})
