import { afterEach, expect, test, vi } from 'vitest'
import { timelineCommands } from '../src/actions/timeline'
import { reviewCommands } from '../src/actions/review'
import type { Command } from '../src/api/commands'
import type { Context, Reply } from '../src/features/assistant/protocol'

function reply(action: string, commandArgs: unknown): Reply {
  return { action, commandArgs, title: '', detail: '', scope: '', used: 'rules' }
}

function install(globals: Record<string, unknown>) {
  for (const [key, value] of Object.entries(globals)) vi.stubGlobal(key, value)
}

function menu(ctx: Context) {
  const commands = new Map<string, Command>()
  timelineCommands(ctx, commands)
  return commands
}

function project() {
  const PJ = { id: 'p-123abc', p: {}, sel: 'selected', t: 2, job: null as object | null }
  const toast = vi.fn()
  install({
    PJ,
    toast,
    pjShown: () => true,
    pjUnsavedText: () => false,
    pjJobHere: () => PJ.job,
    pjLoad: vi.fn(),
    pjShowJob: vi.fn(),
  })
  const commands = (change: Partial<Context> = {}) =>
    menu({ workspace: 'timeline', lang: 'en', project: PJ.id, ...change })
  return { PJ, toast, commands }
}

afterEach(() => {
  vi.unstubAllGlobals()
})

test('a delayed file grant is tied to the reviewed timeline, track and insertion time', () => {
  const { PJ, toast, commands } = project()
  const track = { id: 'effects', layout: 'anchored', locked: false }
  const input = { click: vi.fn(), files: [{}], onchange: () => {} }
  const pjImport = vi.fn()
  install({
    document: { createElement: () => input },
    PJ_ACCEPT: 'audio/*',
    pjTracks: () => [track],
    pjImport,
  })
  const args = { revision: 'a'.repeat(64), start: 2.5, track: track.id }
  const choose = (fields: object = {}) =>
    commands().get('project_handoff')!.forProposal!(reply('import_media', { ...args, ...fields }))
  expect(choose({ start: Number.NaN })).toBeUndefined()
  expect(choose({ revision: 'anything' })).toBeUndefined()
  track.locked = true
  expect(choose()).toBeUndefined()
  track.locked = false
  choose()!.run()
  expect(input.click).toHaveBeenCalledOnce()
  expect(pjImport).not.toHaveBeenCalled()
  PJ.p = {}
  input.onchange()
  expect(pjImport).not.toHaveBeenCalled()
  expect(toast).toHaveBeenCalledOnce()
  choose()!.run()
  input.onchange()
  expect(pjImport).toHaveBeenCalledOnce()
  expect(pjImport).toHaveBeenCalledWith(input.files, track.id, 2.5, args.revision)
})

test('cancelling requires a separate confirmation for the same running task', async () => {
  const { PJ, toast, commands } = project()
  const pjStopJob = vi.fn()
  const ask = vi.fn().mockResolvedValue(true)
  install({ ask, pjStopJob })
  const cancel = () => commands().get('cancel_project_job')
  expect(cancel()).toBeUndefined()
  PJ.job = {}
  const first = cancel()!
  ask.mockResolvedValueOnce(false)
  await first.run()
  expect(pjStopJob).not.toHaveBeenCalled()
  const pending = first.run()
  PJ.job = {}
  expect(cancel()!.guard).not.toEqual(first.guard)
  await pending
  expect(pjStopJob).not.toHaveBeenCalled()
  expect(toast).toHaveBeenCalledOnce()
  await cancel()!.run()
  expect(pjStopJob).toHaveBeenCalledOnce()
})

test('take and script changes invalidate auditions and already opened generation plans', async () => {
  const { PJ, commands } = project()
  const clip = { kind: 'speech', payload: { text: 'Now.' }, takes: ['one', 'two'] }
  const track = { locked: false, hidden: false }
  const showPlan = vi.fn()
  const pjRunPlan = vi.fn()
  const pjAudition = vi.fn()
  install({
    pjClip: () => clip,
    pjTrackOf: () => track,
    pjTake: () => clip.takes[0],
    pjClipBusy: () => false,
    pjHeard: () => undefined,
    showPlan,
    pjRunPlan,
    pjAudition,
  })
  const controls = () => commands({ clip: PJ.sel })
  const plan = 'open_regenerate_speech_plan'
  const before = controls()
  before.get(plan)!.run()
  const [steps, confirm] = showPlan.mock.calls[0]
  expect(steps).toEqual([expect.objectContaining({ clip: PJ.sel, op: 'speak/1' })])
  clip.takes.reverse()
  for (const key of ['audition_project_take', 'audition_project_take_1', plan])
    expect(controls().get(key)!.guard).not.toEqual(before.get(key)!.guard)
  await expect(confirm(steps)).rejects.toThrow('clip changed')
  clip.takes.reverse()
  clip.payload.text = 'Later.'
  await expect(confirm(steps)).rejects.toThrow('clip changed')
  expect(pjRunPlan).not.toHaveBeenCalled()
  track.locked = true
  expect(controls().has(plan)).toBe(false)
  controls().get('audition_project_take')!.run()
  expect(pjAudition).toHaveBeenCalledWith('one')
  track.hidden = true
  expect(controls().has('audition_project_take')).toBe(false)
  expect(commands({ clip: 'different' }).has(plan)).toBe(false)
  expect(commands({ dirty: true }).size).toBe(0)
})

test('phrase staging stays attached to the selected chapter, line and take through model setup', () => {
  const ch = { book: { id: 'book' }, chapter: { n: 2, locked: false } }
  const row = { id: 'line', key: 'take', text: '漫天飞雪。', res: { path: 'first.wav' } }
  const edStagePhrase = vi.fn()
  install({
    MODE: 'book',
    SEL: { book: 0 },
    BUSY: false,
    BJOB: null,
    abBook: () => ch,
    abChapterShown: () => true,
    abClipSel: () => false,
    abUrl: () => '/review',
    lines: () => [row],
    edIsOpen: () => false,
    edStagePhrase,
  })
  const args = {
    line: 1,
    lineId: row.id,
    takeKey: row.key,
    text: row.text,
    edit: { kind: 'replace', start: 2, end: 4, text: '大雨' },
  }
  const stage = (extra: object = {}) =>
    menu({ workspace: 'script', lang: 'zh', book: 'book', chapter: 2, line: 1 }).get('line_phrase_handoff')!
      .forProposal!(reply('edit_line_phrase', { ...args, ...extra }))
  expect(stage({ lineId: 'moved' })).toBeUndefined()
  expect(stage({ takeKey: 'new' })).toBeUndefined()
  expect(stage({ edit: { ...args.edit, end: 200 } })).toBeUndefined()
  const review = () => {
    const controls = new Map<string, Command>()
    reviewCommands({ workspace: 'script', lang: 'en', book: 'book', chapter: 2, line: 1 }, controls)
    return controls
  }
  const action = stage()!
  expect(JSON.stringify([action, ...review()])).not.toContain('first.wav')
  expect(review().get('compare_performances')?.guard).toBe(action.guard)
  expect(edStagePhrase).not.toHaveBeenCalled()
  action.run()
  expect(edStagePhrase).toHaveBeenCalledWith(0, row.text, args.edit, expect.any(Function))
  const check = edStagePhrase.mock.calls[0][3]
  expect(check()).toBe(true)
  ch.chapter.locked = true
  expect(check()).toBe(false)
  expect(stage()).toBeUndefined()
  ch.chapter.locked = false
  row.res.path = 'next.wav'
  expect(check()).toBe(false)
  expect(review().get('estimate_performance')!.guard).not.toEqual(action.guard)
  expect(stage()!.guard).not.toEqual(action.guard)
  row.res.path = 'first.wav'
  const restored = stage()!
  expect(restored.guard).not.toBe(action.guard)
  expect(check()).toBe(false)
  expect(review().get('compare_performances')!.guard).toBe(restored.guard)
  ch.chapter.n = 3
  expect(stage()).toBeUndefined()
})

test('an export can open only the reviewed source project still listed in Studio', () => {
  const item = { id: 'x-123456789abc', bytes: 123, made: 12, project: 'p-123abc', kind: 'project' }
  const args = { mode: 'source', id: item.id, bytes: item.bytes, made: item.made, source: item.project }
  const openProject = vi.fn()
  const PJ = { list: [{ id: item.project }, { id: 'p-other' }] }
  install({ EX: {}, PJ, exShown: () => true, exFind: () => item, openProject })
  const source = () =>
    menu({ workspace: 'exports', lang: 'en' }).get('export_handoff')!.forProposal!(
      reply('open_export', args),
    )
  source()!.run()
  expect(openProject).toHaveBeenCalledWith(item.project)
  item.project = 'p-other'
  expect(source()).toBeUndefined()
  item.project = args.source
  item.bytes++
  expect(source()).toBeUndefined()
  item.bytes--
  PJ.list = []
  expect(source()).toBeUndefined()
  expect(openProject).toHaveBeenCalledOnce()
})
