import { serverText } from '../../api/shared'

type State = 'waiting' | 'checked' | 'locked' | 'muted' | 'missing' | 'failed'
type Coverage = 'checked' | 'absent' | 'insufficient' | 'unavailable' | 'invalid'
interface Level {
  rms_db: number
  peak_db: number
  seconds: number
  rails: number
}
export interface Finding {
  code: 'quiet' | 'saturation' | 'hum' | 'silent'
  speaker: string
  reference: string
  difference_db: number
  gain_db: number
  examples: number[]
  ends: number[]
  at_s: number
  seconds: number
  hz: number
}
export interface Inspection {
  ticket: string | null
  undo: boolean
  model: string | null
  speakers: Coverage
  signal: Level
  overlap_s: number
  levels: Record<string, Level>
  issues: Finding[]
}
export interface Row {
  id: string
  name: string
  start: number
  from: number
  take: string
  base: string
  state: State
  review?: Inspection
  error?: string
  segments?: Segment[]
}
type Segment = { start: number; end: number; text: string }
export type Scope = 'passage' | 'speaker'
export type Selection = { index: number; example: number; scope: Scope }
interface Track {
  id: string
  kind: string
  locked?: string
  hidden?: boolean
  mute?: boolean
  solo?: boolean
}
interface Clip {
  id: string
  name: string
  track: string
  kind: string
  status: string
  start_s: number
  trim?: { start_s: number }
  takes: string[]
  chosen: number
  checks?: { transcript?: { take?: string; segments?: Segment[] } }
}
interface Project {
  id: string
  tracks: Track[]
  clips: Record<string, Clip>
}
declare const PJ: { p: Project | null; id: string }
declare function pjLoad(): Promise<void>
declare function pjPause(): void
declare function pjAuditionStop(): void

export function projectRows(p: Project): Row[] {
  const tracks = new Map(p.tracks.map((t) => [t.id, t]))
  const solo = p.tracks.some((t) => t.solo)
  const rows: Row[] = []
  for (const clip of Object.values(p.clips)) {
    const track = tracks.get(clip.track)
    if (!track || !['dialogue', 'reference'].includes(track.kind) || clip.kind !== 'audio') continue
    const take = clip.takes[clip.chosen] ?? ''
    const transcript = clip.checks?.transcript
    let state: State = 'waiting'
    if (track.locked || track.hidden) state = 'locked'
    else if (track.mute || (solo && !track.solo)) state = 'muted'
    else if (clip.status !== 'ok' || !take) state = 'missing'
    rows.push({
      id: clip.id,
      name: clip.name || clip.id,
      take,
      start: clip.start_s,
      from: clip.trim?.start_s || 0,
      base:
        '/api/projects/' + encodeURIComponent(p.id) + '/clips/' + encodeURIComponent(clip.id) + '/review/',
      state,
      segments:
        transcript?.take === take && Array.isArray(transcript.segments) ? transcript.segments : undefined,
    })
  }
  return rows.sort((a, b) => a.start - b.start)
}

// Match a passage to the active transcript by source time. Display words are
// context only and never determine where an audio edit starts or ends.
export function passageList(row: Row, finding: Finding) {
  const segments = (row.segments || [])
    .filter(
      (s) =>
        Number.isFinite(s?.start) &&
        Number.isFinite(s?.end) &&
        s.end > s.start &&
        typeof s.text === 'string',
    )
    .sort((a, b) => a.start - b.start)
  let first = 0
  return finding.ends.map((end, index) => {
    const start = finding.examples[index]
    while (first < segments.length && segments[first].end <= start) first++
    const phrases = []
    for (let i = first; i < segments.length && segments[i].start < end; i++) {
      if (segments[i].end > start) phrases.push(segments[i].text)
    }
    return { index, start, duration: end - start, text: phrases.join(' '), first }
  })
}

// Diarization often splits one sentence around a breath. Show its words once,
// keeping each measured interval separately selectable and reversible.
export function passageGroups(passages: ReturnType<typeof passageList>) {
  const groups: (typeof passages)[] = []
  for (const passage of passages) {
    const last = groups.at(-1)
    if (passage.text && last && last[0].first === passage.first && last[0].text === passage.text)
      last.push(passage)
    else groups.push([passage])
  }
  return groups
}

export const session = {
  rows: (pid: string) => (PJ.p?.id === pid ? projectRows(PJ.p) : []),
  pause() {
    pjPause()
    pjAuditionStop()
  },
  async reload(pid: string) {
    if (pid === PJ.id) await pjLoad()
  },
}

async function post(row: Row, action: string, data: object, signal?: AbortSignal) {
  const result = await fetch(row.base + action, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ take: row.take, ...data }),
    signal,
  })
  if (!result.ok) {
    const body = await result.json().catch(() => ({}))
    throw new Error(serverText(body.detail || result.statusText))
  }
  return result
}

export async function inspect(row: Row, signal: AbortSignal, identify = false): Promise<Row> {
  try {
    const result = await post(row, 'inspect', { identify }, signal)
    return { ...row, state: 'checked', review: await result.json(), error: undefined }
  } catch (e) {
    return { ...row, state: 'failed', review: undefined, error: (e as Error).message }
  }
}

export async function excerpts(row: Row, selection: Selection, signal: AbortSignal): Promise<Blob[]> {
  const review = row.review!
  const choices = review.issues[selection.index].gain_db ? [false, true] : [false]
  return Promise.all(
    choices.map(async (corrected) => {
      const result = await post(row, 'listen', { ticket: review.ticket, ...selection, corrected }, signal)
      return result.blob()
    }),
  )
}

export async function choose(row: Row, selection: Selection, action: 'apply' | 'undo') {
  const result = await post(row, action, { ticket: row.review?.ticket, ...selection })
  return result.json() as Promise<{ take: string; measured?: Level }>
}
