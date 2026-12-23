import { local, serverText, tr, type Localized } from '../../api/shared'
import { namePrefixes } from '../../api/names'
import { captions, ruler, stackClips, type Segment } from './layout'
import { production, strip } from '../production/workspace'
interface Track {
  id: string
  name: string
  kind: string
  layout?: string
  hidden?: boolean
  locked?: string
  gain_db?: number
  mute?: boolean
  solo?: boolean
}
interface Clip {
  gain_db?: number
  mute?: boolean
  locked?: string
  kind?: string
  id: string
  name: string
  track: string
  status?: string
  trim?: { fade_out_s?: number }
  payload?: { fit_s?: number; said?: Record<string, string> }
}
interface Narration {
  text: string
  voice: string
  wave?: string
  speaker?: string
  estimated: boolean
  start_s: number
  dur_s: number
}
declare const PJ: {
  p: null | { template?: { next?: Localized } }
  importErr: string
  sel: string
  extraClips?: string[]
  listen?: string
  t: number
  err: string
  zoom: number
  pps: number
  list: unknown
}
declare const AB: { lay: null | { lines: Narration[] }; err: string; zoom: number; pps: number }
declare const PJ_ACCEPT: string, PJ_HEAD: number, SEL: Record<string, number>, MODE: string
declare function abLines(): Narration[]
declare function abPj(): boolean
declare function abBook(): unknown
declare function abTotal(): number
declare function abKindName(kind: string): string
declare function lines(): { voice: string }[]
declare function color(s: string): string
declare function pjTotal(): number
declare function pjScale(box: HTMLElement, base: number, zoom: number): number
declare function pjTrack(id: string, change: Partial<Track>): void
declare function pjSetClipGain(id: string, db: number): void
declare function pjUnstack(id: string): void
declare function pjDelTrack(id: string): void
declare function pjTake(c: Clip): string | null
declare function pjTrim(c: Clip): number
declare function pjDur(c: Clip): number
declare function pjOver(c: Clip): number
declare function pjStart(c: Clip): number
declare function pjClipState(c: Clip): string
declare function pjHeard(c: Clip): { segments?: Segment[] } | null
declare function pjTracks(): Track[]
declare function pjClips(): Record<string, Clip>
declare function pjKind(kind: string): string
declare function pjImport(files: FileList): void
declare function pjLoad(): void
declare function pjArt(k: string): void
declare function pjDraw(canvas: HTMLCanvasElement): void
declare function openPop(menu: HTMLElement, button: HTMLElement): void
declare function evClock(time: number): string
declare function clock(time: number): string
declare function secs(time: number): string
declare function fmtDb(db: number): string
declare function tn(n: number, one: string, many: string): string

export const control = {
  time: (seconds: number) => evClock(Math.round(seconds * 10) / 10),
  update(prefix: string, id: string, changes: Partial<Track>) {
    if (prefix === 'pj') return pjTrack(id, changes)
    if (!abPj()) return
    if (changes.solo !== undefined) return production.soloLayer(id)
    return production.updateTrack(id, changes)
  },
  clipGain: (id: string, db: number) => pjSetClipGain(id, db),
  unstack: (id: string) => pjUnstack(id),
  remove: (id: string) => pjDelTrack(id),
  level: (db: number) => fmtDb(db),
  reload: () => pjLoad(),
  accept: () => PJ_ACCEPT,
  add: (e: MouseEvent) => openPop(document.getElementById('pjaddmenu')!, e.currentTarget as HTMLElement),
  importFiles(e: Event) {
    const el = e.target as HTMLInputElement
    if (el.files?.length) pjImport(el.files)
    el.value = ''
  },
  paint(canvas: HTMLCanvasElement) {
    if (canvas.dataset.key) pjArt(canvas.dataset.key)
    pjDraw(canvas)
  },
}

function clipView(c: Clip, locked: boolean, pps: number, prefix = '') {
  const key = pjTake(c),
    from = pjTrim(c),
    start = pjStart(c)
  const duration = !key && c.payload?.fit_s ? +c.payload.fit_s : pjDur(c)
  const name = prefix + (c.name || tr('Clip'))
  const state = c.status && c.status !== 'ok' ? c.status : pjOver(c) > 0.05 ? 'overrun' : ''
  const why =
    locked && c.status && c.status !== 'ok'
      ? tr('Its line has no audio yet: make it in the book.')
      : pjClipState(c)
  const said = key && c.payload?.said?.[key]
  const segments = pjHeard(c)?.segments ?? (said ? [{ start: 0, end: from + duration, text: said }] : [])
  const fade = Math.min(+(c.trim?.fade_out_s || 0), duration)
  return {
    id: c.id,
    name,
    state,
    selected: PJ.sel === c.id || !!PJ.extraClips?.includes(c.id),
    key: key || '',
    gain: c.gain_db || 0,
    muted: PJ.listen ? PJ.listen !== c.id : !!c.mute,
    isMuted: c.mute && !PJ.listen,
    editableAudio: !!key && !locked && !c.locked && c.kind !== 'video',
    from,
    duration,
    left: start * pps,
    width: Math.max(6, duration * pps),
    fade: fade * pps,
    fadeTitle: tr('Fades out over its last {s} s', { s: Math.round(fade * 10) / 10 }),
    title: [name, evClock(duration), why].filter(Boolean).join(' · '),
    captions: key ? captions(segments, from, duration, pps, PJ.t - start + from) : [],
  }
}

export function timelineView(box: HTMLElement, chapter: boolean) {
  const project = PJ.p,
    own = !chapter || abPj(),
    tracks = !chapter || (!!abBook() && PJ.list != null)
  const clips = own ? Object.values(pjClips()) : [],
    list = own ? pjTracks() : []
  const narration = chapter ? abLines() : []
  if (chapter && !narration.length)
    return {
      kind: 'message' as const,
      message: AB.err
        ? tr('Could not read the timeline: {err}', { err: AB.err })
        : AB.lay
          ? tr("The chapter's lines are shown here in time once it has some.")
          : '',
    }
  if (!chapter) {
    if (!project) return { kind: 'error' as const, message: PJ.err }
    if (!clips.length && (!list.length || project.template))
      return { kind: 'import' as const, message: local(project.template?.next), error: PJ.importErr }
  }
  const base = chapter ? Math.max(abTotal(), 10) * 1.04 : Math.max(pjTotal(), 20) * 1.1
  const pps = pjScale(box, base, chapter ? AB.zoom : PJ.zoom)
  if (chapter) AB.pps = pps
  if (own) PJ.pps = pps
  const solo = list.some((t) => t.solo),
    movable = list.filter((t) => !t.locked).length > 1
  const monitor = chapter ? strip.value : null
  const clipNumbers = namePrefixes(
    clips,
    (c) => c.id,
    (c) => c.name || tr('Clip'),
  )
  const trackNumbers = namePrefixes(
    list,
    (t) => t.id,
    (t) => t.name,
  )
  const byTrack = new Map<string, Clip[]>()
  for (const c of clips) {
    if (!byTrack.has(c.track)) byTrack.set(c.track, [])
    byTrack.get(c.track)!.push(c)
  }
  return {
    kind: 'tracks' as const,
    prefix: chapter ? 'ab' : 'pj',
    header: PJ_HEAD,
    pps,
    width: base * pps,
    add: tracks,
    movable,
    empty: !clips.length,
    ticks: ruler(base, pps).map((t) => {
      const value = t.precise ? evClock(t.time) : clock(t.time)
      return { x: t.x, label: chapter ? value.replace(/^(\d):/, '0$1:') : value }
    }),
    voiceQuiet: !!monitor?.solo,
    count: tn(narration.length, '1 line', '{n} lines'),
    narration: narration.map((x, i) => {
      const words = (x.text || '').replace(/\s+/g, ' ').trim(),
        name = tr('Line {n}', { n: i + 1 }),
        length = secs(+x.dur_s),
        cast = x.speaker || x.voice,
        voice = cast === 'NARRATOR' ? tr('Narrator') : cast
      return {
        words,
        selected: i === SEL[MODE],
        estimated: x.estimated,
        wave: x.estimated ? undefined : x.wave,
        voice,
        left: x.start_s * pps,
        width: Math.max(4, x.dur_s * pps),
        color: color(lines()[i]?.voice || x.voice),
        label: [name, voice, words.slice(0, 80)].filter(Boolean).join(' · '),
        title: [name, voice, words, x.estimated ? tr('no audio yet, about {s}', { s: length }) : length]
          .filter(Boolean)
          .join(' · '),
      }
    }),
    placeholders:
      tracks && !own ? ['music', 'effects'].map((kind) => ({ kind, name: abKindName(kind) })) : [],
    rows: tracks
      ? list.map((t) => ({
          ...t,
          prefix: trackNumbers.get(t.id) || '',
          gain: +(t.gain_db || 0),
          mute: monitor?.solo === t.id ? false : t.mute,
          solo: monitor ? monitor.solo === t.id : t.solo,
          canSolo: !monitor || production.canSolo(t.id),
          quiet: PJ.listen
            ? false
            : !t.locked &&
              (monitor?.narration || (monitor?.solo ? monitor.solo !== t.id : t.mute || (solo && !t.solo))),
          description: t.locked ? serverText(t.locked) : pjKind(t.kind),
          ...stackClips(
            (byTrack.get(t.id) ?? []).map((c) => clipView(c, !!t.locked, pps, clipNumbers.get(c.id))),
          ),
        }))
      : [],
  }
}
export type TimelineView = ReturnType<typeof timelineView>
