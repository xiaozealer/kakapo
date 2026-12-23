import { afterEach, expect, it, vi } from 'vitest'
import type { Context } from '../features/assistant/protocol'
import { playbackCommand } from './playback'

const book: Context = { book: 'one', chapter: 1, workspace: 'script', lang: 'zh', playheadLine: 2 }
const project: Context = { project: 'two', clip: 'first', workspace: 'timeline', lang: 'en' }
function setup(ctx: Context = book) {
  const elements = new Map<string, unknown>()
  const globals = {
    document: {
      querySelector: (key: string) => elements.get(key),
      getElementById: () => ({ querySelector: () => null, scrollIntoView: vi.fn() }),
    },
    CSS: { escape: (s: string) => s },
    AB: {
      open: true,
      sig: 'first pass',
      t: 0,
      cue: null,
      lay: { lines: [{ start_s: 0 }, { start_s: 5 }] },
    },
    MODE: 'book',
    SEL: { book: 1 },
    lines: () => [{}, { res: { url: 'take.wav' } }],
    abAsk: () => ({ ch: { book: { id: 'one' }, chapter: { n: 1 } }, sig: 'first pass' }),
    abPj: () => true,
    abTotal: () => 10,
    abHead: vi.fn(),
    abLineAt: (t: number) => ({ i: 1, at: t - 5 }),
    abChapterShown: () => !ctx.project,
    abClipSel: () => false,
    select: vi.fn(),
    stopPlayAll: vi.fn(),
    PLAYER: { pause: vi.fn() },
    toast: vi.fn(),
    PJ: { id: 'two', sel: 'first', busy: false },
    pjShown: () => !!ctx.project,
    pjTotal: () => 12,
    pjUnsavedText: () => false,
    pjSeek: vi.fn(),
    pjPause: vi.fn(),
    pjAuditionStop: vi.fn(),
    pjHead: vi.fn(),
    pjClip: () => ({}),
    pjTrackOf: () => ({ locked: true }),
    pjDur: () => 2.5,
    pjClips: () => ({
      a: { track: 'music', id: 'private-a', start: 8 },
      b: { track: 'music', id: 'private-b', start: 4 },
      c: { track: 'voice', id: 'private-c', start: 2 },
    }),
    pjTracks: () => [{ id: 'music' }, { id: 'voice', locked: true }],
    pjStart: (c: { start?: number }) => c.start ?? 2,
    pjSelect: vi.fn(),
  }
  for (const [key, value] of Object.entries(globals)) vi.stubGlobal(key, value)
  return { ...globals, elements }
}
afterEach(() => vi.unstubAllGlobals())

it('uses the current chapter clock and paused playhead, without invoking playback or generation', () => {
  const e = setup()
  const cmd = playbackCommand(book, { seconds: 7.125 })!
  expect(e.PLAYER.pause).not.toHaveBeenCalled()
  cmd.run()
  expect(e.PLAYER.pause).toHaveBeenCalledOnce()
  expect(e.AB.t).toBe(7.125)
  expect(e.AB.cue).toEqual({ i: 1, at: 2.125 })
  expect(e.select).toHaveBeenCalledWith(1, true, 'playhead')
  playbackCommand(book, { line: 1 })!.run()
  expect(e.AB.t).toBe(0)
  expect(e.AB.cue).toBeNull()
  expect(e.select).toHaveBeenLastCalledWith(0)
  expect(playbackCommand(book, { line: 3 })).toBeUndefined()
})

it('resolves ordinal cues in chronological order on the visible backing tracks only', () => {
  const e = setup()
  const cmd = playbackCommand(book, { cue: 1 })!
  expect(cmd.title).not.toContain('private')
  cmd.run()
  expect(e.AB.t).toBe(4)
  expect(e.pjSelect).toHaveBeenCalledWith('private-b')
  expect(playbackCommand(book, { cue: 3 })).toBeUndefined()
})

it('rejects malformed payloads and stale or ambiguous selections', () => {
  const e = setup()
  for (const payload of [
    {},
    { seconds: 11 },
    { seconds: -1 },
    { seconds: '1' },
    { seconds: NaN },
    { cue: 0 },
    { line: 1.5 },
    { cue: 2, seconds: 0 },
    { target: 'audio' },
    { rate: 1.3 },
    { command: 'play' },
  ])
    expect(playbackCommand(book, payload)).toBeUndefined()
  for (const changed of [
    { book: 'other' },
    { chapter: 2 },
    { rangeStart: 0 },
    { dirty: true },
    { direct: true },
  ])
    expect(playbackCommand({ ...book, ...changed }, { seconds: 0 })).toBeUndefined()
  e.AB.sig = 'layout pending'
  expect(playbackCommand(book, { cue: 1 })).toBeUndefined()
})

it('opens the voice preview and changes only its selector, rechecking the active line after opening', async () => {
  const e = setup()
  const toggle = { getClientRects: () => [{}], getAttribute: () => 'false', click: vi.fn() }
  const rate = { value: '1', options: [{ value: '1.15' }], dispatchEvent: vi.fn(), focus: vi.fn() }
  e.elements.set('#mix-toggle', toggle)
  e.elements.set('#chapter-mixer .preview-rate select', rate)
  e.elements.set('#chapter-mixer .preview-rate audio', { getAttribute: () => 'take.wav' })
  const cmd = playbackCommand(book, { rate: 1.15 })!
  await cmd.run()
  expect(toggle.click).toHaveBeenCalledOnce()
  expect(rate.value).toBe('1.15')
  expect(rate.dispatchEvent).toHaveBeenCalledWith(expect.objectContaining({ type: 'change' }))
  const stale = cmd.run()
  e.SEL.book = 0
  await stale
  expect(e.toast).toHaveBeenCalledOnce()
  expect(rate.dispatchEvent).toHaveBeenCalledOnce()
  expect(playbackCommand(book, { rate: 1.15 })).toBeUndefined()
})

it('seeks by absolute time or selected trimmed clip edge without changing selection, even on a locked track', () => {
  const e = setup(project)
  playbackCommand(project, { seconds: 0 })!.run()
  playbackCommand(project, { edge: 'start' })!.run()
  playbackCommand(project, { edge: 'end' })!.run()
  expect(e.pjSeek.mock.calls).toEqual([[0], [2], [4.5]])
  expect(e.pjSelect).not.toHaveBeenCalled()
  for (const payload of [{ rate: 1 }, { cue: 1 }, { line: 1 }, { seconds: 13 }])
    expect(playbackCommand(project, payload)).toBeUndefined()
  e.PJ.sel = 'other'
  expect(playbackCommand(project, { edge: 'end' })).toBeUndefined()
  e.PJ.busy = true
  expect(playbackCommand({ ...project, clip: undefined }, { seconds: 1 })).toBeUndefined()
})
