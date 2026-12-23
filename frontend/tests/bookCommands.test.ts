import { afterEach, expect, test, vi } from 'vitest'
import { reports } from '../src/features/production/inbox'
import { bookCommands, canChangeLine } from '../src/actions/book'
import type { Command } from '../src/api/commands'
import type { Context } from '../src/features/assistant/protocol'

const ctx: Context = { workspace: 'script', lang: 'en', book: 'test', chapter: 2 }

function editor() {
  const rows = [{ res: { path: 'local' }, approved: false, locked: false, busy: false }]
  const click = vi.fn()
  const focus = vi.fn()
  const queue = vi.fn()
  const state = { complete: false, running: false, modal: false, visible: true }
  const el = {
    getClientRects: () => (state.visible ? [1] : []),
    matches: () => false,
    closest: () => null,
    click,
    focus,
  }
  const globals = {
    MODE: 'book',
    SEL: { book: 0 },
    BUSY: false,
    BJOB: null,
    abBook: () => ({ book: { id: 'test' }, chapter: { n: 2 } }),
    abChapterShown: () => true,
    abClipSel: () => false,
    abUrl: () => '/chapter/review',
    lines: () => rows,
    bookJobHere: () => state.running,
    allMade: () => state.complete,
    bookRemaining: queue,
    bookSplit: vi.fn(),
    bookResplit: vi.fn(),
    bookDirect: vi.fn(),
    document: { querySelector: () => state.modal, querySelectorAll: () => [el] },
    getComputedStyle: () => ({ visibility: 'visible' }),
  }
  for (const [key, value] of Object.entries(globals)) vi.stubGlobal(key, value)
  function commands(change: Partial<Context> = {}) {
    const menu = new Map<string, Command>()
    bookCommands({ ...ctx, ...change }, menu)
    return menu
  }
  return { rows, commands, state, click, queue, focus }
}

afterEach(() => {
  vi.unstubAllGlobals()
  reports.value.clear()
})

test('separate IDs for missing audio, rerender, queue and stop', () => {
  const { commands, state, click, queue } = editor()
  expect(commands().has('generate_missing_lines')).toBe(true)
  expect(commands().has('regenerate_all_lines')).toBe(false)
  expect(commands({ enhance: 'book' }).has('generate_missing_lines')).toBe(false)
  commands({ enhance: 'book' }).get('queue_book_chapters')?.run()
  expect(queue).toHaveBeenCalledOnce()
  expect(click).not.toHaveBeenCalled()
  state.complete = true
  expect(commands().has('generate_missing_lines')).toBe(false)
  expect(commands().has('regenerate_all_lines')).toBe(true)
  vi.stubGlobal('BJOB', { state: 'running', book: 'test', chapter: 2 })
  state.running = true
  expect([...commands().keys()].sort()).toEqual(['pause_chapter_job', 'stop_chapter_job'])
  state.running = false
  vi.stubGlobal('BJOB', { state: 'running', book: 'other', chapter: 2 })
  expect(commands().size).toBe(0)
})

test('scope, dirty state, hidden controls, modal and protected lines block generation', () => {
  const { commands, state, rows } = editor()
  for (const context of [
    { direct: true },
    { project: 'other' },
    { chapter: 4 },
    { dirty: true },
    { line: 2 },
    { rangeStart: 0 },
  ])
    expect(commands(context).size).toBe(0)
  expect(commands({ line: 1 }).has('direct_all_lines')).toBe(false)
  expect(commands({ line: 1 }).has('edit_line_delivery')).toBe(true)
  rows[0].approved = true
  expect([...commands({ line: 1 }).keys()]).toEqual(['show_current_script_line'])
  expect(commands({ playheadLine: 1 }).has('show_current_script_line')).toBe(true)
  expect(commands({ line: 1, workspace: 'review' }).has('show_current_script_line')).toBe(false)
  expect(commands().has('regenerate_all_lines')).toBe(false)
  expect(commands().has('direct_all_lines')).toBe(false)
  rows[0].approved = false
  state.visible = false
  expect(commands().has('generate_missing_lines')).toBe(false)
  expect(commands({ line: 1 }).has('show_current_script_line')).toBe(false)
  state.modal = true
  expect(commands().size).toBe(0)
})

test('the host and chapter actions protect reviewed takes and bind fixes to matching paths', () => {
  const { commands, rows } = editor()
  const line = () => commands({ line: 1 })
  const same = { id: null, key: null, path: 'local' }
  const entry = {
    row: { ...same, index: 0, state: 'checked' as const, ignored: false, locked: false },
    source: { ...same, text: 'Good evening.', role: 'NARRATOR' },
    kept: false,
  }
  reports.value.set('/chapter/review', { title: 'Check', targets: {}, complete: true, entries: [entry] })
  expect(canChangeLine(0)).toBe(true)
  expect(canChangeLine(1)).toBe(false)
  expect(line().has('ignore_line_finding')).toBe(true)
  expect(line().has('preview_line_fix')).toBe(true)
  entry.row.ignored = true
  expect(canChangeLine(0)).toBe(false)
  expect([...line().keys()]).toEqual(['show_current_script_line', 'reopen_line_finding'])
  entry.row.ignored = false
  entry.kept = true
  expect(canChangeLine(0)).toBe(false)
  expect([...line().keys()]).toEqual(['show_current_script_line'])
  expect(commands().has('generate_missing_lines')).toBe(false)
  entry.kept = false
  entry.row.locked = true
  expect(canChangeLine(0)).toBe(false)
  expect([...line().keys()]).toEqual(['show_current_script_line'])
  entry.row.locked = false
  rows[0].res.path = 'new-take'
  expect(line().has('preview_line_fix')).toBe(false)
  expect(line().has('ignore_line_finding')).toBe(false)
  rows[0].busy = true
  expect(canChangeLine(0)).toBe(false)
  expect([...line().keys()]).toEqual(['show_current_script_line', 'cancel_line_generation'])
})

test('removal requires a revision, the expected family and the same chapter at invocation', () => {
  const { commands, rows } = editor()
  const ch = { book: { id: 'test' }, chapter: { n: 2 } }
  const remove = vi.fn()
  vi.stubGlobal('abBook', () => ch)
  vi.stubGlobal('bookDelete', remove)
  const stamp = 'a'.repeat(64)
  const reply = {
    title: 'Review',
    detail: '',
    scope: '',
    used: 'model' as const,
    action: 'delete_book',
    command: 'confirm_book_removal',
    commandArgs: { editorRevision: stamp },
  }
  const get = (context: Partial<Context> = {}) => commands(context).get('confirm_book_removal')
  expect(get({ line: 1 })).toBeUndefined()
  expect(get({ enhance: 'chapter' })).toBeUndefined()
  const command = get()
  expect(command?.proposalOnly).toBe(true)
  expect(command?.forProposal?.({ ...reply, action: 'delete_personal_chapter' })).toBeUndefined()
  expect(command?.forProposal?.({ ...reply, commandArgs: {} })).toBeUndefined()
  const guarded = command?.forProposal?.(reply)
  expect(remove).not.toHaveBeenCalled()
  guarded?.run()
  expect(remove).toHaveBeenCalledWith('test', stamp)
  rows[0].locked = true
  guarded?.run()
  expect(remove).toHaveBeenCalledOnce()
  rows[0].locked = false
  vi.stubGlobal('abBook', () => ({ ...ch }))
  guarded?.run()
  expect(remove).toHaveBeenCalledOnce()
})

test('a kept take allows a scoped queue of other chapters, never the protected chapter or a locked book', async () => {
  const { commands, queue } = editor()
  const ch = { book: { id: 'test', locked: false }, chapter: { n: 2 } }
  vi.stubGlobal('abBook', () => ch)
  const same = { id: null, key: null, path: 'local' }
  reports.value.set('/chapter/review', {
    title: 'Check',
    targets: {},
    complete: true,
    entries: [
      {
        row: { ...same, index: 0, state: 'checked', ignored: false, locked: false },
        source: { ...same, text: 'Good evening.', role: 'NARRATOR' },
        kept: true,
      },
    ],
  })
  const reply = {
    title: 'Queue',
    detail: '',
    scope: '',
    used: 'rules' as const,
    action: 'chapter_queue_plan',
    command: 'queue_book_chapters',
    chapters: [1, 3],
    queueRevision: 'e'.repeat(64),
  }
  const menu = commands({ enhance: 'book' })
  expect(menu.has('confirm_book_removal')).toBe(false)
  const command = menu.get('queue_book_chapters')
  expect(command?.proposalOnly).toBe(true)
  command?.run()
  expect(queue).not.toHaveBeenCalled()
  expect(command?.forProposal?.({ ...reply, chapters: [1, 2] })).toBeUndefined()
  const proposed = command?.forProposal?.(reply)
  proposed?.run()
  expect(queue).toHaveBeenCalledWith({
    chapters: [1, 3],
    queueRevision: reply.queueRevision,
    check: expect.any(Function),
  })
  const { check } = queue.mock.calls[0][0]
  const fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => reply })
  vi.stubGlobal('fetch', fetch)
  expect(await check()).toBe(true)
  const pending = check()
  ch.book.locked = true
  expect(await pending).toBe(false)
  proposed?.run()
  expect(queue).toHaveBeenCalledOnce()
  expect(commands().has('queue_book_chapters')).toBe(false)
  expect(commands().has('pick_backing_audio')).toBe(false)
})

test('backing picker binds the requested role and line, rechecking after native file selection', async () => {
  const { commands, rows } = editor()
  rows.push({ ...rows[0], approved: true })
  const ch = { book: { id: 'test' }, chapter: { n: 2 } }
  vi.stubGlobal('abBook', () => ch)
  const command = commands({ line: 1 }).get('pick_backing_audio')
  const choose = vi.fn()
  vi.stubGlobal('abPickForLine', choose)
  const args = {
    editorRevision: 'e'.repeat(64),
    projectRevision: 'b'.repeat(64),
    layerKind: 'music',
    line: 1,
    track: null,
    start: 1.75,
  }
  const reply = {
    title: 'Choose audio',
    detail: '',
    scope: '',
    used: 'rules' as const,
    action: 'import_backing_audio',
    command: 'pick_backing_audio',
    commandArgs: args,
  }
  expect(command?.proposalOnly).toBe(true)
  const chapter = commands()
  expect(chapter.has('confirm_book_removal')).toBe(false)
  const pick = chapter.get('pick_backing_audio')
  expect(pick?.forProposal?.(reply)).toBeDefined()
  expect(pick?.forProposal?.({ ...reply, commandArgs: { ...args, line: 2 } })).toBeUndefined()
  for (const changed of [
    { line: 2 },
    { line: 3 },
    { start: -1 },
    { layerKind: 'dialogue' },
    { projectRevision: '' },
  ]) {
    expect(command?.forProposal?.({ ...reply, commandArgs: { ...args, ...changed } })).toBeUndefined()
  }
  command?.forProposal?.(reply)?.run()
  expect(choose).toHaveBeenCalledWith('music', 1.75, expect.any(Function))
  const recheck = choose.mock.calls[0][2]
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  const result = (change: object = {}) => {
    fetch.mockResolvedValueOnce({
      ok: true,
      json: async () => ({ ...reply, commandArgs: { ...args, ...change } }),
    })
  }
  result()
  expect(await recheck()).toEqual(args)
  expect(fetch.mock.calls[0][0]).toBe('/api/actions/preview')
  const plus = { projectRevision: 'f'.repeat(64), track: 't1' }
  result(plus)
  expect(await recheck()).toBeUndefined()
  result(plus)
  expect(await recheck(true)).toEqual({ ...args, ...plus })
  result({ ...plus, editorRevision: 'a'.repeat(64) })
  expect(await recheck(true)).toBeUndefined()

  rows[0].locked = true
  expect(await recheck()).toBeUndefined()
  rows[0].locked = false
  result()
  const during = recheck()
  rows[0].approved = true
  expect(await during).toBeUndefined()
  rows[0].approved = false

  result()
  const pending = recheck()
  vi.stubGlobal('SEL', { book: 1 })
  expect(await pending).toBeUndefined()
  command?.forProposal?.(reply)?.run()
  expect(choose).toHaveBeenCalledOnce()
  vi.stubGlobal('SEL', { book: 0 })
  vi.stubGlobal('abClipSel', () => true)
  expect(await recheck()).toBeUndefined()
  vi.stubGlobal('abClipSel', () => false)
  vi.stubGlobal('abBook', () => ({ ...ch }))
  expect(await recheck()).toBeUndefined()
  expect(fetch).toHaveBeenCalledTimes(6)
})
