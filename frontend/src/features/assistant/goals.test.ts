import { describe, expect, it } from 'vitest'
import { continues, goalButtons, goalHolder, goalLine, mayContinue, type Goal } from './goals'

const goal: Goal = { objective: 'Tidy the interview', status: 'active', rounds: 2, continue: true }

describe('assistant goals', () => {
  it('describes the goal in the panel language', () => {
    expect(goalLine(undefined, 'en')).toBe('')
    expect(goalLine(goal, 'en')).toBe('Goal · working · round 2')
    expect(goalLine({ ...goal, status: 'paused', reason: 'awaiting approval' }, 'zh')).toBe(
      '目标 · 已暂停 · 第 2 轮 · 等待你的确认',
    )
    expect(
      goalLine({ ...goal, status: 'stopped', reason: 'no new finished stage or draft in 3 rounds' }, 'zh'),
    ).toBe('目标 · 已停止 · 第 2 轮 · 多轮没有进展')
  })

  it('continues only an active goal the server lets continue, in Autonomous mode', () => {
    expect(continues(goal, 'autonomous')).toBe(true)
    expect(continues(goal, 'interactive')).toBe(false)
    expect(continues({ ...goal, continue: false }, 'autonomous')).toBe(false)
    expect(continues({ ...goal, status: 'paused' }, 'autonomous')).toBe(false)
    expect(continues(undefined, 'autonomous')).toBe(false)
  })

  it('keeps the goal row on the newest answered exchange while a round runs or after it stopped', () => {
    const answered: { reply?: { goal?: Goal }; failed?: string } = { reply: { goal } }
    expect(goalHolder([answered, {}])).toBe(answered)
    expect(goalHolder([answered, { failed: 'Stopped' }])).toBe(answered)
    expect(goalHolder([answered, { reply: {} }])).toBeUndefined()
    expect(goalHolder([])).toBeUndefined()
  })

  it('offers Pause and Stop while a round runs, and Resume only when idle and nothing waits', () => {
    expect(goalButtons(goal, { busy: true })).toMatchObject({ pause: true, resume: false, stop: true })
    const paused: Goal = { ...goal, status: 'paused', continue: false }
    expect(goalButtons(paused, { busy: true })).toMatchObject({ pause: false, resume: false, stop: true })
    expect(goalButtons(paused, { busy: false })).toMatchObject({ resume: true, resumeLabel: ['Resume', '继续'] })
    expect(goalButtons(paused, { busy: false, waiting: true }).resume).toBe(false)
    const starts = { ...paused, reason: 'waiting for the user to start it' }
    expect(goalButtons(starts, { busy: false }).resumeLabel).toEqual(['Start', '开始'])
    expect(goalLine({ ...starts, rounds: 0 }, 'zh')).toBe('目标 · 已暂停 · 等待你开始')
    expect(goalButtons({ ...goal, status: 'stopped' }, { busy: false })).toMatchObject({ pause: false, stop: false })
  })

  it('continues after the user declined the card the goal waited for', () => {
    const dismissed = { dismissed: true }
    expect(mayContinue(dismissed, { current: true, busy: false })).toBe(false)
    expect(mayContinue(dismissed, { current: true, busy: false, declined: true })).toBe(true)
    expect(mayContinue({ stale: true, dismissed: true }, { current: true, busy: false, declined: true })).toBe(false)
    expect(mayContinue({}, { current: false, busy: false })).toBe(false)
    expect(mayContinue({}, { current: true, busy: true })).toBe(false)
  })
})
