// The assistant's resource budgets (docs/ASSISTANT_MODELS.md, Resource budgets): labels and number formats shared by
// the panel's usage line and the Assistant limits card in Settings.

export type Budget = 'render_s' | 'audio_s' | 'decisions' | 'code_s' | 'storage_bytes' | 'memory_gb' | 'min_free_bytes'

export interface Usage {
  budget: Budget
  used: number
  limit: number
}

type Lang = 'en' | 'zh'

const LABELS: Record<Budget, [string, string]> = {
  render_s: ['render time', '渲染时间'],
  audio_s: ['generated audio', '生成音频'],
  decisions: ['model decisions', '模型决策'],
  code_s: ['program time', '程序时间'],
  storage_bytes: ['draft storage', '草稿存储'],
  memory_gb: ['model memory', '模型内存'],
  min_free_bytes: ['free disk kept', '保留磁盘空间'],
}

export function budgetLabel(budget: Budget, lang: Lang): string {
  const pair = LABELS[budget]
  return pair ? pair[lang === 'zh' ? 1 : 0] : budget
}

const GB = 1024 ** 3

/** A budget's value in the unit people read: minutes, GB, MB or a count. */
export function formatBudget(budget: Budget, value: number, lang: Lang): string {
  const zh = lang === 'zh'
  if (budget.endsWith('_bytes')) {
    return value >= GB ? `${(value / GB).toFixed(1)} GB` : `${Math.round(value / 1024 ** 2)} MB`
  }
  if (budget.endsWith('_s')) {
    return value >= 120 ? `${(value / 60).toFixed(1)} ${zh ? '分钟' : 'min'}` : `${Math.round(value)} ${zh ? '秒' : 's'}`
  }
  if (budget === 'memory_gb') return `${Math.round(value)} GB`
  return String(Math.round(value))
}

/** "Used · render time 2.0 min of 60.0 min · …" for what this conversation has used. */
export function usageLine(usage: Usage[] | undefined, lang: Lang): string {
  if (!usage?.length) return ''
  const zh = lang === 'zh'
  const parts = usage.map(
    (item) =>
      `${budgetLabel(item.budget, lang)} ${formatBudget(item.budget, item.used, lang)}${zh ? ' / ' : ' of '}${formatBudget(item.budget, item.limit, lang)}`,
  )
  return `${zh ? '已用' : 'Used'} · ${parts.join(' · ')}`
}
