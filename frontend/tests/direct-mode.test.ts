import { readFileSync } from 'node:fs'
import { createContext, runInContext } from 'node:vm'
import { expect, test, vi } from 'vitest'

// The editor's Direct button, with the server's answer given by the test.
const settings = readFileSync(
  new URL('../../src/kakapo/studio/editor/settings.js', import.meta.url),
  'utf8',
)

type Line = Record<string, unknown>
function editor(facts: Record<string, unknown>, sheets: Record<string, unknown> = {}) {
  const elements: Record<string, Record<string, unknown>> = {}
  const $ = (id: string) => (elements[id] ??= { options: [], style: '' })
  const noop = () => {}
  const context = createContext({
    INFO: { engine: 'Reader', speech: 'x', llm: true, facts },
    BUSY: false,
    STOP: false,
    $,
    t: (text: string, values: Record<string, unknown> = {}) =>
      text.replace(/\{(\w+)\}/g, (_, key) => String(values[key])),
    tn: (n: number, one: string, many: string) => (n === 1 ? one : many.replace('{n}', String(n))),
    toast: vi.fn(),
    api: vi.fn(async () => ({ sheets })),
    composingWords: new WeakSet(),
    ttsBody: (line: Line) => ({ ...line, res: null }),
    abChapterShown: () => true,
    bookContext: () => ({}),
    syncModel: async () => {},
    vox: () => !!facts.words,
    voxName: () => 'Reader',
    pref: () => 'clips',
    pct: String,
    fact: (key: string) => !!facts[key],
    setTool: noop,
    setProgress: noop,
    render: noop,
    chapter: [{ label: 'Ann', voice: 'Ann', text: 'Who is there?', mood: 'happy' }] as Line[],
  })
  const run = (code: string) => runInContext(code, context)
  run(settings + '\nshowStrength = showRefClips = showIdle = () => {}; const lines = () => chapter;')
  return { context, run, elements }
}
const sent = (context: ReturnType<typeof editor>['context']) =>
  context.api.mock.calls.map((call: unknown[]) => call[1])

test.each([
  [{ direct: 'words', words: true }, 'words'],
  [{ direct: 'clips', delivery: true, mood: true }, 'clips'],
  [{ direct: 'mood', mood: true }, 'mood'],
  [{ words: true }, 'words'], // a server that does not say
  [{ words: false }, 'clips'],
])('%o is directed by %s', async (facts, mode) => {
  const { context, run } = editor(facts)
  await run('directAll()')
  expect(sent(context)).toMatchObject([{ mode, nums: [1] }])
})

test('a mood reaches the line and is reported as one', async () => {
  const answer = {
    sheet: { mood: 'fearful' },
    mood: 'fearful',
    mood2: null,
    mood_mix: 0,
    mood_strength: 0.9,
    reason: 'mood',
  }
  const { context, run } = editor({ direct: 'mood', mood: true }, { 1: answer })
  await run('directAll()')
  expect(context.chapter[0]).toMatchObject({ mood: 'fearful', mstr: 0.9, words: null, delivery_id: null })
  expect(context.toast).toHaveBeenLastCalledWith(
    'Directed 1 line by mood; change it in the inspector',
    5000,
  )
})

test('a model without direction is said so, and nothing is asked or changed', async () => {
  const { context, run } = editor({ direct: '' })
  const before = { ...context.chapter[0] }
  await run('directAll()')
  expect(context.api).not.toHaveBeenCalled()
  expect(context.toast).toHaveBeenCalledWith(
    'Reader takes no direction: it speaks each line in its own way.',
    5000,
  )
  expect(context.chapter[0]).toEqual(before)
  expect(run('BUSY')).toBe(false)
})

test('the Direction setting shows a menu only where there is one', () => {
  for (const [facts, shown] of [
    [{ direct: 'clips' }, true],
    [{ direct: 'words', words: true }, true],
    [{ direct: 'mood' }, false],
    [{ direct: '' }, false],
  ] as const) {
    const { run, elements } = editor(facts)
    run('showDirectMode()')
    expect(elements.dirkv.style).toBe(shown ? '' : 'display:none')
    expect(elements['m-direct-help'].textContent).toBeTruthy()
  }
})
