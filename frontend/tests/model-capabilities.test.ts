import { describe, expect, it } from 'vitest'
import {
  CAPABILITIES,
  GROUP_WORDS,
  localOperations,
  badges,
  capabilityOf,
  fold,
  preferred,
  series,
  sizeOf,
  standing,
} from '../src/features/models/capabilities'
import { messages } from '../src/locales/messages'

// Every task id the server's registry.TASKS (and the page's other groups) gives a plugin.
const TASKS = [
  'speech',
  'llm',
  'editing',
  'designing',
  'listening',
  'cleaning',
  'music',
  'sfx',
  'convert',
  'translate',
]

describe('capability groups', () => {
  it('puts every task the studio knows in one of the five groups, keeping the task id', () => {
    expect(CAPABILITIES).toEqual(['language', 'speech', 'listening', 'editing', 'generation'])
    const groups = Object.fromEntries(TASKS.map((task) => [task, capabilityOf(task)]))
    expect(groups).toEqual({
      speech: 'speech',
      designing: 'speech',
      convert: 'speech',
      llm: 'language',
      translate: 'language',
      listening: 'listening',
      editing: 'editing',
      cleaning: 'editing',
      music: 'generation',
      sfx: 'generation',
    })
  })
  it('places a custom plugin by its first known operation, else under other models', () => {
    expect(capabilityOf('other', ['mystery/1', 'diarize/1'])).toBe('listening')
    expect(capabilityOf('other', ['mystery/1'])).toBe('other')
    expect(capabilityOf('other')).toBe('other')
  })
  it('names each group in both languages', () => {
    for (const lang of ['en', 'zh'] as const)
      for (const key of Object.values(GROUP_WORDS)) expect(messages[lang][key].trim(), key).not.toBe('')
    expect(CAPABILITIES.map((c) => messages.en[GROUP_WORDS[c]])).toEqual([
      'Language',
      'Speech',
      'Listening',
      'Audio editing',
      'Audio generation',
    ])
  })
})

describe('capability badges', () => {
  it('only advertises local translation for a ready Director folder', () => {
    const ready = { id: 'director', label: 'Director', weight_bytes: 99 }
    const models = {
      translation: { local: true },
      llm: { current: ready.id, options: [ready] },
      assistant: { current: '', follows: true, options: [] },
      reviewer: { current: '', options: [] },
    }
    expect(localOperations(ready, models)).toContain('translate/1')
    expect(localOperations({ ...ready, needs_setup: true }, models)).toEqual(['chat/1'])
    expect(localOperations({ ...ready, weight_bytes: null }, models)).toEqual(['chat/1'])
    expect(localOperations({ ...ready, id: 'other' }, models)).toEqual(['chat/1'])
  })
  it('come from the real operations, once each, in their order', () => {
    expect(badges(['transcribe/1', 'embed_speaker/1']).map((b) => messages.en[b.key])).toEqual([
      'Transcription',
      'Voiceprints',
    ])
    expect(badges(['speak/1', 'speak/2']).map((b) => b.op)).toEqual(['speak'])
    expect(badges(['unknown/1'])).toEqual([])
  })
  it("tell Breeze's scored voice design from VoxCPM2's starter voices by the operation's auto flag", () => {
    // Breeze TTS 2: design_voice/1 may be chosen (Design a Voice…); its speak/1 only clones designed voices when named
    const breeze = badges(['design_voice/1', 'speak/1'], ['speak/1'])
    expect(breeze.map((b) => messages.en[b.key])).toEqual([
      'Voice design · scored takes',
      'Speech when named',
    ])
    // VoxCPM2: narrates; design_voice/1 only when named, for the starter voices
    const voxcpm = badges(['speak/1', 'design_voice/1'], ['design_voice/1'])
    expect(voxcpm.map((b) => messages.en[b.key])).toEqual(['Narration', 'Starter voices · one take'])
    expect(voxcpm[1].named).toBe(true)
  })
  it('have every badge word in both languages', () => {
    const ops = [
      'chat',
      'translate',
      'speak',
      'design_voice',
      'convert_voice',
      'transcribe',
      'diarize',
      'emotion',
    ]
    const more = ['embed_speaker', 'score_quality', 'separate', 'enhance', 'edit_speech', 'music', 'sfx']
    const all = [...ops, ...more].map((op) => op + '/1')
    const keys = [...badges(all), ...badges(all, all)].map((b) => b.key)
    expect(new Set(keys).size).toBe(17)
    for (const key of keys) {
      expect(messages.en[key], key).toBeTruthy()
      expect(messages.zh[key], key).toBeTruthy()
    }
  })
})

const row = (id: string, name: string, more: Partial<Parameters<typeof standing>[0]> = {}) => ({
  id,
  name,
  task: 'llm',
  ...more,
})

describe('sizes of one model', () => {
  it('merge rows of a task whose names differ only by a parameter count', () => {
    const rows = [
      row('kakapo.director-0.8b', 'Kakapo Director 0.8B'),
      row('kakapo.director-2b', 'Kakapo Director 2B'),
      row('qwen.qwen3.5-translate', 'Qwen3.5 4B Translate'),
    ]
    const out = series(rows)
    expect(out.map((s) => [s.name, s.members.map((m) => m.id)])).toEqual([
      ['Kakapo Director', ['kakapo.director-0.8b', 'kakapo.director-2b']],
      ['Qwen3.5 4B Translate', ['qwen.qwen3.5-translate']],
    ])
    expect(out[0].members.map((m) => sizeOf(m.name))).toEqual(['0.8B', '2B'])
  })
  it('keep a lone sized model, and same-named models of different tasks, as their own rows', () => {
    const out = series([row('a', 'Qwen3-ASR 1.7B'), { ...row('b', 'Qwen3-ASR 0.6B'), task: 'listening' }])
    expect(out.map((s) => s.name)).toEqual(['Qwen3-ASR 1.7B', 'Qwen3-ASR 0.6B'])
  })
  it('keeps different plugin namespaces, operations and duplicate size labels separate', () => {
    const small = { ...row('one.small', 'Model 1B'), operations: ['chat/1'] }
    const big = { ...row('one.big', 'Model 2B'), operations: ['chat/1'] }
    for (const other of [
      { ...big, id: 'two.big' },
      { ...big, operations: ['chat/1', 'translate/1'] },
      { ...big, name: 'Model 1 B' },
    ]) {
      expect(series([small, other]).map((s) => s.members)).toEqual([[small], [other]])
    }
  })
  it('show the size being downloaded or in use before the one picked, and a deep link first', () => {
    const small = row('small', 'M 0.8B', { action: 'current', installed: true })
    const big = row('big', 'M 2B')
    expect(preferred([small, big]).id).toBe('small')
    expect(preferred([small, big], 'big').id).toBe('big')
    expect(preferred([small, { ...big, running: true }], 'small').id).toBe('big')
    expect(preferred([small, { ...big, failed: true }]).id).toBe('big')
    expect(preferred([small, { ...big, failed: true }], 'small').id).toBe('small')
    expect(preferred([small, big], undefined, 'big').id).toBe('big')
    expect(preferred([row('x', 'M 1B'), row('y', 'M 2B', { primary: true })]).id).toBe('y')
  })
})

describe('alternatives', () => {
  it('keep installed, in-use, running, failed, start-here and set-up-needed models in view', () => {
    expect(standing({ installed: true })).toBe(true)
    expect(standing({ action: 'current' })).toBe(true)
    expect(standing({ running: true })).toBe(true)
    expect(standing({ failed: true })).toBe(true)
    expect(standing({ primary: true })).toBe(true)
    expect(standing({ note: 'Set it up again to go on.' })).toBe(true)
    expect(standing({ action: 'setup' })).toBe(false)
    // a model with no build for this computer folds: its note only says so
    expect(standing({ note: 'It has no build that runs on this computer.', runsHere: false })).toBe(false)
  })
  it('fold the rest, and keep the first in view when none stands', () => {
    expect(fold([1, 2, 3, 4], (n) => n % 2 === 0)).toEqual({ shown: [2, 4], folded: [1, 3] })
    expect(fold([1, 3], () => false)).toEqual({ shown: [1], folded: [3] })
    expect(fold([], () => false)).toEqual({ shown: [], folded: [] })
  })
})
