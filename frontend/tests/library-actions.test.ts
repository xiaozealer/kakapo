import { readFileSync } from 'node:fs'
import { createContext, runInContext } from 'node:vm'
import { expect, test, vi } from 'vitest'

const script = readFileSync(
  new URL('../../src/kakapo/studio/editor/interface.js', import.meta.url),
  'utf8',
)

function fixture() {
  const state = {
    window: { addEventListener: vi.fn() },
    api: vi.fn(),
    INFO: { bank: { current: 'First' }, voices: [{ name: 'A', default_ref: 'ref' }] },
    MODE: 'own',
    DEFAULT_REF: { A: 'ref', B: 'other' },
    LINES: { own: [{ voice: 'A', res: 'saved' }] },
    loadSample: vi.fn(),
    renderCast: vi.fn(),
    render: vi.fn(),
    OWN_BOOK: '000000000000',
    OWNS: [{ n: 1 }],
    OWN_T: 0,
    OWNOPEN: false,
    ownBusy: vi.fn(() => false),
    ownLoad: vi.fn(async () => true),
    renderSide: vi.fn(),
    setMode: vi.fn(),
    showCompose: vi.fn(),
    pref: vi.fn(),
    stopPlayAll: vi.fn(),
    PLAYER: { pause: vi.fn() },
    current: vi.fn(() => true),
  }
  const context = createContext(state)
  runInContext(script, context)
  return { state, run: (code: string) => runInContext(code, context) }
}

test('reference refresh preserves other choices and bank switch leaves saved lines intact', async () => {
  const { state, run } = fixture()
  state.api.mockResolvedValueOnce({
    bank: { current: 'First' },
    voices: [{ name: 'A', default_ref: 'new' }],
  })
  await run('refreshAssistantInfo()')
  expect(state.DEFAULT_REF).toEqual({ B: 'other' })
  expect(state.loadSample).not.toHaveBeenCalled()
  state.api.mockResolvedValueOnce({ bank: { current: 'Second' }, voices: [] })
  await run('refreshAssistantInfo()')
  expect(state.DEFAULT_REF).toEqual({})
  expect(state.loadSample).toHaveBeenCalledOnce()
  expect(state.render).not.toHaveBeenCalled()
  expect(state.LINES.own).toEqual([{ voice: 'A', res: 'saved' }])
})

test('script template updates My Chapters and opens the intended chapter', async () => {
  const { state, run } = fixture()
  const chapters = [{ n: 1 }, { n: 3 }]
  state.api.mockResolvedValue({ chapters })
  expect(await run('openAssistantChapter(3, current)')).toBe(true)
  expect(state.OWNS).toEqual(chapters)
  expect(state.renderSide).toHaveBeenCalledOnce()
  expect(state.OWNOPEN).toBe(true)
  expect(state.setMode).toHaveBeenCalledWith('own')
  expect(state.showCompose).toHaveBeenCalledWith(true)
})

test('a renamed personal chapter refreshes the shelf without navigating or starting playback', async () => {
  const { state, run } = fixture()
  const chapters = [{ n: 1, title: 'Edited title' }]
  state.api.mockResolvedValue({ chapters, updated: 51 })
  expect(await run('reloadAssistantChapter(1, current)')).toBe(true)
  expect(state.OWNS).toEqual(chapters)
  expect(state.OWN_T).toBe(51)
  expect(state.renderSide).toHaveBeenCalledOnce()
  expect(state.setMode).not.toHaveBeenCalled()
  expect(state.showCompose).not.toHaveBeenCalled()
  expect(state.PLAYER.pause).not.toHaveBeenCalled()
})

test('navigation while loading a template does not replace the current draft', async () => {
  const { state, run } = fixture()
  state.api.mockResolvedValue({ chapters: [{ n: 3 }] })
  state.current.mockReturnValueOnce(true).mockReturnValueOnce(false)
  expect(await run('openAssistantChapter(3, current)')).toBe(false)
  expect(state.ownLoad).not.toHaveBeenCalled()
  expect(state.OWNS).toEqual([{ n: 1 }])
})
