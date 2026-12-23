// Stage-local work from runtime.progress. Never render a legacy request fraction as an observation.
export interface Work {
  source: 'measured' | 'unknown' | 'estimated'
  stage: string
  fraction?: number
  completed?: number
  total?: number
  unit?: string
  elapsed_seconds?: number
  estimated_remaining_seconds?: number
  bytes_per_second?: number
}

const units: Record<string, [string, string]> = {
  steps: ['steps', '步'],
  chunks: ['chunks', '块'],
  items: ['items', '项'],
  segments: ['segments', '段'],
  seconds: ['s', '秒'],
}

export function measuredFraction(p?: Work | null) {
  if (p?.source !== 'measured') return
  const { completed, total } = p
  if (typeof completed !== 'number' || typeof total !== 'number' || !Number.isFinite(total) || total <= 0) return
  if (completed >= 0 && completed <= total) return completed / total
}

export function stageProgress(p?: Work, lang = 'en') {
  const zh = lang === 'zh'
  const value = measuredFraction(p)
  if (value !== undefined && p) {
    const unit = p.unit && Object.hasOwn(units, p.unit) ? units[p.unit][zh ? 1 : 0] : ''
    const display = (n: number) => String(Math.floor(n * 10) / 10)
    const text = unit && p.total && p.total >= 1 && (value === 1 || display(p.completed!) !== display(p.total))
      ? `${display(p.completed!)} / ${display(p.total)} ${unit}`
      : Math.floor(value * 100) + '%'
    return { value, text }
  }
  if (p?.source === 'estimated' && typeof p.fraction === 'number' && p.fraction >= 0 && p.fraction < 1) {
    const percent = Math.floor(100 * p.fraction)
    const left = p.estimated_remaining_seconds
    const seconds = left && Number.isFinite(left) && left > 0 ? Math.ceil(left) : 0
    const text = zh
      ? `预计 ${percent}%` + (seconds ? ` · 约剩 ${seconds} 秒` : '')
      : `Est. ${percent}%` + (seconds ? ` · ~${seconds}s left` : '')
    return { value: p.fraction, text }
  }
  return { value: undefined, text: '' }
}
