// Units the Assistant limits card shows: minutes for times, GB for storage and memory, a count for decisions.
// The server stores seconds and bytes (kakapo/budgets.py).
import type { Budget } from '../assistant/budgets'

const GB = 1024 ** 3

export function unitOf(budget: Budget, lang: 'en' | 'zh'): string {
  if (budget.endsWith('_s')) return lang === 'zh' ? '分钟' : 'min'
  if (budget.endsWith('_bytes') || budget === 'memory_gb') return 'GB'
  return lang === 'zh' ? '次' : 'calls'
}

/** A stored value in the card's unit, rounded for display. */
export function toUnit(budget: Budget, value: number): number {
  if (budget.endsWith('_s')) return Math.round((value / 60) * 10) / 10
  if (budget.endsWith('_bytes')) return Math.round((value / GB) * 10) / 10
  return Math.round(value * 10) / 10
}

/** The card's value back in seconds or bytes. */
export function fromUnit(budget: Budget, value: number): number {
  if (budget.endsWith('_s')) return value * 60
  if (budget.endsWith('_bytes')) return value * GB
  return value
}
