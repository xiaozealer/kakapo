import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import {
  accepts,
  applicable,
  profileKey,
  recommended,
  suggested,
  useModelOptions,
  type CardAdvice,
  type Profile,
} from '../src/features/models/modelOptions'
import { messages } from '../src/locales/messages'

function chat(model = '/models/Glimmer', repo: string | undefined = 'glimmer/chat'): Profile {
  return {
    model,
    name: model.split('/').pop()!,
    op: 'chat/1',
    repo,
    schema: {
      properties: {
        temperature: { type: 'number', minimum: 0, maximum: 2, default: 0 },
        top_p: { type: 'number', minimum: 0, maximum: 1, default: 0 },
        top_k: { type: 'integer', minimum: 0, maximum: 256, default: 0 },
        voice: { enum: ['warm', 'bright'], default: 'warm' },
      },
    },
    sources: { temperature: 'runtime', top_p: 'runtime', top_k: 'runtime', voice: 'plugin' },
    states: { temperature: 'verified', top_p: 'expected' },
    recommendations: {
      temperature: { value: 0.7, source: 'generation_config.json', state: 'verified' },
      top_p: { value: 0.8, source: 'generation_config.json', state: 'expected' },
      top_k: { value: 20, source: 'README.md', state: 'suggested' },
    },
    defaults: {},
    project: {},
    presets: {},
  }
}

describe('model recommendations', () => {
  it('accepts only what the option’s own control could hold', () => {
    const number = { type: 'number', minimum: 0, maximum: 1 }
    expect(accepts(number, 0.5)).toBe(true)
    expect([2, -1, NaN, '0.5', true, null, undefined].some((v) => accepts(number, v))).toBe(false)
    expect(accepts({ type: 'integer' }, 2.5)).toBe(false)
    expect(accepts({ enum: ['a', 'b'] }, 'c')).toBe(false)
    expect(accepts({ type: 'string' }, 'line\nbreak')).toBe(false)
    expect(accepts(undefined, 1)).toBe(false)
  })

  it('keeps the model’s own advice apart from unverified suggestions, and never adds a setting', () => {
    const item = chat()
    item.recommendations!.unknown = { value: 1, source: 'README.md', state: 'verified' }
    item.recommendations!.voice = { value: 'loud', source: 'config.json', state: 'expected' }
    expect(Object.keys(recommended(item))).toEqual(['temperature', 'top_p'])
    expect(suggested(item)).toEqual({ top_k: { value: 20, source: 'README.md', state: 'suggested' } })
  })

  it('treats a model card’s answer as unverified, for its own repository only', () => {
    const item = chat()
    const card: CardAdvice = {
      repo: 'glimmer/chat',
      revision: 'a'.repeat(40),
      recommendations: {
        temperature: { value: 0.6, source: 'README.md', state: 'verified' as 'suggested' },
        made_up: { value: 1, source: 'README.md', state: 'suggested' },
      },
    }
    expect(suggested(item, card).temperature).toEqual({
      value: 0.6,
      source: 'README.md',
      state: 'suggested',
    })
    expect(Object.keys(suggested(item, card))).toEqual(['top_k', 'temperature'])
    expect(Object.keys(suggested(item, { ...card, repo: 'other/model' }))).toEqual(['top_k'])
    expect(Object.keys(suggested({ ...item, revision: 'b'.repeat(40) }, card))).toEqual(['top_k'])
  })

  it('applies only where there is no explicit choice and the value would change', () => {
    const recs = recommended(chat())
    const inherited = (key: string) => ({ temperature: 0, top_p: 0.8 })[key]
    expect(applicable(recs, {}, inherited).map(([k]) => k)).toEqual(['temperature'])
    expect(applicable(recs, { temperature: 1 }, inherited)).toEqual([])
  })

  it('names every new word in both languages', () => {
    const keys = [
      'modelRecommended',
      'modelUseValue',
      'modelApplyRecommended',
      'stateExpected',
      'stateExpectedHint',
      'stateVerified',
      'stateVerifiedHint',
      'stateSuggested',
      'modelCard',
      'modelCardInspect',
      'modelCardInspecting',
      'modelCardHint',
      'modelCardSuggested',
      'modelCardNone',
      'modelCardRevision',
    ] as const
    for (const lang of ['en', 'zh'] as const)
      for (const key of keys) expect(messages[lang][key].trim(), `${lang}.${key}`).not.toBe('')
    expect(messages.zh.modelCardRevision).toContain('{revision}')
  })
})

describe('model settings draft', () => {
  let profiles: Profile[]
  let pending: ((value: CardAdvice) => void)[]
  const calls: [string, object | undefined][] = []

  beforeEach(() => {
    profiles = [chat(), chat('/models/Other', 'other/model')]
    pending = []
    calls.length = 0
    vi.stubGlobal('PJ', {})
    vi.stubGlobal('pjShown', () => false)
    vi.stubGlobal('abMixReady', () => false)
    vi.stubGlobal('ts', (text: string) => text)
    vi.stubGlobal('api', (url: string, body?: object) => {
      calls.push([url, body])
      if (url === '/api/model-options/suggest') return new Promise((resolve) => pending.push(resolve))
      return Promise.resolve({ profiles })
    })
  })
  afterEach(() => vi.unstubAllGlobals())

  async function opened() {
    const state = useModelOptions(() => 0)
    await nextTick()
    await Promise.resolve()
    expect(state.profile.value?.model).toBe('/models/Glimmer')
    return state
  }

  it('applies recommendations to the draft without touching explicit choices, and restores defaults', async () => {
    const state = await opened()
    state.change('temperature', 1.2)
    state.applyRecommendations()
    expect(state.draft.value).toEqual({ temperature: 1.2, top_p: 0.8 })
    expect(state.draft.value).not.toHaveProperty('top_k') // a suggestion is never applied in bulk
    state.reset({})
    expect(state.draft.value).toEqual({})
    expect(calls.filter(([url]) => url !== '/api/model-options')).toEqual([])
  })

  it('files a model card answer with the model it was asked for, even after switching', async () => {
    const state = await opened()
    const first = profileKey(profiles[0])
    const inspecting = state.inspect()
    expect(calls.at(-1)).toEqual(['/api/model-options/suggest', { model: '/models/Glimmer', op: 'chat/1' }])
    expect(state.inspecting.value).toBe(first)
    state.choose(profileKey(profiles[1]))
    pending[0]({
      repo: 'glimmer/chat',
      revision: 'a'.repeat(40),
      recommendations: { temperature: { value: 0.6, source: 'README.md', state: 'suggested' } },
    })
    await inspecting
    expect(state.inspecting.value).toBe('')
    expect(state.card.value).toBeUndefined() // not shown on the other model
    expect(state.cardAdvice.value.temperature).toBeUndefined()
    expect(state.draft.value).toEqual({}) // never applied by itself
    state.choose(first)
    expect(state.card.value?.revision).toBe('a'.repeat(40))
    expect(state.cardAdvice.value.temperature?.value).toBe(0.6)
  })

  it('drops an answer for a repository the model no longer names', async () => {
    const state = await opened()
    const inspecting = state.inspect()
    pending[0]({ repo: 'someone/else', revision: 'b'.repeat(40), recommendations: {} })
    await inspecting
    expect(state.card.value).toBeUndefined()
  })

  it('reports a failed inspection only on the model it was for', async () => {
    const state = await opened()
    vi.stubGlobal('api', () => Promise.reject(new Error('Set up a local AI agent in Models first.')))
    await state.inspect()
    expect(state.cardError.value).toBe('Set up a local AI agent in Models first.')
    state.choose(profileKey(profiles[1]))
    expect(state.cardError.value).toBe('')
  })

  it('offers no inspection without a repository', async () => {
    delete profiles[0].repo
    const state = await opened()
    await state.inspect()
    expect(calls.some(([url]) => url === '/api/model-options/suggest')).toBe(false)
  })
})
