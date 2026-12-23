import { afterEach, describe, expect, it, vi } from 'vitest'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { useAttachments, type Translate } from './attachments'
import type { Context } from './protocol'
import VoiceReferencePicker from './VoiceReferencePicker.vue'
import {
  asksForOwnVoice,
  isVoiceReferenceResult,
  useVoiceReference,
  voiceReferenceOp,
  type Composer,
} from './voiceReference'

const en = (a: string) => a
const zh = (_: string, b: string) => b
const KEY = 'a'.repeat(64)
const timeline: Context = { workspace: 'timeline', lang: 'en', project: 'p-abcd', clip: 'c1' }
const chapter: Context = { workspace: 'script', lang: 'en', book: '0123456789ab', chapter: 1 }

describe('asking for your own voice', () => {
  it.each([
    'Make this song use my voice',
    'make it sound like me',
    'Sing this in my own voice please',
    'replace the vocals with my singing voice',
    '让这首歌用我的声音',
    '把这段换成我自己的声音',
    '用我的嗓音读这一章',
  ])('is asked by %s', (text) => expect(asksForOwnVoice(text)).toBe(true))

  it.each(['Make this song louder', 'use the narrator voice', 'mystery voice', '把这首歌调慢一点', ''])(
    'is not asked by %s',
    (text) => expect(asksForOwnVoice(text)).toBe(false),
  )

  it('converts audio the words name, or a selected clip, and otherwise speaks text', () => {
    expect(voiceReferenceOp('Make this song use my voice', chapter)).toBe('convert_voice/1')
    expect(voiceReferenceOp('让这首歌用我的声音', chapter)).toBe('convert_voice/1')
    expect(voiceReferenceOp('use my voice', timeline)).toBe('convert_voice/1')
    expect(voiceReferenceOp('Read this chapter in my voice', chapter)).toBe('speak/1')
    expect(voiceReferenceOp('用我的声音朗读', { ...chapter, clip: 'c1' })).toBe('speak/1')
  })
})

describe('a picker result', () => {
  const good = { key: KEY, name: 'Me', source: 'bank:["b","Me","1"]', start_s: 0, end_s: 2.5 }
  it('is used only when complete and a valid range', () => {
    expect(isVoiceReferenceResult(good)).toBe(true)
    expect(isVoiceReferenceResult({ ...good, voice: 'Me', bank: 'b' })).toBe(true)
    for (const bad of [
      null,
      'x',
      { ...good, key: 'abc' },
      { ...good, source: '' },
      { ...good, start_s: 2, end_s: 2 },
      { ...good, start_s: -1 },
      { ...good, end_s: Infinity },
      { ...good, start_s: '0' },
      { ...good, voice: 3 },
    ])
      expect(isVoiceReferenceResult(bad)).toBe(false)
  })
})

describe('the inline picker', () => {
  function composer(start: Partial<Composer> = {}) {
    const state: Composer = { draft: '', context: timeline, busy: false, referenced: false, ...start }
    return { state, voice: useVoiceReference(() => state) }
  }

  it('is suggested by the message and goes when the message stops asking', () => {
    const { state, voice } = composer()
    voice.sync()
    expect(voice.picker).toBeNull()
    state.draft = 'Make this song use my voice'
    voice.sync()
    expect(voice.picker).toMatchObject({ op: 'convert_voice/1', project: 'p-abcd', explicit: false })
    const first = voice.picker!.serial
    state.draft += ' please'
    voice.sync()
    expect(voice.picker!.serial).toBe(first) // the same picker, not mounted again while typing
    state.draft = 'Make this song louder'
    voice.sync()
    expect(voice.picker).toBeNull()
  })

  it('stays dismissed until the message stops asking, and is not suggested when busy or referenced', () => {
    const { state, voice } = composer({ draft: 'use my voice' })
    voice.sync()
    voice.close()
    state.draft += ' for the chorus'
    voice.sync()
    expect(voice.picker).toBeNull()
    state.draft = ''
    voice.sync()
    state.draft = 'use my voice'
    voice.sync()
    expect(voice.picker).not.toBeNull()
    voice.close()
    state.draft = ''
    voice.sync()
    state.busy = true
    state.draft = 'use my voice'
    voice.sync()
    expect(voice.picker).toBeNull()
    state.busy = false
    state.referenced = true
    voice.sync()
    expect(voice.picker).toBeNull()
  })

  it('opens from the attach menu whatever the message, and goes with its project', () => {
    const { state, voice } = composer({ context: chapter })
    voice.open()
    expect(voice.picker).toMatchObject({ op: 'speak/1', project: null, explicit: true })
    voice.sync()
    expect(voice.picker).not.toBeNull() // opened on purpose: an unrelated message keeps it
    voice.moved(undefined)
    expect(voice.picker).not.toBeNull()
    state.context = timeline
    voice.open()
    voice.moved('p-other')
    expect(voice.picker).toBeNull()
    voice.open()
    voice.used()
    state.draft = 'use my voice'
    voice.sync()
    expect(voice.picker).toBeNull() // used: not suggested again for this message
  })

  it('renders with a way to dismiss it, in either language', async () => {
    const render = (ui: Translate, op: 'convert_voice/1' | 'speak/1') =>
      renderToString(createSSRApp({ render: () => h(VoiceReferencePicker, { ui, op, project: null }) }))
    const html = await render(en, 'convert_voice/1')
    expect(html).toContain('Use your voice')
    expect(html).toContain('aria-label="Dismiss voice reference"')
    expect(html).toContain('voice-reference-host')
    expect(await render(zh, 'speak/1')).toContain('用你的声音朗读')
  })
})

describe('a chosen reference', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('is attached as the selection the picker made, with its project', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const fetch = vi.fn(async () => ({
      ok: true,
      json: async () => ({ id: 'r1', name: 'Me', kind: 'voice' }),
    }))
    vi.stubGlobal('fetch', fetch)
    const attachments = useAttachments(en)
    const result = {
      key: KEY,
      name: '  Me  ',
      voice: 'Me',
      bank: 'b',
      source: 'c1',
      start_s: 0.5,
      end_s: 2,
    }
    attachments.select(result, 'p-abcd')
    attachments.select({ ...result, name: ' ' }, null)
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    const [url, init] = fetch.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toBe('/api/assistant/attachments/selection')
    expect(JSON.parse(init.body as string)).toEqual({
      key: KEY,
      name: 'Me',
      source: 'c1',
      start_s: 0.5,
      end_s: 2,
      project: 'p-abcd',
    })
    const second = JSON.parse((fetch.mock.calls[1] as unknown as [string, RequestInit])[1].body as string)
    expect(second).toEqual({ key: KEY, name: 'Voice reference', source: 'c1', start_s: 0.5, end_s: 2 })
    await vi.waitFor(() => expect(attachments.snapshot()).toHaveLength(2))
    warn.mockRestore()
  })
})
