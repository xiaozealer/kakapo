import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { apply, emptyState, type ActivityEvent, type Progress, type RunState } from './activity'
import {
  activeStep,
  composerStatus,
  countsText,
  finishingStep,
  humanize,
  notable,
  progressFraction,
  progressText,
  sameText,
  shortSeconds,
  stepLabel,
  stepRows,
  summarize,
  summaryLine,
  timeline,
} from './liveStatus'

function run(events: Record<string, unknown>[]): RunState {
  let state = emptyState('r')
  events.forEach(
    (e, i) => (state = apply(state, { seq: i + 1, run: 'r', at: 1000 + i * 100, ...e } as ActivityEvent)),
  )
  return state
}

describe('labels', () => {
  it('uses labels, Chinese labels, humanised names and model names', () => {
    expect(humanize('read_chapter')).toBe('Read chapter')
    expect(humanize('listModels')).toBe('List models')
    const tool = { kind: 'tool' as const, name: 'excerpt', label: 'Read chapter', label_zh: '读取章节' }
    expect(stepLabel(tool, 'en')).toBe('Read chapter')
    expect(stepLabel(tool, 'zh')).toBe('读取章节')
    expect(stepLabel({ kind: 'tool', name: 'list_models' }, 'zh')).toBe('List models')
    expect(stepLabel({ kind: 'model', name: 'decide' }, 'en')).toBe('Thinking')
    expect(stepLabel({ kind: 'model', name: 'decide' }, 'zh')).toBe('思考中')
    expect(stepLabel({ kind: 'model', name: 'write' }, 'zh')).toBe('撰写回复')
    expect(stepLabel({ kind: 'load', name: 'gemma', label: 'Gemma 4' }, 'en')).toBe('Loading Gemma 4')
    expect(stepLabel({ kind: 'load', name: 'gemma', label: 'Gemma 4' }, 'zh')).toBe('正在加载 Gemma 4')
  })
})

describe('progress', () => {
  it('reports only measured values', () => {
    expect(progressText({ done: 14, total: 24 })).toBe('14 / 24')
    expect(progressText({ frac: 0.425 })).toBe('43%')
    expect(progressText({ current: 'Rain' })).toBe('')
    expect(progressFraction({ done: 6, total: 24 })).toBe(0.25)
    expect(progressFraction({ done: 6 })).toBeUndefined()
    expect(countsText({ done: 14, total: 24, failed: 1 }, 'en')).toBe(
      '13 completed · 1 failed · 10 remaining',
    )
    expect(countsText({ done: 14, total: 24 }, 'zh')).toBe('已完成 14 · 剩余 10')
    expect(countsText({ done: 14 }, 'en')).toBe('')
  })

  it('formats per-row time', () => {
    expect(shortSeconds(1.234)).toBe('1.2s')
    expect(shortSeconds(42.9)).toBe('42s')
    expect(shortSeconds(65)).toBe('1:05')
  })
})

describe('summary line', () => {
  it('says how long and how many actions, in English and Chinese', () => {
    expect(summaryLine({ elapsed: 42, actions: 12 }, 'en')).toBe('Worked for 42 seconds · 12 actions')
    expect(summaryLine({ elapsed: 42, actions: 12 }, 'zh')).toBe('处理了 42 秒 · 12 个操作')
    expect(summaryLine({ elapsed: 0.3, actions: 1 }, 'en')).toBe('Worked for 1 second · 1 action')
    expect(summaryLine({ elapsed: 125, actions: 0 }, 'en')).toBe('Worked for 2 minutes 5 seconds')
    expect(summaryLine({ elapsed: 120, actions: 3 }, 'zh')).toBe('处理了 2 分钟 · 3 个操作')
  })
})

describe('composer status', () => {
  const started = { type: 'run.started', kind: 'turn' }
  it('falls back to the phase text when no step arrived', () => {
    expect(composerStatus(undefined, 'Planning', 'en')).toBe('Planning')
    expect(composerStatus(run([started]), 'Planning', 'en')).toBe('Planning')
  })

  it('shows the active step: loading model, tool label and job progress', () => {
    const loading = run([
      started,
      { type: 'step.started', step: 's1', kind: 'load', name: 'm', label: 'Qwen3 8B' },
    ])
    expect(composerStatus(loading, 'Planning', 'en')).toBe('Loading Qwen3 8B')
    const job = run([
      started,
      { type: 'step.started', step: 's1', kind: 'job', name: 'render', label: 'Rendering effects' },
      { type: 'step.progress', step: 's1', done: 14, total: 24 },
    ])
    expect(composerStatus(job, 'Rendering preview', 'en')).toBe('Rendering effects · 14 / 24')
    const ended = run([
      started,
      { type: 'step.started', step: 's1', kind: 'tool', name: 'excerpt' },
      { type: 'step.ended', step: 's1', status: 'ok', elapsed: 1 },
    ])
    expect(composerStatus(ended, 'Planning', 'zh')).toBe('Planning')
  })

  it('takes the most recent running step, nested or not', () => {
    const state = run([
      started,
      { type: 'step.started', step: 's1', kind: 'model', name: 'decide' },
      {
        type: 'step.started',
        step: 's2',
        kind: 'tool',
        name: 'excerpt',
        label: 'Read chapter',
        parent: 's1',
      },
    ])
    expect(activeStep(state)?.step).toBe('s2')
  })

  it('knows when Stop has to wait for a step that cannot be cancelled', () => {
    const state = run([
      started,
      { type: 'step.started', step: 's1', kind: 'job', name: 'apply', cancelable: false },
    ])
    expect(finishingStep(state)).toBe(true)
    expect(
      finishingStep(
        run([started, { type: 'step.started', step: 's1', kind: 'tool', name: 'x', cancelable: true }]),
      ),
    ).toBe(false)
    expect(finishingStep(undefined)).toBe(false)
  })
})

describe('rows, timeline and summary', () => {
  const state = run([
    { type: 'run.started', kind: 'turn' },
    { type: 'step.started', step: 's1', kind: 'model', name: 'decide' },
    { type: 'text.delta', message: 'm1', text: 'Let me read the chapter.', after: 's1' },
    { type: 'text.ended', message: 'm1' },
    { type: 'step.ended', step: 's1', status: 'ok', elapsed: 0.5 },
    { type: 'step.started', step: 's2', kind: 'tool', name: 'excerpt', label: 'Read chapter' },
    { type: 'step.started', step: 's3', kind: 'tool', name: 'lines', parent: 's2' },
    { type: 'step.ended', step: 's3', status: 'failed', elapsed: 0.1, code: 'Timeout' },
    { type: 'step.ended', step: 's2', status: 'ok', elapsed: 1.2, detail: '43 lines' },
    { type: 'step.started', step: 's4', kind: 'tool', name: 'excerpt', attempt: 2 },
    { type: 'text.delta', message: 'm2', text: 'Discarded', after: 's4' },
    { type: 'text.ended', message: 'm2', discarded: true },
    { type: 'step.ended', step: 's4', status: 'ok', elapsed: 0.3 },
    { type: 'step.started', step: 's5', kind: 'model', name: 'write' },
    { type: 'text.delta', message: 'm3', text: 'Here is **the plan**', after: 's5' },
  ])

  it('nests child steps and interleaves commentary; the last text is the reply tail', () => {
    const view = timeline(state)
    expect(view.items.map((i) => i.key)).toEqual(['s:s1', 'm:m1', 's:s2', 's:s4', 's:s5'])
    expect(view.tail).toMatchObject({ text: 'Here is **the plan**', streaming: true })
    const rows = stepRows(state.order.map((id) => state.steps[id]))
    expect(rows.map((r) => r.id)).toEqual(['s1', 's2', 's4', 's5'])
    expect(rows[1].children.map((r) => r.id)).toEqual(['s3'])
    expect(notable(rows).map((r) => [r.id, r.status])).toEqual([['s3', 'failed']])
  })

  it('summarises a run from its live state when no summary arrived', () => {
    const summary = summarize(state)
    expect(summary.actions).toBe(3)
    // s5 is still running: a summary never guesses its outcome.
    expect(summary.steps.map((s) => [s.id, s.status])).toEqual([
      ['s1', 'ok'],
      ['s2', 'ok'],
      ['s3', 'failed'],
      ['s4', 'ok'],
    ])
    expect(summary.steps[1]).toMatchObject({ label: 'Read chapter', detail: '43 lines', elapsed: 1.2 })
    expect(summary.elapsed).toBeGreaterThan(0)
  })

  it('matches streamed text to the final prose so it is not shown twice', () => {
    expect(sameText('Here is **the plan**', 'Here is the plan')).toBe(true)
    expect(sameText('Let me read the chapter.', 'Here is the plan')).toBe(false)
    expect(sameText('x', undefined)).toBe(false)
  })
})

// The progress contract the backend's reporter is checked against too (tests/fixtures/live_progress_contract.json).
describe('the shared progress contract', () => {
  const contract = JSON.parse(
    readFileSync(
      fileURLToPath(new URL('../../../../tests/fixtures/live_progress_contract.json', import.meta.url)),
      'utf8',
    ),
  ) as { cases: { name: string; progress: Progress; en: string; zh: string }[] }
  it.each(contract.cases.map((c) => [c.name, c] as const))('%s', (_name, c) => {
    expect(countsText(c.progress, 'en')).toBe(c.en)
    expect(countsText(c.progress, 'zh')).toBe(c.zh)
    // A finished batch reads as finished, whatever failed in it.
    if (c.progress.done !== undefined && c.progress.done === c.progress.total)
      expect(progressFraction(c.progress)).toBe(1)
  })
})
