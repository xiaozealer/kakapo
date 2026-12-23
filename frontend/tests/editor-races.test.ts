import { readFileSync } from 'node:fs'
import { createContext, runInContext } from 'node:vm'
import { expect, test, vi } from 'vitest'

// Exercise the same callbacks the legacy editor and Vue share. A deferred
// request gives us the precise gap where the author changes a line or chapter.
const scripts = (names: string[]) =>
  names
    .map((name) =>
      readFileSync(new URL('../../src/kakapo/studio/editor/' + name + '.js', import.meta.url), 'utf8'),
    )
    .join('\n')
const editor = scripts(['chapter-save', 'compose', 'playback', 'settings', 'books'])
const transport = scripts(['projects', 'chapter-timeline', 'player'])

type Line = { text: string; words?: string; res?: { path: string } | null; directing?: boolean }
function deferred() {
  let reply!: (value: unknown) => void
  const delayed = new Promise((resolve) => {
    reply = resolve
  })
  return { reply, delayed }
}
function fixture() {
  const { reply, delayed } = deferred()
  const api = vi.fn(() => delayed)
  const source = { value: 'A new scene.' }
  const split = { disabled: false }
  const noop = () => {}
  const fields = { options: [], dataset: {}, addEventListener: noop, querySelector: noop }
  const state = {
    MODE: 'own' as 'own' | 'book',
    OWNCH: { chapter: { n: 1 } },
    BUSY: false,
    STOP: false,
    INFO: { voices: ['Ann'], speech: 'local' },
    LINES: { own: [] as Line[], book: [] as Line[] },
    SEL: { own: 0, book: 0 },
    $: (id: string) => (id === 'src' ? source : id === 'split' ? split : fields),
    t: String,
    tn: String,
    esc: String,
    toast: vi.fn(),
    vox: () => true,
    voxName: noop,
    fact: noop,
    pct: noop,
    pref: noop,
    render: noop,
    renderSide: noop,
    AbortController,
    renderInspector: noop,
    linesChanged: vi.fn(),
    updateRow: noop,
    stale: (i: number) => {
      state.LINES.own[i].res = null
    },
    isW: (sheet?: { words?: string }) => typeof sheet?.words === 'string',
    api,
    clearTimeout,
    abUrl: () => '/lines',
    abChanged: noop,
    abChapterShown: () => true,
    useReadySpeech: async () => true,
    needKinds: vi.fn(),
    ownProfiles: noop,
    genAllTool: noop,
    batchSize: () => 1,
    ttsBody: (line: Line) => ({ text: line.text, words: line.words }),
    fetch: vi.fn(async (_url: string, _options: { body: string }) => Response.json({})),
    genGroup: vi.fn((indices: number[]) =>
      indices.map((i) => Promise.resolve((state.LINES.own[i].res = { path: 'made.wav' }))),
    ),
    allMade: () => false,
    abTodo: () => [],
  }
  const context = createContext(state)
  const run = (code: string) => runInContext(code, context)
  run(
    editor +
      `
    const lines = () => LINES[MODE];
    const abBook = () => MODE === "own" ? OWNCH : BOOKCH;
    showTitle = setTool = syncModel = setProgress = setMode = () => {};
  `,
  )
  return {
    state,
    run,
    reply,
    source,
    split,
    wait: () => vi.waitFor(() => expect(api).toHaveBeenCalledOnce()),
  }
}

test('an unfinished split cannot replace another chapter or start generating it', async () => {
  const { state, run, reply, source, split, wait } = fixture()
  const job = run('genAll()')
  await wait()
  expect(split.disabled).toBe(true)
  expect(await run('split()')).toBe(false)
  state.OWNCH = { chapter: { n: 2 } }
  source.value = 'Chapter two'
  const kept = [{ text: 'A finished line', res: { path: 'keep.wav' } }, { text: 'A draft' }]
  state.LINES.own = kept
  reply({ method: 'script', lines: [{ text: 'A new scene.' }] })
  await job
  expect(state.LINES.own).toBe(kept)
  expect(state.genGroup).not.toHaveBeenCalled()
  expect(split.disabled).toBe(false)
})

test.each(['source', 'take'])('a new %s wins over a late split on the same chapter', async (change) => {
  const { state, run, reply, source } = fixture()
  const line = { text: 'Keep this.', res: { path: 'my-take.wav' } }
  state.LINES.own = [line]
  const job = run('split()')
  if (change === 'source') source.value = 'Revised source'
  else line.res = { path: 'revised.wav' }
  reply({ method: 'script', lines: [{ text: 'Old scene.' }] })
  expect(await job).toBe(false)
  expect(state.LINES.own[0]).toBe(line)
})

test('an unchanged source still splits and generates exactly once', async () => {
  const { state, run, reply, wait } = fixture()
  const job = run('genAll()')
  await wait()
  reply({ method: 'script', lines: [{ text: 'A new scene.' }] })
  await job
  expect(state.genGroup).toHaveBeenCalledExactlyOnceWith([0])
  expect(state.LINES.own[0].res?.path).toBe('made.wav')
  expect(state.BUSY).toBe(false)
})

test('a late model check cannot open setup or auto-generate for a replacement chapter', async () => {
  const { state, run, reply, wait } = fixture()
  const job = run('useReadySpeech=api; genAll()')
  await wait()
  state.OWNCH = { chapter: { n: 2 } }
  state.LINES.own = [{ text: 'New page' }]
  reply(false)
  await job
  expect(state.needKinds).not.toHaveBeenCalled()
  expect(state.genGroup).not.toHaveBeenCalled()
})

test('Mandarin composition stays local until committed and undo restores the untouched take', async () => {
  const { run, state, wait, reply } = fixture()
  const line = { text: '快走。', words: '温柔', res: { path: 'keep.wav' } }
  state.LINES.own = [line]
  const field = Object.assign(new EventTarget(), { value: '温柔', isConnected: true })
  const directing = run('directLine(0)')
  await wait()
  run('bindWords')(field, 0)
  field.dispatchEvent(new Event('compositionstart'))
  field.value = 'qing'
  field.dispatchEvent(new Event('input'))
  reply({ sheets: { 1: { words: 'old suggestion' } } })
  await directing
  expect(line.words).toBe('温柔')
  expect(state.linesChanged).not.toHaveBeenCalled()
  field.value = '（轻声，\n放慢）'
  field.dispatchEvent(new Event('compositionend'))
  expect(line.words).toBe('轻声， 放慢')
  expect(line.res).toBeNull()
  expect(field.value).toBe('（轻声，\n放慢）')
  field.value = '温柔'
  field.dispatchEvent(new Event('input'))
  expect(line.words).toBe('温柔')
  expect(line.res).toEqual({ path: 'keep.wav' })
  expect(state.linesChanged).toHaveBeenCalledTimes(2)
})

test.each(['directLine(0)', 'directAll()'])(
  '%s preserves direction and takes edited after dispatch',
  async (action) => {
    const { state, run, reply, wait } = fixture()
    const lines = (state.LINES.own = [
      { text: 'Hello.', words: 'bright', res: { path: 'first.wav' } },
      { text: 'Goodbye.' },
    ])
    const job = run(action)
    await wait()
    Object.assign(lines[0], { words: 'my edit', res: { path: 'chosen.wav' } })
    const old = { words: 'outdated', sheet: { words: 'outdated' } }
    reply({ sheets: action === 'directAll()' ? { 1: old, 2: { words: 'warm' } } : { 1: old } })
    await job
    expect(lines[0]).toMatchObject({ words: 'my edit', res: { path: 'chosen.wav' } })
    expect(state.LINES.own[0].directing).toBeFalsy()
    if (action === 'directAll()') expect(lines[1].words).toBe('warm')
    expect(state.BUSY).toBe(false)
  },
)

test('a same-chapter reload cannot replace an edit saved while its GET was pending', async () => {
  const { state, run, reply, wait } = fixture()
  state.MODE = 'book'
  state.LINES.book = [{ text: 'first' }, { text: 'second' }]
  const result = { book: { id: 'b' }, chapter: { n: 1 }, lines: structuredClone(state.LINES.book) }
  const job = run(`
    BOOK = {id:'b'};
    BOOKCH = {book:BOOK,chapter:{n:1}};
    bookWriter=chapterWriter(BOOKCH,'book',bookSaved);
    openChapter('b',1)
  `)
  await wait()
  state.LINES.book[0].text = 'edit in flight'
  reply(result)
  await job
  expect(state.LINES.book[0].text).toBe('edit in flight')
  state.LINES.book[1].text = 'later edit'
  expect(await run('flushChapter()')).toBe(true)
  expect(JSON.parse(state.fetch.mock.calls.at(-1)![1].body).lines).toMatchObject([
    { text: 'edit in flight' },
    { text: 'later edit' },
  ])
})

function timeline() {
  const noop = () => {}
  const { reply, delayed } = deferred()
  const request = vi.fn(() => delayed)
  const state = {
    MODE: 'own',
    OWNCH: { book: { id: 'own' }, chapter: { n: 1 } },
    SEL: { own: 0 },
    AB: { open: true, pid: null, lay: { lines: [{ start_s: 4 }, { start_s: 7 }] } },
    rows: [{ res: { url: 'first.wav' } }, { res: { url: 'second.wav' } }],
    document: { body: { matches: () => false, classList: { contains: () => false } } },
    $: () => ({ addEventListener: noop }),
    t: String,
    EventTarget,
    FormData,
    pjContext: noop,
    pjDropZone: noop,
    pjOnResize: noop,
    pjPause: noop,
    pjRender: noop,
    pjCtx: () => ({ state: 'running' }),
    isPlaying: () => false,
    toast: vi.fn(),
    fetch: vi.fn((_url: string, _init: RequestInit) => delayed),
    request,
    audible: vi.fn(),
    reload: vi.fn(),
    pjIntent: vi.fn(),
    pjIntents: request,
  }
  const context = createContext(state)
  const run = (code: string) => runInContext(code, context)
  run(
    transport +
      `
    const lines=()=>rows;
    PJ.id='A';
    pjApi=request;
    pjLoad=reload;
    gen=i=>rows[i].res;
    lineLevels=()=>null;
    playUrl=audible;
  `,
  )
  function switchProject() {
    state.document.body.matches = state.document.body.classList.contains = () => true
    run("Object.assign(PJ,{id:'B',p:{id:'B'},sel:'current',busy:'working'});PLAYER.pause()")
  }
  return { state, reply, run, switchProject }
}

test('a dropped batch always imports in the original project without changing the next selection', async () => {
  const { state, reply, run, switchProject } = timeline()
  const job = run("pjImport(['file1','file2'])")
  switchProject()
  reply({ ok: true, json: async () => ({ clip: { id: 'imported' } }) })
  await job
  expect(state.fetch.mock.calls.map(([url]) => url)).toEqual([
    '/api/projects/A/import',
    '/api/projects/A/import',
  ])
  expect(run('PJ.sel')).toBe('current')
  expect(run('PJ.busy')).toBe('working')
  expect(state.reload).not.toHaveBeenCalled()
})

test('a late Add sound response cannot install a chapter as the active project', async () => {
  const { state, reply, run, switchProject } = timeline()
  const job = run("abImport('music',['file'])")
  switchProject()
  reply({ id: 'A', tracks: [{ id: 'bed', kind: 'music' }] })
  await job
  expect(run('PJ.p.id')).toBe('B')
  expect(state.AB.pid).toBeNull()
  expect(state.fetch).not.toHaveBeenCalled()
})

test('loading a new soundtrack keeps the placement of the selected line at drop time', async () => {
  const { state, reply, run } = timeline()
  state.fetch.mockResolvedValue(Response.json({ clip: { id: 'music' } }))
  const job = run("abImport('music',['file'])")
  state.SEL.own = 1
  reply({
    id: 'extras',
    tracks: [
      { id: 'existing', kind: 'music', layout: 'anchored', clips: ['c1'] },
      { id: 'protected', kind: 'music', layout: 'anchored', clips: [], locked: true },
      { id: 'bed', kind: 'music', layout: 'anchored', clips: [] },
    ],
  })
  await job
  const [url, init] = state.fetch.mock.calls[0]
  expect(url).toBe('/api/projects/extras/import')
  expect((init.body as FormData).get('start_s')).toBe('4')
  expect((init.body as FormData).get('track')).toBe('bed')
})

test('a delayed task menu cannot attach to another project', async () => {
  const { state, reply, run, switchProject } = timeline()
  const job = run("abIntent('add-music',{track:'bed',at:2})")
  expect(state.pjIntents).toHaveBeenCalledOnce()
  switchProject()
  reply([])
  await job
  expect(state.pjIntent).not.toHaveBeenCalled()
})

test.each(['gen', 'lineLevels'])(
  'a project switch during %s cancels deferred chapter playback',
  async (stage) => {
    const { state, reply, run, switchProject } = timeline()
    const job = run(stage + '=request;play(0)')
    await vi.waitFor(() => expect(state.request).toHaveBeenCalledOnce())
    switchProject()
    reply(stage === 'gen' ? state.rows[0].res : null)
    await job
    expect(state.audible).not.toHaveBeenCalled()
  },
)

test('a later play request wins while the earlier line is being generated', async () => {
  const { state, reply, run } = timeline()
  const slow = run('gen=i=>i ? rows[i].res : request();play(0)')
  await run('play(1)')
  reply(state.rows[0].res)
  await slow
  expect(state.audible).toHaveBeenCalledExactlyOnceWith('second.wav', 1, undefined, { db: 0 })
})
