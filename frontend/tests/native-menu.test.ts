import { readFileSync } from 'node:fs'
import { Script } from 'node:vm'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { bookCommands } from '../src/actions/book'
import { nativeMenu } from '../src/actions/native'
import type { Context } from '../src/features/assistant/protocol'
import type { Command } from '../src/api/commands'

vi.mock('../src/features/assistant/scope', () => ({
  dirty: () => draft,
  readScope: (kind: string) => ({
    context: kind === 'studio' ? { workspace: 'studio', lang: 'en' } : context,
  }),
}))

const source = readFileSync(new URL('../../scripts/mac/Kakapo.swift', import.meta.url), 'utf8')
const body = source
  .split('struct StudioMenuCommand {')[1]
  .split('static let script = """')[1]
  .split('"""')[0]
const bridge = new Script('(function(){' + body + '})()')
let context: Context
let draft = false
let modal = false
let rows: { approved?: boolean; locked?: boolean; res?: object }[]
let log: string[]
const mark = (name: string) => () => log.push(name)

function resolve(ctx: Context) {
  const menu = new Map<string, Command>()
  bookCommands(ctx, menu)
  for (const name of ['play_chapter_from_cursor', 'export_chapter_mp3', 'import_voice', 'toggle_sidebar'])
    menu.set(name, { title: name, run: mark(name) })
  return menu
}

function run(command: string, options: { focus?: string; remount?: boolean; busy?: boolean } = {}) {
  const page = {
    dispatchEvent(e: Event) {
      if (e.type !== 'studio:actions') {
        log.push(e.type)
        return true
      }
      if (!options.remount) {
        nativeMenu(e, !!options.busy, mark('palette'), resolve)
        expect(e.defaultPrevented).toBe(true)
      }
      return !e.defaultPrevented
    },
  }
  vi.stubGlobal('window', page)
  bridge.runInNewContext({
    window: page,
    name: command,
    button: 'genall',
    document: {
      activeElement: { id: options.focus },
      querySelector: (key: string) =>
        key === 'dialog[open]' ? modal : { dataset: { studioCommand: 'play_chapter_from_cursor' } },
      getElementById: mark('unsafe button fallback'),
    },
    Event,
    CustomEvent,
    split: mark('unsafe split fallback'),
  })
}

beforeEach(() => {
  draft = modal = false
  context = { workspace: 'script', lang: 'en', book: 'b', chapter: 4, line: 2 }
  rows = [{ res: {} }, {}]
  log = []
  const state = {
    document: {
      querySelector: (selector: string) => (selector === '#src' ? { value: 'Script' } : modal),
      querySelectorAll: (selector: string) => [
        {
          getClientRects: () => [{}],
          matches: () => false,
          closest: () => null,
          click: mark(selector),
        },
      ],
    },
    getComputedStyle: () => ({ visibility: 'visible' }),
    abBook: () => ({ book: { id: 'b' }, chapter: { n: 4 } }),
    abChapterShown: () => true,
    abClipSel: () => false,
    abUrl: () => 'test',
    lines: () => rows,
    bookJobHere: () => false,
    allMade: () => !!rows.length && rows.every((l) => l.res),
    MODE: 'own',
    BUSY: false,
    BJOB: null,
    PLAYALL: false,
    PJ: { playing: false },
    stopPlayAll: mark('end play all'),
    pjPause: mark('pause project'),
    pjAuditionStop: mark('end audition'),
    stopAll: mark('stop'),
    genAll: mark('stop generation'),
    playAll: mark('pause'),
    bookSplit: mark('book split'),
    bookResplit: mark('confirm resplit'),
    bookPause: mark('stop book job'),
  }
  for (const [name, value] of Object.entries(state)) vi.stubGlobal(name, value)
})
afterEach(() => vi.unstubAllGlobals())

test('WebKit never falls through to legacy buttons on registry rejection or Vue remount', () => {
  rows[0].approved = true
  run('generate_missing_lines')
  run('direct_all_lines')
  run('export_chapter_mp3')
  run('play_chapter_from_cursor')
  run('generate_missing_lines', { focus: 'src', remount: true })
  run('generate_missing_lines', { remount: true })
  run('delete_personal_chapter')
  rows = [{ locked: true, res: {} }]
  run('generate_missing_lines')
  expect(log).toEqual([])
})

test('current generate, regenerate, split and split-and-generate use the registered chapter commands', () => {
  run('generate_missing_lines')
  rows[1].res = {}
  run('generate_missing_lines')
  rows = []
  run('generate_missing_lines', { focus: 'src' })
  run('generate_missing_lines')
  vi.stubGlobal('MODE', 'book')
  run('generate_missing_lines')
  rows = [{}]
  run('split_text_into_lines')
  expect(log).toEqual([
    '#genall:not(.stop)',
    '#genall:not(.stop)',
    '#split',
    '#genall:not(.stop)',
    'book split',
    'confirm resplit',
  ])
})

test('dirty, busy, modal and nonchapter targets cannot execute a chapter edit', () => {
  draft = true
  run('generate_missing_lines')
  draft = false
  run('generate_missing_lines', { busy: true })
  modal = true
  run('generate_missing_lines')
  modal = false
  context.chapter = 7
  run('generate_missing_lines')
  context = { workspace: 'timeline', project: 'p', clip: 'c1', lang: 'en' }
  run('generate_missing_lines')
  run('direct_all_lines')
  run('import_voice')
  expect(log).toEqual(['import_voice'])
})

test('native shortcuts and live stop controls remain usable during playback or autosave', () => {
  run('play_chapter_from_cursor')
  draft = true
  run('toggle_assistant')
  run('')
  run('toggle_sidebar')
  vi.stubGlobal('PLAYALL', true)
  run('play_chapter_from_cursor')
  vi.stubGlobal('BUSY', 'generate')
  run('generate_missing_lines')
  vi.stubGlobal('MODE', 'book')
  vi.stubGlobal('bookJobHere', () => true)
  run('generate_missing_lines')
  vi.stubGlobal('PJ', { playing: true })
  run('stop_all')
  expect(log).toEqual([
    'play_chapter_from_cursor',
    'studio:assistant',
    'palette',
    'toggle_sidebar',
    'pause',
    'stop generation',
    'stop book job',
    'end play all',
    'pause project',
    'end audition',
    'stop',
  ])
})
