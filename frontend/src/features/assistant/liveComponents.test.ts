import { describe, expect, it } from 'vitest'
import { createSSRApp, h, type Component } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { apply, emptyState, type ActivityEvent, type RunState } from './activity'
import ActivityLog from './ActivityLog.vue'
import ActivitySummary from './ActivitySummary.vue'
import QueuedMessages from './QueuedMessages.vue'
import RunProgress from './RunProgress.vue'
import { summarize, timeline } from './liveStatus'

const en = (a: string) => a
const zh = (_: string, b: string) => b
const render = (component: Component, props: Record<string, unknown>) =>
  renderToString(createSSRApp({ render: () => h(component, props) })).then((html) =>
    html.replace(/<!--[^>]*-->/g, '').replace(/\s+/g, ' '),
  )
const text = (html: string) =>
  html
    .replace(/<[^>]+>/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()

function run(events: Record<string, unknown>[]): RunState {
  let state = emptyState('r')
  events.forEach(
    (e, i) => (state = apply(state, { seq: i + 1, run: 'r', at: 1000 + i * 100, ...e } as ActivityEvent)),
  )
  return state
}
const turn = run([
  { type: 'run.started', kind: 'turn' },
  {
    type: 'step.started',
    step: 's1',
    kind: 'tool',
    name: 'excerpt',
    label: 'Read chapter',
    label_zh: '读取章节',
  },
  { type: 'step.ended', step: 's1', status: 'ok', elapsed: 1.2, detail: '43 lines' },
  {
    type: 'step.started',
    step: 's2',
    kind: 'tool',
    name: 'list_models',
    label: 'Checked available models',
  },
  { type: 'step.ended', step: 's2', status: 'refused', elapsed: 0.2, code: 'NotAllowed' },
  {
    type: 'step.started',
    step: 's3',
    kind: 'tool',
    name: 'plan_effects',
    label: 'Planning contextual sound effects',
    attempt: 2,
  },
])

describe('activity log', () => {
  it('shows real steps with marks, details, retries and live elapsed time', async () => {
    const html = await render(ActivityLog, {
      items: timeline(turn).items,
      lang: 'en',
      now: 1500 + 3200,
      ui: en,
    })
    const shown = text(html)
    expect(shown).toContain('✓ Read chapter · 43 lines (Done) 1.2s')
    expect(shown).toContain('⊘ Checked available models (Refused) 0.2s')
    expect(shown).toContain('Planning contextual sound effects… · Retry · attempt 2 (In progress) 3.2s')
    expect(html).toContain('activity-shimmer')
    expect(html).toContain('aria-expanded="false"') // the refused row has details to open
  })

  it('uses Chinese labels', async () => {
    const html = await render(ActivityLog, { items: timeline(turn).items, lang: 'zh', now: 0, ui: zh })
    expect(text(html)).toContain('✓ 读取章节 · 43 lines (完成) 1.2s')
  })
})

describe('summary', () => {
  it('collapses a finished run and keeps problems visible', async () => {
    const summary = { ...summarize(turn), elapsed: 42, actions: 12 }
    const html = await render(ActivitySummary, { summary, lang: 'en', ui: en })
    expect(text(html)).toContain('! Worked for 42 seconds · 12 actions')
    expect(html).toContain('aria-expanded="false"')
    expect(text(html)).toContain('Checked available models (Refused)')
    expect(text(html)).not.toContain('Read chapter')
  })

  it('renders nothing for a run without steps', async () => {
    expect(
      text(
        await render(ActivitySummary, {
          summary: { elapsed: 1, actions: 0, steps: [] },
          lang: 'en',
          ui: en,
        }),
      ),
    ).toBe('')
  })
})

describe('job progress', () => {
  it('is determinate only with a measured total and shows measured counts', async () => {
    const state = run([
      { type: 'run.started', kind: 'job', title: 'Sound effects for chapter 3' },
      { type: 'step.started', step: 's1', kind: 'job', name: 'render', label: 'Rendering effects' },
      {
        type: 'step.progress',
        step: 's1',
        done: 14,
        total: 24,
        failed: 1,
        current: 'Footsteps on wet stone',
      },
    ])
    const html = await render(RunProgress, { state, lang: 'en', now: 5000, ui: en })
    expect(html).toContain('aria-valuenow="58"')
    expect(html).not.toContain('indeterminate')
    expect(text(html)).toContain('14 / 24')
    expect(text(html)).toContain('Footsteps on wet stone')
    expect(text(html)).toContain('13 completed · 1 failed · 10 remaining')
  })

  it('is indeterminate without a measurement', async () => {
    const state = run([
      { type: 'run.started', kind: 'job' },
      { type: 'step.started', step: 's1', kind: 'job', name: 'render', label: 'Rendering effects' },
    ])
    const html = await render(RunProgress, { state, lang: 'en', now: 5000, ui: en })
    expect(html).toContain('indeterminate')
    expect(html).not.toContain('aria-valuenow')
    expect(text(html)).not.toContain('completed')
  })
})

describe('queued messages', () => {
  const items = [
    { id: 'q1', text: 'make it darker', status: 'queued' },
    { id: 'q2', text: 'and slower', status: 'sent', input: 'i1', run: 'r' },
    { id: 'q3', text: 'softer', status: 'returned' },
  ]
  it('offers Send now only while a turn can take it, and marks each state', async () => {
    const html = await render(QueuedMessages, { items, canSteer: true, idle: false, ui: en })
    const shown = text(html)
    expect(shown).toContain('Queued · sends when this turn finishes')
    expect(shown).toContain('Sent · waiting for the assistant to read it')
    expect(shown).toContain('Not read · back in the queue')
    expect(shown.match(/Send now/g)).toHaveLength(2)
    const idle = await render(QueuedMessages, { items, canSteer: false, idle: true, ui: zh })
    expect(text(idle)).not.toContain('立即发送')
    expect(idle).toContain('aria-label="发送排队的消息"')
  })
  it('says why a message waits: another target, an unconfirmed delivery, or an unverified result', async () => {
    const waiting = [
      {
        id: 'q1',
        text: 'trim it',
        status: 'queued',
        about: { identity: 'a', scope: { item: 'Line 4 · Mara' } },
      },
      { id: 'q2', text: 'louder', status: 'uncertain', run: 'r' },
      { id: 'q3', text: 'then export', status: 'queued', about: { identity: 'b' } },
    ]
    const html = await render(QueuedMessages, {
      items: waiting,
      canSteer: true,
      idle: false,
      retargeted: ['q1'],
      ui: en,
    })
    const shown = text(html)
    expect(shown).toContain('Written for Line 4 · Mara · the selection changed')
    expect(shown).toContain('Use current selection')
    expect(shown).toContain('Delivery not confirmed · it may have reached the assistant')
    // Neither the retargeted nor the uncertain message can join the running turn: only the third one.
    expect(shown.match(/Send now/g)).toHaveLength(1)
    const idle = await render(QueuedMessages, {
      items: waiting,
      canSteer: false,
      idle: true,
      retargeted: ['q1'],
      unverified: true,
      ui: en,
    })
    expect(text(idle)).toContain('Waiting · check the last action’s result first')
    expect(idle).toContain('aria-label="Send again as a new message"')
  })
})
