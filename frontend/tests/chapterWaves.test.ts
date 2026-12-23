import { expect, test, vi } from 'vitest'
import { chapterPeaks } from '../src/features/timeline/chapterWaves'
import { waveform } from '../src/components/waveform'

const answer = (ids: string[]) => Object.fromEntries(ids.map((id) => [id, Array(256).fill(255)]))

test('visible lines share bounded batch requests and cached envelopes', async () => {
  const read = vi.fn(async (ids: string[]) => answer(ids))
  const listen = chapterPeaks(read)
  const draw = vi.fn()
  for (let i = 0; i < 40; i++) listen(String(i), draw)
  listen('0', (peaks) => draw(peaks))
  await vi.waitFor(() => expect(draw).toHaveBeenCalledTimes(41))
  expect(read.mock.calls.map(([ids]) => ids.length)).toEqual([16, 16, 8])
  listen('0', draw)
  expect(read).toHaveBeenCalledTimes(3)
  expect(draw).toHaveBeenCalledTimes(42)
  expect(draw.mock.calls[0][0][0]).toBe(1)
})

test('scrolling off screen and replacing takes detaches old drawings', async () => {
  let resolve!: (data: Record<string, number[]>) => void
  const reply = new Promise<Record<string, number[]>>((done) => {
    resolve = done
  })
  const read = vi.fn(() => reply)
  const subscribe = chapterPeaks(read)
  const stale = vi.fn()
  const latest = vi.fn()
  subscribe('gone', stale)()
  const cancel = subscribe('old', stale)
  await Promise.resolve()
  cancel()
  subscribe('new', latest)
  resolve(answer(['old', 'new']))
  await vi.waitFor(() => expect(latest).toHaveBeenCalledOnce())
  expect(stale).not.toHaveBeenCalled()
  expect(read).toHaveBeenNthCalledWith(1, ['old'])
})

test('narrow clips and zoomed waveforms use the requested number of strokes', () => {
  const bins = Float32Array.of(0, 1, 0, 0.5)
  expect(waveform(bins, true, 2).match(/M/g)).toHaveLength(2)
  expect(waveform(bins, true, 160).match(/M/g)).toHaveLength(160)
  expect(waveform(bins, true, Infinity)).toBe('')
})
