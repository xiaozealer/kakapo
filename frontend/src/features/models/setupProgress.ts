import type { Work } from '../../progress'
export { measuredFraction as progressFraction } from '../../progress'

export type SetupProgress = Work

const num = (n: unknown): n is number => typeof n === 'number' && Number.isFinite(n)

export function bytes(n: number) {
  return n >= 1e9
    ? (n / 1e9).toFixed(2) + ' GB'
    : n >= 1e6
      ? (n / 1e6).toFixed(n < 1e7 ? 1 : 0) + ' MB'
      : Math.ceil(n / 1e3) + ' KB'
}

export function duration(seconds: number) {
  const s = Math.max(0, Math.round(seconds))
  if (s < 60) return s + ' s'
  if (s < 3600) return Math.floor(s / 60) + ' min ' + String(s % 60).padStart(2, '0') + ' s'
  return Math.floor(s / 3600) + ' h ' + String(Math.floor((s % 3600) / 60)).padStart(2, '0') + ' min'
}

type Tr = (text: string, vars?: Record<string, string | number>) => string

// "1.20 GB of 4.00 GB · 25.0 MB/s · about 2 min 10 s left": each part only when the server measured it. Bytes counted
// without a total the server trusts (source "unknown") are shown alone.
export function progressParts(p: SetupProgress | null | undefined, tr: Tr): string[] {
  if (!p || p.unit !== 'bytes' || !num(p.completed)) return []
  const parts = [
    p.source === 'measured' && num(p.total) && p.total > 0
      ? tr('{done} of {size}', { done: bytes(p.completed), size: bytes(p.total) })
      : tr('{done} downloaded', { done: bytes(p.completed) }),
  ]
  if (num(p.bytes_per_second)) parts.push(tr('{rate}/s', { rate: bytes(p.bytes_per_second) }))
  if (p.source === 'measured' && num(p.estimated_remaining_seconds))
    parts.push(tr('about {time} left', { time: duration(p.estimated_remaining_seconds) }))
  return parts
}
