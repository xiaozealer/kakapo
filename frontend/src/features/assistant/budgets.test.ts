import { describe, expect, it } from 'vitest'
import { formatBudget, usageLine } from './budgets'
import { fromUnit, toUnit, unitOf } from '../models/assistantLimits'

describe('assistant budgets', () => {
  it('shows only what the conversation used, in readable units', () => {
    expect(usageLine(undefined, 'en')).toBe('')
    expect(
      usageLine(
        [
          { budget: 'render_s', used: 150, limit: 3600 },
          { budget: 'storage_bytes', used: 50 * 1024 ** 2, limit: 10 * 1024 ** 3 },
        ],
        'en',
      ),
    ).toBe('Used · render time 2.5 min of 60.0 min · draft storage 50 MB of 10.0 GB')
    expect(usageLine([{ budget: 'decisions', used: 3, limit: 480 }], 'zh')).toBe('已用 · 模型决策 3 / 480')
  })

  it('formats seconds below two minutes as seconds', () => {
    expect(formatBudget('code_s', 42, 'en')).toBe('42 s')
  })

  it('converts the settings card units both ways', () => {
    expect(unitOf('render_s', 'en')).toBe('min')
    expect(toUnit('render_s', 3600)).toBe(60)
    expect(fromUnit('render_s', 60)).toBe(3600)
    expect(toUnit('storage_bytes', 10 * 1024 ** 3)).toBe(10)
    expect(fromUnit('storage_bytes', 2)).toBe(2 * 1024 ** 3)
    expect(toUnit('memory_gb', 48)).toBe(48)
    expect(unitOf('decisions', 'zh')).toBe('次')
  })
})
