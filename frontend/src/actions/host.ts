import { bookCommands, canChangeLine } from './book'
import { libraryCommands } from './library'
import { timelineCommands } from './timeline'
import { commands, localGuard } from '../api/commands'
import { reviewCommands } from './review'
import { editor, get } from '../api/editor'
import { openTarget } from '../features/assistant/scope'
import type { Context, Reply } from '../features/assistant/protocol'

interface Intent {
  id: string
  needs: string
  title: unknown
}
declare const PJ: { id?: string; sel?: string; intents?: Intent[]; busy?: boolean; drag?: boolean }
declare function pjShown(): boolean
declare function pjClip(id: string): unknown
declare function pjTrackOf(clip: unknown): { locked?: boolean } | undefined
declare function pjIntentWhy(intent: Intent, clip: unknown): string
declare function pjIntent(id: string): void
declare function loc(value: unknown): string

// Only opted-in handlers. Dialogs, confirmation buttons and arbitrary
// selectors are never actions. Resolve again at click time, after scope checks.
declare function setLang(lang: 'en' | 'zh'): void
declare function toggleSidebar(): void
declare function toggleInspector(): void
declare function stopAll(): void
export function hostCommands(ctx: Context, ...args: Parameters<typeof commands>) {
  const menu = registered(ctx, ...args)
  for (const [key, cmd] of menu) if (cmd.proposalOnly || cmd.disabledReason) menu.delete(key)
  return menu
}

export function proposalCommand(ctx: Context, reply: Reply, ...args: Parameters<typeof commands>) {
  if (!reply.command || reply.action === 'control') return
  return registered(ctx, ...args)
    .get(reply.command)
    ?.forProposal?.(reply)
}

function registered(ctx: Context, ...args: Parameters<typeof commands>) {
  const menu = commands(...args)
  if (ctx.direct || ctx.dirty || ctx.rangeStart !== undefined || document.querySelector('dialog[open]')) {
    menu.clear()
    return menu
  }
  const ui = (en: string, zh: string) => (ctx.lang === 'zh' ? zh : en)
  libraryCommands(ctx, menu)
  timelineCommands(ctx, menu)
  bookCommands(ctx, menu)
  menu.set('toggle_sidebar', { title: ui('Show or hide sidebar', '显示或隐藏侧边栏'), run: toggleSidebar })
  menu.set('toggle_inspector', {
    title: ui('Show or hide inspector', '显示或隐藏检查器'),
    run: toggleInspector,
  })
  if (ctx.chapter && !ctx.project && !ctx.line && !ctx.startLine && ctx.enhance !== 'book') {
    menu.set('stop_all', {
      title: ui('Stop all generation and playback', '停止全部生成和播放'),
      run: stopAll,
    })
    bind('export_chapter_mp3', get('export'))
  }
  menu.set('change_language', {
    title: ui('Switch to Chinese', '切换至英文'),
    run: () => setLang(ctx.lang === 'zh' ? 'en' : 'zh'),
  })
  menu.set('open_voices', { title: ui('Show voices', '显示声音库'), run: () => openTarget('voices') })
  if (ctx.project || ctx.chapter)
    menu.set('show_inspector', {
      title: ui('Show inspector', '显示检查器'),
      run: () => openTarget('inspector'),
    })
  if (ctx.project && pjShown() && PJ.id === ctx.project && !PJ.busy && !PJ.drag) {
    menu.set('open_save_project_dialog', {
      title: ui('Save project as…', '项目另存为…'),
      run: () => get('pj-save').click(),
    })
    menu.set('view_project_licenses', {
      title: ui('Show project licenses', '查看项目许可'),
      run: () => get('pj-licence').click(),
    })
    menu.set('import_audio_or_video', {
      title: ui('Import audio or video…', '导入音频或视频…'),
      run: () => openTarget('import'),
    })
    // Also surface the manual parameter sheet for each compatible plugin.
    // A manual plan still passes through the editor's own review dialog.
    const selected = ctx.clip && PJ.sel === ctx.clip && pjClip(ctx.clip)
    for (const intent of PJ.intents || []) {
      if (intent.needs === 'clip' && (!selected || pjTrackOf(selected)?.locked)) continue
      if (pjIntentWhy(intent, selected) || !/^[a-z][a-z0-9-]{0,36}$/.test(intent.id)) continue
      const name = 'open_tool_' + intent.id.replaceAll('-', '_')
      menu.set(name, { title: ui('Open ', '打开') + loc(intent.title), run: () => pjIntent(intent.id) })
    }
  }
  if (ctx.voice && args[0].cast.some((v) => v.name === ctx.voice)) {
    const name = ctx.voice
    menu.set('open_voice_references', {
      title: ui('Show voice references', '查看参考音频'),
      run: () => editor.refs(name),
    })
  }
  if (ctx.line && ctx.line === editor.selected() + 1 && !ctx.project) {
    const row = document.getElementById('ln' + (ctx.line - 1))
    bind('open_direction_inspector', get('direct-line-tab'))
    bind('open_line_review', get('review-line-tab'))
    const actions = {
      orig: 'play_original_audio',
      review: 'inspect_line_issue',
      play: 'play_selected_line',
      edit: 'open_line_audio_editor',
      gen: 'generate_selected_line',
      direct: 'direct_selected_line',
    }
    const mutable = canChangeLine(ctx.line - 1)
    for (const [id, name] of Object.entries(actions)) {
      if (!mutable && ['edit', 'gen', 'direct'].includes(id)) continue
      bind(name, row?.querySelector<HTMLElement>('button[data-act="' + id + '"]:not(.stop)') || null)
    }
  }
  function bind(name: string, el: HTMLElement | null) {
    if (
      !el ||
      el.tagName !== 'BUTTON' ||
      el.matches(':disabled,[aria-disabled=true]') ||
      el.closest('dialog,[hidden],[inert]') ||
      !el.getClientRects().length ||
      getComputedStyle(el).visibility !== 'visible'
    )
      return
    const title = el.getAttribute('aria-label') || el.title || el.textContent?.trim()
    if (title && /^[a-z][a-z0-9_]{0,47}$/.test(name)) {
      const state = el.dataset.studioState
      const guard = state === undefined ? undefined : localGuard(el, 'host.' + name, state)
      menu.set(name, { title, guard, run: () => el.click() })
    }
  }
  for (const el of document.querySelectorAll<HTMLElement>(
    'button[data-studio-command],button[data-workspace]',
  )) {
    const name = el.dataset.studioCommand || 'show_' + el.dataset.workspace
    if (el.hasAttribute('data-requires-line') && (!ctx.line || ctx.line !== editor.selected() + 1)) continue
    if (!ctx.project && !ctx.chapter && el.closest('#main,#projview') && !el.closest('#toolbar .activity'))
      continue
    if (!menu.has(name)) bind(name, el)
  }
  reviewCommands(ctx, menu)
  return menu
}
