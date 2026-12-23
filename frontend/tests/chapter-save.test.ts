import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { expect, test, vi } from 'vitest'

const script = readFileSync(
  new URL('../../src/kakapo/studio/editor/chapter-save.js', import.meta.url),
  'utf8',
)
function fixture(mode: 'book' | 'own') {
  const line = { text: 'original', busy: true, key: 'original' }
  const accepted = vi.fn()
  const context = {
    mode,
    ch: {},
    LINES: { [mode]: [line] },
    $: () => ({ value: 'draft' }),
    ttsBody: () => ({ voice: 'Ann' }),
    abUrl: () => '/lines',
    fetch: vi.fn(),
    accepted,
    t: String,
    toast: vi.fn(),
    srvError: Error,
  }
  const state = { ...context, BOOKCH: context.ch, OWNCH: context.ch }
  const writer: { flush(): Promise<boolean>; dirty(): boolean } = runInNewContext(
    script + '\nchapterWriter(ch, mode, accepted)',
    state,
  )
  return { writer, state, line }
}
test('coalesces overlapping saves and only publishes the final line keys', async () => {
  const { writer, state, line } = fixture('book')
  expect(await writer.flush()).toBe(true)
  expect(state.fetch).not.toHaveBeenCalled()
  state.fetch
    .mockResolvedValueOnce(Response.json({ keys: ['first'] }))
    .mockResolvedValueOnce(Response.json({ keys: ['last'] }))
  line.text = 'first'
  const pending = writer.flush()
  line.text = 'last'
  expect(writer.flush()).toBe(pending)
  expect(state.fetch).toHaveBeenCalledTimes(1)
  expect(await pending).toBe(true)
  expect(state.fetch).toHaveBeenCalledTimes(2)
  expect(state.accepted).toHaveBeenCalledTimes(1)
  expect(line.key).toBe('last')
  expect(writer.dirty()).toBe(false)
})
test('a rejected save stays dirty and can be retried with its source text', async () => {
  const { writer, state, line } = fixture('own')
  line.text = 'retry'
  state.fetch
    .mockResolvedValueOnce(Response.json({ detail: 'busy' }, { status: 409 }))
    .mockResolvedValueOnce(Response.json({}))
  expect(await writer.flush()).toBe(false)
  expect(writer.dirty()).toBe(true)
  expect(state.toast).toHaveBeenCalledOnce()
  expect(await writer.flush()).toBe(true)
  expect(JSON.parse(state.fetch.mock.calls[1][1].body)).toEqual({
    text: 'draft',
    lines: [{ text: 'retry', req: { voice: 'Ann' } }],
  })
})
test('a late reply cannot publish keys or save edits into a replacement chapter', async () => {
  const { writer, state, line } = fixture('book')
  state.fetch.mockResolvedValue(Response.json({ keys: ['old'] }))
  line.text = 'old'
  const pending = writer.flush()
  state.BOOKCH = {}
  line.text = 'new'
  expect(await pending).toBe(false)
  expect(await writer.flush()).toBe(false)
  expect(state.fetch).toHaveBeenCalledTimes(1)
  expect(state.accepted).not.toHaveBeenCalled()
  expect(line.key).toBe('original')
})
