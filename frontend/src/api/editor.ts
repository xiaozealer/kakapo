// Keep the shared editor's classic-script bindings inside adapters. Never put a
// mutable editor object (or the Web Audio player) in a Vue reactive proxy.
import { namePrefixes } from './names'

function labelRows<T extends { title: string }>(items: T[], id: (item: T) => string) {
  const prefixes = namePrefixes(items, id, (item) => item.title)
  // These are fresh sidebar view models. Leave the editor's stored names unchanged.
  for (const item of items) item.title = (prefixes.get(id(item)) || '') + item.title
}

export type Area = 'all' | 'library' | 'cast' | 'audio' | 'selection' | 'chapter' | 'exports'
type Mode = 'sample' | 'own' | 'book'
interface Line {
  orig?: string
  directing?: boolean
  text: string
  voice: string
  label?: string
  res?: { edit?: { label?: string } }
  failed?: string
  check?: { flag: boolean }
  busy?: boolean
}
interface Chapter {
  n: number
  title: string
  include: boolean
  progress?: { lines: number; done: number; state: string }
}
interface Book {
  id: string
  title: string
  cover?: string
  updated: number
  totals: { chapters: number; done: number }
}
interface Project {
  id: string
  name: string
  duration_s: number
  updated: string
}
interface Voice {
  name: string
  refs: number
  sample?: string
  custom?: boolean
}
declare const INFO: { voices: Voice[]; narrator: string } | null,
  LANG: 'en' | 'zh',
  MODE: Mode,
  LINES: Record<Mode, Line[]>,
  SEL: Record<Mode, number>
declare const BOOKS: Book[],
  BOOK: { id: string; chapters: Chapter[] } | null,
  BOOKCH: { book: { id: string }; chapter: Chapter } | null
declare const OWNCH: { chapter: Chapter } | null, OWNS: Chapter[] | null, OWN_T: number
declare const PJ: { list: Project[] | null; listErr?: string; id: string }
declare const PLAYER: { paused: boolean; ended: boolean; dataset: { url?: string } }
declare function ownTitle(c: Chapter): string
declare function ownUnfolded(): boolean
declare function toggleOwn(): void
declare function toggleBook(id: string): void
declare function openBookSheet(id: string): void
declare function openChapter(id: string, n: number): void
declare function openProject(id: string): void
declare function ownOpen(n: number): void
declare function pjShown(): boolean
declare function exShown(): boolean
declare function starterCan(): boolean
declare function starterVoices(): void
declare function bookSplit(): void
declare function select(i: number, focus?: boolean): void
declare function openSetup(task?: string, section?: string, plugin?: string, onReady?: () => void): void
declare function openSheet(id: string): void
declare function voiceName(name: string): string
declare function voiceMeta(v: Voice): string
declare function color(name: string): string
declare function openRefs(name: string, i: null): void
declare function playUrl(url: string, i?: number): void
declare function removeVoice(name: string): void
declare function clock(seconds: number): string
declare function t(key: string, p?: Record<string, string | number>): string

export const get = (id: string) => document.getElementById(id)!
export const action = (
  id:
    | 'new-proj'
    | 'new-own'
    | 'new-book'
    | 'new-tpl'
    | 'addvoice2'
    | 'recvoice2'
    | 'tab-exports'
    | 'bank-file',
) => get(id).click()
declare function directLine(i: number): void
declare function gen(i: number, force: boolean): void
declare function cancelGen(): void
declare function play(i: number): void
declare function openEdit(i: number): void
declare function isPlaying(i: number): boolean

export interface LineActionProps {
  index: number
  orig?: string
  playing: boolean
  busy: boolean
  directing: boolean
  edited: boolean
  editLabel?: string
  ready: boolean
  lang: 'en' | 'zh'
}
export const lineControls = {
  props(index: number): LineActionProps {
    const l = LINES[MODE][index]
    return {
      index,
      orig: l.orig,
      playing: isPlaying(index),
      busy: !!l.busy,
      directing: !!l.directing,
      edited: !!l.res?.edit,
      editLabel: l.res?.edit?.label,
      ready: !!l.res,
      lang: LANG,
    }
  },
  direct: (i: number) => directLine(i),
  generate: (i: number) => gen(i, true),
  cancel: () => cancelGen(),
  edit: (i: number) => openEdit(i),
  play: (i: number) => play(i),
  original: (url: string, i: number) => playUrl(url, i),
  label: (key: string, index: number) => t(key, { n: index + 1 }),
}

export const editor = {
  locale: () => LANG,
  selected: () => SEL[MODE],
  playing: () => (!PLAYER.paused && !PLAYER.ended ? PLAYER.dataset.url : undefined),
  foldOwn: () => toggleOwn(),
  foldBook: (id: string) => toggleBook(id),
  manage: (id: string) => openBookSheet(id),
  read: (id: string, n: number) => openChapter(id, n),
  project: (id: string) => openProject(id),
  own: (n: number) => ownOpen(n),
  refs: (name: string) => openRefs(name, null),
  sample: (url: string) => playUrl(url),
  remove: (name: string) => removeVoice(name),
  starters: () => starterVoices(),
  split: () => bookSplit(),
  models: (plugin?: string, onReady?: () => void) => openSetup(undefined, 'library', plugin, onReady),
  keys: () => openSheet('keys'),
  jump(i: number, focus = true) {
    select(i, focus)
    if (!focus) document.getElementById('ln' + i)?.scrollIntoView({ block: 'center' })
  },
  library() {
    const here = !pjShown() && !exShown()
    const books = BOOKS.map((b) => ({
      kind: 'book' as const,
      key: b.id,
      title: b.title,
      cover: b.cover,
      updated: +b.updated || 0,
      count: b.totals.chapters,
      done: b.totals.done,
      open: BOOK?.id === b.id,
      chapters:
        BOOK?.id === b.id
          ? BOOK.chapters
              .filter((c) => c.include)
              .map((c) => ({
                n: c.n,
                title: c.title,
                done: c.progress?.state === 'done',
                count: c.progress?.lines,
                active: here && MODE === 'book' && BOOKCH?.book.id === b.id && BOOKCH.chapter.n === c.n,
              }))
          : [],
    }))
    const own = OWNS
      ? [
          {
            kind: 'own' as const,
            key: 'own',
            updated: OWN_T,
            open: ownUnfolded(),
            count: OWNS.length,
            chapters: OWNS.map((c) => ({
              n: c.n,
              title: ownTitle(c),
              done: c.progress?.state === 'done',
              count: OWNCH?.chapter.n === c.n ? LINES.own.length : c.progress?.lines,
              active: here && MODE === 'own' && OWNCH?.chapter.n === c.n,
            })),
          },
        ]
      : []
    const projects = (PJ.list ?? []).map((p) => ({
      kind: 'project' as const,
      key: p.id,
      title: p.name || t('Untitled'),
      updated: Date.parse(p.updated) / 1000 || 0,
      active: pjShown() && PJ.id === p.id,
      duration: p.duration_s ? clock(p.duration_s) : '',
    }))
    for (const item of [...books, ...own]) labelRows(item.chapters, (c) => String(c.n))
    labelRows([...books, ...projects], (item) => item.kind + ':' + item.key)
    return {
      items: [...books, ...projects, ...own].sort((a, b) => b.updated - a.updated),
      error: PJ.listErr,
      projects: PJ.list !== null,
      own: !!OWNS,
    }
  },
  cast() {
    const voices = (INFO?.voices ?? []).map((v) => ({
      name: v.name,
      title: voiceName(v.name),
      meta: voiceMeta(v),
      sample: v.sample,
      tint: color(v.name),
      narrator: INFO?.narrator === v.name,
    }))
    labelRows(voices, (v) => v.name)
    return voices
  },
  chapter() {
    const id =
      MODE === 'own' ? OWNCH?.chapter.n : MODE === 'book' ? BOOKCH?.book.id + '-' + BOOKCH?.chapter.n : ''
    return {
      key: MODE + '-' + id,
      mode: MODE,
      ready: !!INFO,
      starter: !!INFO && starterCan(),
      emptyBank: !INFO?.voices.length,
      rows: LINES[MODE].map((l) => ({
        text: l.text,
        voice: voiceName(l.voice),
        label: l.label,
        ready: !!l.res,
        review: l.res ? !!l.check?.flag : !!l.failed,
        busy: !!l.busy,
      })),
    }
  },
}
