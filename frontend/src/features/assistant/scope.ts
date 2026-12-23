import { nextTick, shallowRef } from 'vue'
import { ChatNavigationError, type Destination } from './sessions'
import { action, editor, get } from '../../api/editor'
import { tr } from '../../api/shared'
import { production } from '../production/workspace'
import { sessionVersion } from '../production/inbox'
import { activeSpan, selectSpan } from './waveRange'
import type { Context, Reply } from './protocol'

declare const PJ: {
  list?: { id: string }[]
  id: string | null
  p: { name: string; updated: string } | null
  sel?: string
  busy: string
  drag: boolean
}
interface Chapter {
  book: { id: string; title: string }
  chapter: { n: number; title: string }
}
interface Writer {
  dirty(): boolean
  pending?: Promise<boolean>
  revision: number
}
declare const ownWriter: Writer | null, bookWriter: Writer | null, OWNCH: Chapter | null
declare const INFO: { bank?: { current: string } } | null
declare function abClipSel(): boolean
declare function abPj(): boolean
declare function abChanged(force: boolean): void
declare function abReloadSaved(): Promise<void>
declare function pjClip(id: string): { name: string; track: string } | undefined
declare function pjTrackOf(clip: object): { locked?: boolean } | undefined
declare function pjShown(): boolean
declare function pjUnsavedText(): { cid: string; error?: string } | undefined
declare function exShown(): boolean
declare function abBook(): Chapter | null
declare function lines(): { id?: string; voice: string; label?: string }[]
declare function voiceName(v: string): string
declare function flushChapter(ch: Chapter): Promise<boolean>
declare function reloadAssistantChapter(n: number, current: () => boolean): Promise<unknown>
declare function beginNavigation(current?: () => boolean): () => boolean
declare function setMode(mode: 'own' | 'sample'): void
declare function openChapter(book: string, n: number, current: () => boolean): Promise<void>
declare function select(i: number, focus?: boolean, source?: 'selection' | 'playhead'): void
declare function lineChosen(): boolean
declare function openAssistantChapter(n: number, current: () => boolean): Promise<boolean>
declare function loadBooks(): Promise<void>
declare function loadProjects(): Promise<void>
declare function loadExports(): Promise<void>
declare function loadModels(): Promise<void>
declare function pjSelect(id: string): void
declare function pjLoad(): Promise<void>
declare function openProject(id: string, current?: () => boolean): Promise<void>
declare function setSidebar(open: boolean): void
declare function toggleInspector(): void
declare function refreshAssistantInfo(): Promise<void>
declare function showDirectMode(): void
declare function castPool(): string[] | null

// In Review the auditioned clip can differ from the timeline's last selection.
export const reviewClip = shallowRef<string>()
export const reviewOutput = shallowRef(false)
export const page = shallowRef<'script' | 'timeline' | 'review'>('script')
// Only an explicit action in Review opts into addressing one book line.
let reviewedLine: { chapter: Chapter; index: number } | undefined
export function targetReviewLine(index: number) {
  const chapter = visibleChapter()
  if (!chapter || editor.selected() !== index || abClipSel()) return false
  reviewedLine = { chapter, index }
  return true
}
export type Choice =
  'auto' | 'parent' | 'studio' | 'script' | 'chapter' | 'scene' | 'book' | `voice:${string}`
export function bookChoice(choice: Choice) {
  return choice === 'script' || choice === 'scene' || choice === 'chapter' || choice === 'book'
}
export interface Scope {
  context: Context
  stamp: string
  identity: string
  locked?: boolean
  item: string
  parent: string
}

function visibleChapter() {
  return !pjShown() && !exShown() ? abBook() : null
}
function writer() {
  const ch = visibleChapter()
  return ch ? (ch === OWNCH ? ownWriter : bookWriter) : null
}
export function dirty() {
  if ((pjShown() || abPj()) && pjUnsavedText()) return true
  if (pjShown()) return !!(PJ.drag || PJ.busy || !PJ.p)
  const saved = writer()
  return !!(saved?.pending || saved?.dirty())
}
export async function saveDraft() {
  const ch = visibleChapter()
  if (ch && dirty()) await flushChapter(ch)
}

export function readScope(choice: Choice): Scope {
  const lang = editor.locale()
  const chapterOnly = bookChoice(choice)
  const strip = !chapterOnly && page.value !== 'review' && abClipSel()
  const workspace = exShown()
    ? 'exports'
    : strip || (pjShown() && page.value === 'script')
      ? 'timeline'
      : page.value
  let context: Context = { workspace, lang }
  const chapter = visibleChapter()
  const project = !chapterOnly && (pjShown() || strip) && PJ.id && PJ.p ? PJ.id : undefined
  const bank = INFO?.bank?.current
  let item = '',
    parent = '',
    locked = false
  if (choice === 'studio') context.workspace = 'studio'
  else if (choice.startsWith('voice:')) {
    context = { workspace: 'voices', voice: choice.slice(6), lang }
  } else if (project) {
    context.project = project
    parent = PJ.p?.name || tr('Untitled')
    const id = workspace === 'review' ? reviewClip.value : PJ.sel
    const clip = id && pjClip(id)
    if (clip) {
      item = clip.name || id!
      locked = !!pjTrackOf(clip)?.locked
      if (choice === 'auto') {
        context.clip = id
        const span = workspace === 'timeline' ? activeSpan() : undefined
        if (span && span.clip === id) {
          context.rangeStart = span.rangeStart
          context.rangeEnd = span.rangeEnd
        }
      }
    }
  } else if (chapter) {
    context.book = chapter.book.id
    context.chapter = chapter.chapter.n
    const report = sessionVersion(context.book, context.chapter)
    if (report) context.reviewSession = report
    // A browser preference used only by the local casting service.
    if (workspace === 'script' && INFO && typeof castPool === 'function') {
      const pool = castPool()
      if (pool) context.castPool = pool
    }
    context.enhance = choice === 'scene' || choice === 'chapter' || choice === 'book' ? choice : 'auto'
    parent = chapter.chapter.title
    const index = editor.selected()
    const row = lines()[index]
    if (workspace !== 'review' || reviewedLine?.chapter !== chapter || reviewedLine.index !== index)
      reviewedLine = undefined
    if (row && (workspace !== 'review' || reviewedLine)) {
      item = tr('Line {n}', { n: index + 1 }) + ' · ' + voiceName(row.label || row.voice)
      if (context.enhance === 'auto') {
        if (reviewedLine || (lineChosen() && !abClipSel())) context.line = index + 1
        else context.playheadLine = index + 1
      }
    }
  }
  // Even a new project requested without an attached clip must not navigate
  // away from a different workspace while its server response is in flight.
  // A moving playback cursor is a hint for a fresh request. It cannot
  // retarget a pending preview or interrupt a conversation.
  const { playheadLine, castPool: pool, reviewSession, ...target } = context
  const identity = JSON.stringify([target, workspace, bank, project, chapter?.book.id, chapter?.chapter.n])
  const stamp = JSON.stringify([
    identity,
    project ? PJ.p?.updated : writer()?.revision,
    !project && chapter && abPj() ? PJ.p?.updated : undefined,
    pool,
    reviewSession,
  ])
  return { context, item, parent, identity, stamp, locked }
}

// Always re-check the live editor at a commit boundary. Pinia snapshots may
// still describe the last paint when a command arrives via the native menu.
export async function refreshEditor(reply: Reply, scope: Scope, current: () => boolean) {
  const { refresh, clip } = reply
  if (refresh === 'exports') await loadExports()
  if (refresh === 'models') await loadModels()
  if (refresh === 'voices' || refresh === 'generation' || refresh === 'models') await refreshAssistantInfo()
  if (refresh === 'generation' || refresh === 'models') showDirectMode()
  if (refresh === 'project') {
    await loadProjects()
    if (!current()) return false
    const target = reply.project || scope.context.project
    if (!target) return true
    const selected = PJ.sel
    const span = activeSpan()
    function restoreSpan() {
      if (span && span.project === target && span.clip === PJ.sel) selectSpan(span)
    }
    if (abPj() && target === PJ.id && reply.action !== 'book-open_chapter_timeline') {
      await pjLoad()
      if (!abPj() || target !== PJ.id || (PJ.sel && PJ.sel !== selected)) return false
      if (clip && pjClip(clip)) pjSelect(clip)
      restoreSpan()
      abChanged(true)
      return true
    }
    if (!pjShown() || target !== PJ.id) await openProject(target)
    else {
      await pjLoad()
      if (PJ.sel && PJ.sel !== selected) return false
    }
    if (!pjShown() || target !== PJ.id || !PJ.p) return false
    if (clip && pjClip(clip)) production.showClip(clip)
    restoreSpan()
  }
  if (refresh === 'book') {
    if (reply.createdChapter) return openAssistantChapter(reply.createdChapter, current)
    await loadBooks()
    const ch = visibleChapter()
    if (!ch || !scope.context.book) return true
    if (reply.openChapter) {
      if (ch.book.id !== scope.context.book || !current()) return false
      if (ch === OWNCH) return openAssistantChapter(reply.openChapter, current)
      await openChapter(ch.book.id, reply.openChapter, current)
      const now = visibleChapter()
      return now?.book.id === ch.book.id && now.chapter.n === reply.openChapter
    }
    return reloadChapter(current)
  }
  return true
}
export async function reloadChapter(current: () => boolean) {
  const ch = visibleChapter()
  if (!ch || !current()) return false
  const index = editor.selected()
  const deliberate = lineChosen() && !abClipSel()
  if (ch === OWNCH) {
    if (!(await reloadAssistantChapter(ch.chapter.n, current))) return false
    setMode('own')
  } else {
    await openChapter(ch.book.id, ch.chapter.n, current)
    if (visibleChapter() === ch) return false
  }
  const now = visibleChapter()
  if (now?.book.id !== ch.book.id || now.chapter.n !== ch.chapter.n) return false
  select(index, false, deliberate ? 'selection' : 'playhead')
  await abReloadSaved()
  return visibleChapter() === now
}

export function openTarget(target: string, plugin?: string, onReady?: () => void) {
  if (target === 'actions')
    window.dispatchEvent(new CustomEvent('studio:actions', { detail: {}, cancelable: true }))
  if (target === 'models') editor.models(plugin, onReady)
  if (target === 'exports') action('tab-exports')
  if (target === 'import' && pjShown()) get('pjfiles').click()
  if (target === 'voices' || target === 'projects' || target === 'books') {
    setSidebar(true)
    const selector =
      target === 'voices'
        ? '#cast .vopen, #bank'
        : target === 'books'
          ? '#projlist [data-bid], #projlist .ownrow'
          : '#projlist .pj-item'
    const focus = document.querySelector<HTMLElement>(selector) || get('projaddbtn')
    focus.focus()
    focus.scrollIntoView({ block: 'nearest' })
  }
  if (target === 'review' || target === 'inspector') {
    const host = get(pjShown() ? 'project-workspace' : 'chapter-tools')
    const tab = target === 'review' ? 'review' : pjShown() ? 'timeline' : 'script'
    host.querySelector<HTMLElement>(`[data-workspace="${tab}"]`)?.click()
    if (target === 'inspector' && !document.body.classList.contains('insp')) toggleInspector()
  }
}

// The native shell imports into the local workspace before asking for a
// switch. Never leave a draft, an open edit, a take in progress or a modal.
declare const REC: unknown, BUSY: unknown, OWN_BOOK: string
declare function edIsOpen(): boolean
declare function toast(message: string, ms?: number): void
function navigationBlocker(previous: string, busy: () => boolean) {
  const ui = (en: string, zh: string) => (editor.locale() === 'zh' ? zh : en)
  if (document.querySelector('dialog[open], #edit-with-ai:popover-open') || edIsOpen())
    return ui(
      'Close the current dialog or editor before opening another workspace.',
      '请先关闭当前对话框或编辑器，再打开工作区。',
    )
  if (REC || BUSY || PJ.drag || PJ.busy)
    return ui(
      'A recording or edit is running. Finish it before opening another workspace.',
      '正在录音或处理编辑。请先完成当前操作，再打开工作区。',
    )
  const edit = (pjShown() || abPj()) && pjUnsavedText()
  if (edit && edit.error) {
    const name = pjClip(edit.cid)?.name || edit.cid
    return ui(
      `Retry or discard the unsaved text in “${name}” before opening another workspace.`,
      `请先重新保存或丢弃“${name}”中未保存的文字，再打开其他工作区。`,
    )
  }
  if (
    busy() ||
    dirty() ||
    document.activeElement?.matches('#pjname, #ownname, .pj-tname, [contenteditable=true], #src')
  )
    return ui(
      'Finish saving your draft or assistant request, then open the workspace again.',
      '请先保存当前草稿或完成助手请求，再打开工作区。',
    )
  if (previous !== readScope('auto').stamp)
    return ui(
      'Your selection changed. Open the project again when ready.',
      '选区已变更，请稍后重新打开项目。',
    )
}

// The saved address identifies a document, never a clip, range or approval.
// Use the editor's own navigation and re-check the actual destination before
// allowing any continuation to reach the model.
export async function visitDocument(
  target: Destination,
  live: () => boolean,
  flush: () => void,
  ui: (en: string, zh: string) => string,
): Promise<Choice> {
  const { workspace, project, book, chapter, voice } = target
  if (workspace === 'studio') return 'studio'
  if (workspace === 'voices' && voice) return `voice:${voice}`
  const before = readScope('auto').stamp
  const blocked = () => navigationBlocker(before, () => !live())
  const reason = blocked()
  if (reason) throw new ChatNavigationError(reason)
  const current = () => !blocked()
  const unavailable = ui(
    'The original editor is unavailable or your selection changed. You can still read this chat.',
    '原编辑器不可用或选区已更改。仍可阅读此对话。',
  )
  if (workspace === 'exports') {
    openTarget('exports')
    return 'auto'
  }
  const hasChapter = () => {
    const ch = visibleChapter()
    return ch?.book.id === book && ch?.chapter.n === chapter
  }
  if (project) {
    if (!pjShown() || PJ.id !== project || !PJ.p) await openProject(project, current)
    if (!live() || !pjShown() || PJ.id !== project || !PJ.p) throw new ChatNavigationError(unavailable)
  } else if (book && chapter) {
    if (!hasChapter()) {
      if (book === OWN_BOOK) await openAssistantChapter(chapter, beginNavigation(current))
      else await openChapter(book, chapter, current)
    }
    if (!live() || !hasChapter()) throw new ChatNavigationError(unavailable)
  } else if (workspace === 'script' || workspace === 'review') {
    production.stop()
    setMode('sample')
  } else throw new ChatNavigationError(unavailable)

  // Commit the pending editor snapshot before Workspace.vue chooses its
  // default tab. Waiting for Vue alone misses paint-batched editor changes.
  flush()
  await nextTick()
  if (!live()) throw new ChatNavigationError(unavailable)
  if (workspace === 'review') openTarget('review')
  else if (page.value === 'review') {
    const host = get(project ? 'project-workspace' : 'chapter-tools')
    host
      .querySelector<HTMLElement>(project ? '[data-workspace="timeline"]' : '[data-workspace="script"]')
      ?.click()
  }
  await nextTick()
  return book && abClipSel() ? 'script' : 'auto'
}

let openRequest = 0
export async function finderProject(project: unknown, busy: () => boolean, close: () => void) {
  if (typeof project !== 'string' || !/^[a-zA-Z0-9_-]{1,128}$/.test(project)) return
  const request = ++openRequest
  const ui = (en: string, zh: string) => (editor.locale() === 'zh' ? zh : en)
  const previous = readScope('auto').stamp
  const blocked = () => navigationBlocker(previous, busy)
  const before = blocked()
  if (before) return toast(before, 5000)
  try {
    await loadProjects()
    if (request !== openRequest) return
    const after = blocked()
    if (after) return toast(after, 5000)
    if (!PJ.list?.some((item) => item.id === project)) throw new Error()
    close()
    await openProject(project)
    if (request === openRequest && pjShown() && PJ.id === project && !PJ.p) throw new Error()
  } catch {
    toast(ui('Could not open this local project.', '无法打开此本机项目。'), 5000)
  }
}
