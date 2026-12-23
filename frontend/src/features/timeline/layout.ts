export interface Segment {
  start: number
  end: number
  text: string
  speaker?: string
}
export function captions(segments: Segment[], from: number, duration: number, scale: number, time: number) {
  return segments.flatMap((s, i) => {
    const start = Math.max(s.start, from)
    const end = Math.min(Math.max(s.end, segments[i + 1]?.start ?? from + duration), from + duration)
    const width = (end - start) * scale - 2
    if (width < 18 || !s.text?.trim()) return []
    return [
      {
        ...s,
        text: (s.speaker ? s.speaker + ': ' : '') + s.text.trim(),
        active: time >= s.start && time < s.end,
        left: (start - from) * scale + 1,
        width,
      },
    ]
  })
}
export function ruler(seconds: number, scale: number) {
  const step = [0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600].find((s) => s * scale >= 64) ?? 1200
  return Array.from({ length: Math.floor(seconds / step + 1e-6) + 1 }, (_, i) => ({
    x: i * step * scale,
    time: i * step,
    precise: step < 1,
  }))
}

// Height is a view concern. Keep DOM order, project time and mixer routing untouched.
export function stackClips<T extends { left: number; width: number }>(clips: T[]) {
  const ends: number[] = []
  const rows = clips.map((c) => ({ ...c, lane: 0 }))
  for (const c of [...rows].sort((a, b) => a.left - b.left)) {
    const free = ends.findIndex((end) => end <= c.left + 0.001)
    c.lane = free < 0 ? ends.length : free
    ends[c.lane] = c.left + c.width
  }
  return { clips: rows, lanes: Math.max(1, ends.length) }
}
