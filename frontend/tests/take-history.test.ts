import { readFileSync } from 'node:fs'
import { createContext, runInContext } from 'node:vm'
import { expect, test, vi } from 'vitest'

const editor = readFileSync(
  new URL('../../src/kakapo/studio/editor/takes.js', import.meta.url),
  'utf8',
)
const line = (text: string, path: string) => ({
  text,
  voice: 'Nora',
  res: { path, url: '/audio?path=' + path },
})

async function recording() {
  const addEventListener = () => {}
  const sheet = { hidden: true, addEventListener }
  const first = line('Here.', 'first.wav')
  let reply!: (value: unknown) => void
  const delayed = new Promise((resolve) => {
    reply = resolve
  })
  const state = {
    draft: [first],
    api: vi.fn(() => delayed),
    playUrl: vi.fn(),
    toast: vi.fn(),
    render: vi.fn(),
    watchProgress: vi.fn(),
    pref: () => '',
    $: () => sheet,
    PLAYER: { addEventListener },
    addEventListener,
    t: String,
    esc: String,
    N_: String,
    tj: (parts: string[]) => parts.join(', '),
    setInterval: vi.fn(() => 8),
    clearInterval: vi.fn(),
  }
  const context = createContext(state)
  const run = (code: string) => runInContext(code, context)
  await run(
    editor +
      `
    const lines = () => draft;
    EDINFO = {};
    edShow = () => { $('editsheet').hidden = false };
    edHide = () => { $('editsheet').hidden = true; if (!ED.busy) ED = null };
    edTitle = renderEdit = () => {};
    openEdit(0)
  `,
  )
  const finish = () =>
    reply({ target_text: 'Edited.', path: 'edited.wav', url: '/audio?path=edited.wav', dur: 1, secs: 1 })
  return { run, first, state, finish }
}

test.each(['replace', 'rewrite', 'retake'])(
  'an arriving recording edit preserves a newer %s',
  async (action) => {
    const { state, first, run, finish } = await recording()
    const job = run('edApply()')
    expect(state.api).toHaveBeenCalledOnce()
    if (action === 'replace') state.draft = [line('Other chapter.', 'other.wav')]
    if (action === 'rewrite') first.text = 'My rewrite.'
    if (action === 'retake') first.res = line(first.text, 'newer.wav').res
    const kept = state.draft[0],
      { text, res } = kept
    finish()
    await job
    expect(state.draft[0]).toMatchObject({ text, res })
    expect(run('ED?.busy')).toBeFalsy()
    expect(first).toMatchObject({ busy: false, editing: false })
    expect(state.playUrl).not.toHaveBeenCalled()
    expect(state.clearInterval).toHaveBeenCalledWith(8)
  },
)

test('an abandoned preview stays out of the next chapter', async () => {
  const { state, run, finish } = await recording()
  const job = run('edApply(true)')
  run('edHide()')
  state.draft = [line('Other chapter.', 'other.wav')]
  finish()
  await job
  expect(state.playUrl).not.toHaveBeenCalled()
  expect(run('edPreviewOk()')).toBe(false)
  expect(state.draft[0].text).toBe('Other chapter.')
})

test('the original and adjusted recordings remain selectable after a successful edit', async () => {
  const { state, run, first, finish } = await recording()
  const job = run('edApply()')
  finish()
  await job
  expect(first).toMatchObject({ text: 'Edited.', res: { path: 'edited.wav' } })
  expect(state.playUrl).toHaveBeenCalledWith('/audio?path=edited.wav', 0)
  await run('openEdit(0)')
  run('edUse(0)')
  expect(first).toMatchObject(line('Here.', 'first.wav'))
  run('edUse(1)')
  expect(first).toMatchObject(line('Edited.', 'edited.wav'))
})

test('keeping an audition closes cleanly and never starts another edit', async () => {
  const { state, run, first, finish } = await recording()
  const job = run('edApply(true)')
  finish()
  await job
  expect(first.text).toBe('Here.')
  await run('edApply()')
  expect(first).toMatchObject(line('Edited.', 'edited.wav'))
  expect(run('ED')).toBeNull()
  expect(state.api).toHaveBeenCalledOnce()
})

test('stopping an edit wins even when the worker returns a result', async () => {
  const { state, run, first, finish } = await recording()
  const job = run('edApply()')
  const stop = run('edApply()')
  finish()
  await Promise.all([job, stop])
  expect(first).toMatchObject({ ...line('Here.', 'first.wav'), busy: false })
  expect(state.playUrl).not.toHaveBeenCalled()
  expect(state.api).toHaveBeenCalledTimes(2)
})

test('a revised script invalidates a prepared preview even at the same path', async () => {
  const { run, first, finish } = await recording()
  const job = run('edApply(true)')
  finish()
  await job
  expect(run('edPreviewOk()')).toBe(true)
  first.text = 'A later correction.'
  expect(run('edPreviewOk()')).toBe(false)
  run('edKeepPreview()')
  expect(first).toMatchObject(line('A later correction.', 'first.wav'))
})

test('incomplete history never erases the current take or the saved draft', async () => {
  const { state, run, first } = await recording()
  run('edHide()')
  const damaged = [null, { text: 'old' }]
  Object.assign(first, { takes: damaged })
  expect(run('edTakes(draft[0])')[0].text).toBe('Here.')
  await run('openEdit(0)')
  expect(run('ED')).toBeNull()
  expect(first).toMatchObject({ ...line('Here.', 'first.wav'), takes: damaged })
  expect(state.toast).toHaveBeenCalled()
  expect(state.api).not.toHaveBeenCalled()
})

test('an unavailable historical file cannot replace the current playable take', async () => {
  const { run, first } = await recording()
  run("edTakes(draft[0]).push({text:'Old',res:{path:'missing.wav'}}); edUse(1)")
  expect(first).toMatchObject(line('Here.', 'first.wav'))
})
