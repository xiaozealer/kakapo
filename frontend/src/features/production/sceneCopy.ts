import { serverText } from '../../api/shared'

export interface SceneLine {
  id: string
  text: string
  speaker: string
  gap_s: number
  seconds: number | null
}
export interface Selection {
  title: string
  revision: string
  lines: SceneLine[]
}

export function passage(lines: SceneLine[], first: number, last: number) {
  const count = last - first + 1
  if (
    !Number.isInteger(first) ||
    !Number.isInteger(last) ||
    first < 0 ||
    last >= lines.length ||
    count < 1 ||
    count > 32
  )
    return { error: 'count' } as const
  let duration = 0
  const speakers = new Set<string>()
  for (let i = first; i <= last; i++) {
    const line = lines[i]
    if (!line.id || !line.seconds || !Number.isFinite(line.seconds) || line.seconds < 0)
      return { error: 'audio' } as const
    if (i > first && (!Number.isFinite(line.gap_s) || line.gap_s < 0)) return { error: 'duration' } as const
    duration += line.seconds + (i > first ? line.gap_s : 0)
    if (line.speaker) speakers.add(line.speaker)
  }
  if (!Number.isFinite(duration) || duration < 2 || duration > 90) return { error: 'duration' } as const
  return { duration, count, speakers: speakers.size }
}

// A short complete chapter fits in one scene. On a long one, start at the
// selected line. Do not silently step past a missing performance.
export function initialPassage(lines: SceneLine[], selected: number) {
  if (!passage(lines, 0, lines.length - 1).error) return [0, lines.length - 1] as const
  const first = Number.isInteger(selected) && selected >= 0 && selected < lines.length ? selected : 0
  let last = first
  if (lines[first]?.seconds) {
    let seconds = lines[first].seconds
    for (let i = first + 1; i < Math.min(lines.length, first + 32); i++) {
      const next = lines[i]
      if (!next.seconds || seconds + next.gap_s + next.seconds > 90) break
      seconds += next.gap_s + next.seconds
      last = i
    }
  }
  return [first, last] as const
}

export async function sceneRequest<T>(address: string, signal: AbortSignal, choice?: object): Promise<T> {
  if (!/^\/api\/books\/[a-f0-9]{12}\/chapters\/\d+\/review$/.test(address))
    throw new Error(serverText('Unknown chapter.'))
  const response = await fetch(address.replace(/\/review$/, '/scene-copy'), {
    method: choice ? 'POST' : 'GET',
    headers: choice ? { 'Content-Type': 'application/json' } : undefined,
    body: choice ? JSON.stringify(choice) : undefined,
    cache: 'no-store',
    signal,
  })
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}))
    throw new Error(serverText(typeof detail === 'string' ? detail : response.statusText))
  }
  return response.json()
}
