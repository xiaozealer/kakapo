import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import type { Context } from '../src/features/assistant/protocol'
import type { Command } from '../src/api/commands'
import { libraryCommands } from '../src/actions/library'

class Input {
  type = 'file'
  click = vi.fn()
  focus = vi.fn()
  select = vi.fn()
}
const devices = () => ({
  openprojfile: new Input(),
  ownname: new Input(),
  'tab-sample': new Input(),
  mpresethear: new Input(),
  refsheet: { hasAttribute: () => true },
  buildstatus: { scrollIntoView: vi.fn() },
})
let elements: ReturnType<typeof devices>

function menu(context: Partial<Context> = {}) {
  const items = new Map<string, Command>()
  libraryCommands({ workspace: 'voices', lang: 'en', ...context }, items)
  return items
}

beforeEach(() => {
  elements = devices()
  const state = {
    INFO: {
      bank: { current: 'local' },
      voices: [{ name: 'Sam', sample: '/audio?path=private', preset: 'North' }],
    },
    HTMLInputElement: Input,
    document: { getElementById: (id: keyof typeof elements) => elements[id] },
    MODE: 'own',
    OWN_BOOK: '000000000000',
    OWNCH: { chapter: { n: 2 } },
    OWNS: [{ n: 2 }],
    LINES: { sample: [{}] },
    LAST_BUILD: { state: 'running' },
    REFS_VOICE: 'Sam',
    REFS_I: null,
    ownBusy: () => false,
    ownUnfolded: () => true,
    setSidebar: vi.fn(),
    starterCan: () => true,
  }
  for (const [name, value] of Object.entries(state)) vi.stubGlobal(name, value)
})
afterEach(() => {
  vi.unstubAllGlobals()
})

test('saved voice uses the bound local sample and ordinary removal confirmation', async () => {
  const play = vi.fn()
  const remove = vi.fn()
  const preset = vi.fn()
  vi.stubGlobal('playUrl', play)
  vi.stubGlobal('removeVoice', remove)
  vi.stubGlobal('openRefs', vi.fn())
  vi.stubGlobal('hearPreset', preset)
  const items = menu({ voice: 'Sam' })
  expect(JSON.stringify([...items])).not.toContain('private')
  items.get('play_voice_sample')!.run()
  items.get('remove_selected_voice')!.run()
  await items.get('hear_voice_preset')!.run()
  expect(play).toHaveBeenCalledWith('/audio?path=private')
  expect(remove).toHaveBeenCalledWith('Sam')
  expect(preset).toHaveBeenCalledWith('Sam')
  vi.stubGlobal('INFO', {
    bank: { current: 'other' },
    voices: [{ name: 'Sam', sample: 'https://external' }],
  })
  items.get('remove_selected_voice')!.run()
  expect(remove).toHaveBeenCalledTimes(1)
  expect(menu({ voice: 'Sam' }).has('play_voice_sample')).toBe(false)
  expect(menu({ voice: 'Other' }).has('remove_selected_voice')).toBe(false)
})

test('personal chapter actions leave deletion to the protected chapter command', () => {
  const open = vi.fn()
  vi.stubGlobal('ownOpen', open)
  const items = menu({ workspace: 'script', chapter: 2, book: '000000000000' })
  items.get('open_project_archive')!.run()
  items.get('open_personal_chapter')!.run()
  items.get('open_sample_chapter')!.run()
  items.get('rename_personal_chapter')!.run()
  expect(open).toHaveBeenCalledWith(2)
  expect(elements.openprojfile.click).toHaveBeenCalledOnce()
  expect(elements['tab-sample'].click).toHaveBeenCalledOnce()
  expect(elements.ownname.select).toHaveBeenCalledOnce()
  expect(items.has('delete_personal_chapter')).toBe(false)
})

test('setup and extraction keep the user in the existing approval screens', async () => {
  vi.stubGlobal('INFO', { voices: [] })
  const setup = vi.fn()
  vi.stubGlobal('starterVoices', setup)
  vi.stubGlobal('watchBuild', vi.fn())
  menu().get('make_starter_voices')!.run()
  expect(setup).toHaveBeenCalledOnce()
  await menu().get('manage_voice_extraction')!.run()
  expect(elements.buildstatus.scrollIntoView).toHaveBeenCalledOnce()
  for (const ctx of [{ dirty: true }, { direct: true }, { rangeStart: 0 }]) expect(menu(ctx).size).toBe(0)
})

test('switching back to an earlier voice or sample never revives a stale command', () => {
  const sam = { name: 'Sam', sample: '/audio?path=private' }
  const li = { name: 'Li', sample: '/audio?path=other' }
  const play = vi.fn()
  vi.stubGlobal('playUrl', play)
  vi.stubGlobal('INFO', { bank: { current: 'personal' }, voices: [sam, li] })
  const sample = (voice: string) => menu({ voice }).get('play_voice_sample')!
  const first = sample('Sam')
  expect(first.guard).toBeTruthy()
  expect(sample('Sam').guard).toBe(first.guard)
  const other = sample('Li')
  first.run()
  expect(play).not.toHaveBeenCalled()
  other.run()
  expect(play).toHaveBeenCalledWith(li.sample)
  const restored = sample('Sam')
  expect(restored.guard).not.toBe(first.guard)
  sam.sample = '/audio?path=revised'
  expect(sample('Sam').guard).not.toBe(restored.guard)
  sam.sample = '/audio?path=private'
  const live = sample('Sam')
  expect(live.guard).not.toBe(restored.guard)
  expect(JSON.stringify([live, restored, first])).not.toContain('private')
  restored.run()
  first.run()
  expect(play).toHaveBeenCalledTimes(1)
  live.run()
  expect(play).toHaveBeenCalledTimes(2)
})
