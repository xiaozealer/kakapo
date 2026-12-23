import { nextTick } from 'vue'
import type { Command } from '../api/commands'
import type { Context } from '../features/assistant/protocol'
import { production } from '../features/production/workspace'
import { seekPosition } from './timeline'

declare const AB: {
  open: boolean
  sig: string
  lay?: { lines: { start_s: number }[] }
  cue: { i: number; at: number } | null
  t: number
}
declare const MODE: string, SEL: Record<string, number>
declare function abChapterShown(): boolean
declare function abClipSel(): boolean
declare function abAsk(): { ch?: { book: { id: string }; chapter: { n: number } }; sig: string }
declare function abTotal(): number
declare function abHead(follow: boolean): void
declare function abLineAt(seconds: number): { i: number; at: number }
declare function lines(): { res?: { url?: string } }[]
declare function select(index: number, focus: boolean, source: string): void
declare function toast(message: string): void

function chapter(ctx: Context) {
  if (!ctx.book || ctx.workspace !== 'script' || !abChapterShown() || !AB.open || abClipSel()) return
  const { ch, sig } = abAsk()
  if (ch?.book.id === ctx.book && ch.chapter.n === ctx.chapter && sig === AB.sig && AB.lay?.lines.length)
    return AB.lay.lines
}

// Use MixDesk's selector and change handler, never the persisted pace setting.
// Opening the mixer renders the selector on Vue's next tick. Recheck the line,
// recording and media element before dispatching the change.
function preview(ctx: Context, rate: number, ui: (en: string, zh: string) => string): Command | undefined {
  const n = ctx.line ?? ctx.playheadLine
  if (!n || n !== SEL[MODE] + 1 || ![0.85, 1, 1.05, 1.1, 1.15, 1.25, 1.5].includes(rate)) return
  const url = lines()[n - 1]?.res?.url
  const toggle = document.querySelector<HTMLButtonElement>('#mix-toggle')
  if (!url || !toggle || toggle.disabled || !toggle.getClientRects().length) return
  return {
    title: ui(`Preview line ${n} at ${rate}×`, `第 ${n} 行按 ${rate} 倍速试听`),
    async run() {
      if (toggle.getAttribute('aria-expanded') === 'false') {
        toggle.click()
        await nextTick()
      }
      const select = document.querySelector<HTMLSelectElement>('#chapter-mixer .preview-rate select')
      const audio = document.querySelector<HTMLAudioElement>('#chapter-mixer .preview-rate audio')
      if (
        !chapter(ctx) ||
        SEL[MODE] + 1 !== n ||
        lines()[n - 1]?.res?.url !== url ||
        !select ||
        select.disabled ||
        audio?.getAttribute('src') !== url ||
        !Array.from(select.options).some((o) => o.value === String(rate) && !o.disabled)
      )
        return toast(ui('Check the recording and reopen Mix controls.', '请检查录音并重新打开混音控制。'))
      select.value = String(rate)
      select.dispatchEvent(new Event('change', { bubbles: true }))
      select.focus()
    },
  }
}

// Resolve again on invocation. Only a single typed coordinate crosses the
// bridge. The live editor supplies all local ids, elements and media sources.
export function playbackCommand(ctx: Context, payload: unknown): Command | undefined {
  if (
    ctx.dirty ||
    ctx.direct ||
    ctx.rangeStart !== undefined ||
    document.querySelector('dialog[open]') ||
    !payload ||
    typeof payload !== 'object' ||
    Array.isArray(payload)
  )
    return
  const entries = Object.entries(payload)
  if (entries.length !== 1) return
  const [[key, value]] = entries
  const ui = (en: string, zh: string) => (ctx.lang === 'zh' ? zh : en)
  if (ctx.project) {
    const t = seekPosition(ctx, key, value)
    if (t === undefined) return
    return {
      title: ui(`Seek to ${t} s`, `跳转到 ${t} 秒`),
      run() {
        production.stop()
        production.showClip('', t)
      },
    }
  }
  const layout = chapter(ctx)
  if (!layout || typeof value !== 'number' || !Number.isFinite(value) || value < 0) return
  if (key === 'rate') return preview(ctx, value, ui)
  if (key === 'seconds' && value <= abTotal())
    return {
      title: ui(`Seek to ${value} s`, `跳转到 ${value} 秒`),
      run() {
        production.stop()
        AB.t = value
        AB.cue = abLineAt(value)
        abHead(true)
        select(AB.cue.i, true, 'playhead')
      },
    }
  if (!Number.isSafeInteger(value) || value < 1) return
  if (key === 'line' && layout[value - 1])
    return {
      title: ui(`Go to line ${value}`, `跳转到第 ${value} 行`),
      run: () => production.step(value - 1),
    }
  if (key === 'cue') {
    const tracks = new Set(production.tracks().map((t) => t.id))
    const cue = production.cues().filter((c) => tracks.has(c.track))[value - 1]
    if (cue && Number.isFinite(cue.start) && cue.start >= 0 && cue.start <= abTotal())
      return {
        title: ui(`Go to cue ${value} at ${cue.start} s`, `跳转到第 ${value} 个提示点（${cue.start} 秒）`),
        run: () => production.cue(cue.id, cue.start),
      }
  }
}
