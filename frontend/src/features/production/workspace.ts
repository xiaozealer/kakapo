// One adapter for the two editors. Vue never owns the timeline objects or a
// second copy of a chapter. On navigation, refresh the source before audition.
import type { ChapterReview } from '../chapters/chapterReview'
import { get } from '../../api/editor'
import { shallowRef } from 'vue'

declare const PJ: {
  id: string
  sel?: string
  p: { name: string; kind: string; tracks: unknown[]; clips: object } | null
}
interface TimelineLine {
  n: number
  key: string | null
  path: string | null
  text: string
  start_s: number
  dur_s: number
  estimated: boolean
}
declare function abAsk(): { ch: object | null; sig: string }
declare function abUrl(ch: object, rest: string): string
declare const AB: {
  open: boolean
  none: boolean
  sig: string
  lay: { lines: TimelineLine[] } | null
  t: number
  cue: { i: number; at: number } | null
  monitor?: { track?: string; narration?: boolean } | null
}
declare const PLAYER: { pause(): void; paused: boolean }
declare const PLAYALL: boolean, PLAY_I: number | null
declare function reviewChapter(inline: true): Promise<ChapterReview | undefined>
declare function chapterReviewSource(): ChapterReview | undefined
declare function openChapter(id: string, n: number): Promise<void>
declare function ownOpen(n: number): Promise<void>
declare function openProject(id: string): Promise<void>
declare function loadProjects(): Promise<void>
declare function pjSelect(id: string): void
declare function pjSeek(at: number): void
declare function pjHead(follow: boolean): void
declare function pjShown(): boolean
declare function pjTimeline(): void
declare function pjPause(): void
declare function pjAuditionStop(): void
declare function stopPlayAll(): void
declare function playAll(): void
declare function playUrl(
  url: string,
  i: number,
  at?: number,
  opt?: { db: number; pan: number | null },
): void
declare function lines(): { res?: { url: string } }[]
declare function lineDb(layout: unknown, index: number): number
declare function linePan(layout: unknown, index: number): number | null
declare function abRender(): void
declare function abSceneReady(): Promise<boolean>
declare function abPj(): boolean
declare function abHead(): void
declare function abHasMix(track?: string): boolean
declare function abMonitor(target: typeof AB.monitor): void
declare function exportMp3(): Promise<void>
declare function abMusicStop(): void
declare function abMusicSync(t: number): void
declare function abLive(): boolean
declare function abLineSelected(): void
declare function select(i: number, focus?: boolean): void
declare function reviewAdvice(code: string, voice?: string): string
interface Track {
  id: string
  name: string
  kind: string
  mute?: boolean
  solo?: boolean
  gain_db?: number
  locked?: boolean
}
declare function pjTracks(): Track[]
declare function pjClips(): Record<string, { id: string; name: string; track: string }>
declare function pjTrack(id: string, patch: Partial<Track>): Promise<unknown>
declare function abNow(): number
declare function pjStart(clip: unknown): number

// Don't serialize a transcript on each paint or expose it in a reactive store.
// The editor publishes a new snapshot after each successful project load.
let last: typeof PJ.p = null,
  revision = 0
export function currentProject() {
  if (!pjShown() || !PJ.id) return null
  if (last !== PJ.p) {
    last = PJ.p
    revision++
  }
  return {
    id: PJ.id,
    revision: String(revision),
    kind: PJ.p?.kind || 'general',
    title: PJ.p?.name || '',
    ready: !!PJ.p,
  }
}
export const strip = shallowRef({
  open: false,
  playing: false,
  narration: false,
  solo: '',
  layer: '',
  backing: false,
  scored: false,
})
const layout = shallowRef<typeof AB.lay>()
// Folding the mixer doesn't change chapter time. A pending layout for edited
// text, a different recording or a different chapter must not supply offsets.
export function reviewTimes(url: string) {
  if (!layout.value || AB.lay !== layout.value) return
  const { ch, sig } = abAsk()
  if (ch && AB.sig === sig && abUrl(ch, '/review') === url) return layout.value.lines
}
export const lineTimes = shallowRef<TimelineLine[]>()
export function syncStrip() {
  layout.value = AB.none ? null : AB.lay
  lineTimes.value = AB.open ? layout.value?.lines : undefined
  const solo = AB.monitor?.track || ''
  strip.value = {
    open: AB.open,
    playing: abLive(),
    scored: abPj(),
    backing: abHasMix(),
    narration: !!AB.monitor?.narration,
    solo,
    layer: solo ? pjTracks().find((track) => track.id === solo)?.name || solo : '',
  }
}
export const production = {
  tracks: () =>
    abPj()
      ? pjTracks()
          .filter((t) => !t.locked)
          .map((t) => ({ ...t }))
      : [],
  cues: () =>
    abPj()
      ? Object.values(pjClips())
          .map((c) => ({ ...c, start: pjStart(c) }))
          .sort((a, b) => a.start - b.start)
      : [],
  async updateTrack(track: string, patch: Partial<Pick<Track, 'name' | 'gain_db' | 'mute' | 'solo'>>) {
    if (!abPj() || !pjTracks().some((t) => t.id === track && !t.locked)) return
    const owner = PJ.id
    if (patch.mute && AB.monitor?.track === track) abMonitor(null)
    await pjTrack(track, patch)
    if (PJ.id === owner && abPj() && abLive()) {
      abMusicStop()
      abMusicSync(abNow())
    }
  },
  cue(id: string, time: number) {
    if (!abPj()) return
    production.stop()
    AB.cue = null
    AB.t = time
    abHead()
    pjSelect(id)
    get('abbody')
      .querySelector<HTMLElement>('[data-cid="' + CSS.escape(id) + '"]')
      ?.scrollIntoView({ block: 'nearest', inline: 'center' })
  },
  source: () => chapterReviewSource(),
  scan: () => reviewChapter(true),
  async sceneSource() {
    const saved = await reviewChapter(true)
    if (saved && (await abSceneReady())) return saved
  },
  advice: (code: string, voice?: string) => reviewAdvice(code, voice),
  async visit(url: string) {
    const address = /^\/api\/books\/([^/]+)\/chapters\/(\d+)\/review$/.exec(url)
    if (!address) return
    if (chapterReviewSource()?.url !== url) {
      const [, id, n] = address
      if (id === '000000000000') await ownOpen(+n)
      else await openChapter(decodeURIComponent(id), +n)
    }
    const s = chapterReviewSource()
    if (s?.url === url) return s
  },
  async openRecording(id: string) {
    if (!pjShown() || PJ.id !== id) await openProject(id)
    return pjShown() && PJ.id === id && !!PJ.p
  },
  async openScene(address: string, id: string) {
    await loadProjects()
    if (pjShown() || chapterReviewSource()?.url !== address) return false
    return production.openRecording(id)
  },
  selection: () => (pjShown() ? PJ.sel || '' : ''),
  showClip(id: string, at?: number) {
    if (!pjShown() || (id && !pjClips()[id])) return
    if (id) pjSelect(id)
    if (at !== undefined && Number.isFinite(at)) {
      pjSeek(at)
      pjHead(true)
    }
  },
  stop() {
    stopPlayAll()
    PLAYER.pause()
    if (pjShown()) {
      pjPause()
      pjAuditionStop()
    }
  },
  refresh() {
    if (pjShown()) pjTimeline()
    else if (AB.open) {
      abRender()
      abLineSelected()
    }
  },
  soloNarration() {
    abMonitor(AB.monitor?.narration ? null : { narration: true })
  },
  soloLayer(track: string) {
    abMonitor(AB.monitor?.track === track ? null : { track })
  },
  canSolo: (track: string) => abHasMix(track),
  clearMonitor() {
    if (AB.monitor) abMonitor(null)
  },
  exportChapter: () => exportMp3(),
  enhance() {
    window.dispatchEvent(new Event('studio:enhance'))
  },
  step(i: number) {
    const item = AB.lay?.lines[i]
    if (!item) return
    production.stop()
    AB.cue = null
    AB.t = item.start_s
    abHead()
    select(i)
    get('ln' + i)?.scrollIntoView({ block: 'nearest' })
  },
  toggle(i: number) {
    // This compact transport only auditions audio already on disk. The separate
    // Play All command can intentionally generate missing lines.
    if (PLAYALL) return playAll()
    if (!PLAYER.paused) return PLAYER.pause()
    const url = lines()[i]?.res?.url
    if (!url) return
    const line = AB.lay?.lines[i]
    const offset = line ? AB.t - line.start_s : 0
    if (line && !line.estimated)
      playUrl(url, i, PLAY_I === i ? undefined : offset > 0 && offset < line.dur_s ? offset : 0, {
        db: lineDb(AB.lay, i),
        pan: linePan(AB.lay, i),
      })
  },
}
