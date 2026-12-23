import type { Command } from '../api/commands'
import type { Context } from '../features/assistant/protocol'
import { dirty, readScope } from '../features/assistant/scope'

declare const MODE: 'book' | 'own' | 'sample'
declare const BUSY: string | false
declare const PLAYALL: boolean
declare const PJ: { playing?: boolean }
declare function abChapterShown(): boolean
declare function abClipSel(): boolean
declare function bookJobHere(): boolean
declare function bookPause(stop: boolean): void
declare function genAll(): void
declare function directAll(): void
declare function lines(): { res?: unknown }[]
declare function allMade(): boolean
declare function stopAll(): void
declare function stopPlayAll(): void
declare function pjPause(): void
declare function pjAuditionStop(): void
declare function playAll(): void

type Resolve = (ctx: Context) => Map<string, Command>

// AppKit names the fixed menu item, while the command exposed by a changing
// toolbar button depends on the live editor. Never click a denied button.
export function nativeMenu(e: Event, busy: boolean, palette: () => void, resolve: Resolve) {
  // A denial, including a dialog or an unknown name, is a handled event.
  // Cancel *before* reading editor state, even if a component is unloading.
  e.preventDefault()
  if (!(e instanceof CustomEvent) || !e.detail || document.querySelector('dialog[open]')) return
  const { command } = e.detail
  switch (command) {
    case undefined:
      return palette()
    case 'toggle_assistant':
      window.dispatchEvent(new Event('studio:assistant'))
      return
    case 'stop_all':
      stopPlayAll()
      if (PJ.playing) pjPause()
      pjAuditionStop()
      return stopAll()
    case 'toggle_sidebar':
    case 'toggle_inspector':
    case 'show_keyboard_shortcuts':
    case 'open_models':
      return resolve(readScope('studio').context).get(command)?.run()
  }

  const { context, locked } = readScope('auto')
  if (context.direct || context.rangeStart !== undefined || locked) return
  switch (command) {
    case 'import_voice':
    case 'open_voice_recorder':
    case 'open_voice_library_menu':
    case 'import_book':
      if (!busy && !dirty()) resolve(context).get(command)?.run()
      return
    case 'open_speaker_casting':
    case 'export_chapter_mp3':
    case 'split_text_into_lines':
    case 'direct_all_lines':
    case 'generate_missing_lines':
    case 'play_chapter_from_cursor':
      break
    default:
      return
  }

  // These menu items explicitly address the visible chapter. A selected
  // line is a playback cursor. A backing clip or another workspace is not.
  if (
    context.workspace !== 'script' ||
    context.project ||
    context.clip ||
    !abChapterShown() ||
    abClipSel() ||
    (MODE !== 'sample' && (!context.book || !context.chapter))
  )
    return

  // Stop and Pause must still work during an autosave. Each toggle below
  // is reached only in its running state, so it cannot start another job.
  if (command === 'play_chapter_from_cursor' && PLAYALL) return playAll()
  if (command === 'generate_missing_lines') {
    if (MODE === 'book' && bookJobHere()) return bookPause(true)
    if (MODE !== 'book' && BUSY === 'generate') return genAll()
  }
  if (command === 'direct_all_lines' && BUSY === 'direct') return directAll()
  if (busy || dirty() || BUSY) return
  const menu = resolve({ ...context, line: undefined })
  const rows = lines()
  if (command === 'generate_missing_lines') {
    const action = !rows.length
      ? MODE === 'book'
        ? 'split_text_into_lines'
        : 'split_and_generate_chapter'
      : allMade()
        ? 'regenerate_all_lines'
        : 'generate_missing_lines'
    return menu.get(action)?.run()
  }
  if (command === 'split_text_into_lines' && MODE === 'book' && rows.length)
    return menu.get('resplit_chapter')?.run()
  // Play and Export can implicitly generate missing audio. Honor the same
  // protection decisions as Generate All before allowing those side effects.
  if (
    (command === 'play_chapter_from_cursor' || command === 'export_chapter_mp3') &&
    rows.some((line) => !line.res) &&
    !menu.has('generate_missing_lines')
  )
    return
  return menu.get(command)?.run()
}
