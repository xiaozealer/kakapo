import { afterEach, expect, test, vi } from 'vitest'
import type { ChapterReview } from '../src/features/chapters/chapterReview'
import { recheckChanged } from '../src/features/production/checks'
import { reports } from '../src/features/production/inbox'

const line = { id: 'id', key: 'key', path: 'take.wav', text: 'Night fell.', role: 'Narrator' }
const source: ChapterReview = {
  url: '/api/books/example/chapters/1/review',
  title: 'The shore',
  references: 'voice-a',
  lines: [line],
  advice: (code) => code,
  select: () => {},
}

function response(revision: string) {
  return new Response(
    [
      { state: 'start', total: 1 },
      { ...line, state: 'checked', index: 0, revision, issues: [] },
      { state: 'complete' },
    ]
      .map((e) => JSON.stringify(e))
      .join('\n'),
  )
}

afterEach(() => {
  reports.value = new Map()
  vi.unstubAllGlobals()
})

test('a late scan cannot overwrite the post-repair result for the same URL', async () => {
  vi.stubGlobal('chapterReviewSource', () => source)
  let first!: (value: Response) => void
  const fetch = vi
    .fn()
    .mockImplementationOnce(() => new Promise<Response>((resolve) => (first = resolve)))
    .mockResolvedValueOnce(response('current'))
  vi.stubGlobal('fetch', fetch)
  const request = new AbortController()
  const earlier = recheckChanged(source, request.signal)
  await recheckChanged(source, request.signal)
  expect(fetch.mock.calls[0][1].signal.aborted).toBe(true)
  expect(fetch.mock.calls[1][1].signal.aborted).toBe(false)
  expect(fetch.mock.calls[1][0]).toBe(source.url)
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({ changed_only: true })
  first(response('obsolete'))
  await expect(earlier).rejects.toMatchObject({ kind: 'interrupted' })
  expect(reports.value.get(source.url)?.entries[0].row.revision).toBe('current')
})

test('late edits, changed voices and cancellations cannot publish a report', async () => {
  const request = new AbortController()
  let current = source
  vi.stubGlobal('chapterReviewSource', () => current)
  const fetch = vi.fn(async () => response('stale'))
  vi.stubGlobal('fetch', fetch)
  for (const change of [
    { references: 'voice-b' },
    { lines: [{ ...line, path: 'new-take.wav' }] },
    { lines: [{ ...line, text: 'It got dark.' }] },
    { url: '/api/books/example/chapters/2/review' },
  ]) {
    current = source
    const pending = recheckChanged(source, request.signal)
    current = { ...source, ...change }
    await expect(pending).rejects.toMatchObject({ kind: 'changed' })
  }
  current = source
  const pending = recheckChanged(source, request.signal)
  request.abort()
  await expect(pending).rejects.toMatchObject({ kind: 'interrupted' })
  await expect(recheckChanged(source, request.signal)).rejects.toMatchObject({ kind: 'interrupted' })
  expect(fetch).toHaveBeenCalledTimes(5)
  expect(reports.value.size).toBe(0)
})
