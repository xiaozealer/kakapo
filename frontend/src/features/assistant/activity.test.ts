import { expect, it } from 'vitest'
import { apply, emptyState, type ActivityEvent } from './activity'

const run = 'r1'
let seq = 0
const at = 1000
const ev = (e: Record<string, unknown>) => ({ seq: ++seq, run, at, ...e }) as ActivityEvent

it('folds steps, progress, text, steering and the end like the server', () => {
  seq = 0
  const events = [
    ev({ type: 'run.started', kind: 'turn', session: 'c1' }),
    ev({ type: 'step.started', step: 's1', kind: 'tool', name: 'excerpt', label: 'Read chapter', cancelable: true }),
    ev({ type: 'step.progress', step: 's1', done: 1, total: 2 }),
    ev({ type: 'step.ended', step: 's1', status: 'ok', elapsed: 1.2, detail: '43 lines', done: 2, total: 2 }),
    ev({ type: 'text.delta', message: 'm2', text: 'Hel', after: 's1' }),
    ev({ type: 'text.delta', message: 'm2', text: 'lo' }),
    ev({ type: 'text.ended', message: 'm2' }),
    ev({ type: 'input.queued', input: 'i3', text: 'darker' }),
    ev({ type: 'input.received', input: 'i3' }),
    ev({ type: 'run.ended', status: 'completed', elapsed: 2, reply: { reply: 'Hello' }, summary: { elapsed: 2, actions: 1, steps: [] } }),
  ]
  let state = emptyState(run)
  for (const e of events) state = apply(state, e)
  expect(state.steps.s1).toMatchObject({ status: 'ok', detail: '43 lines', done: 2, total: 2, label: 'Read chapter' })
  expect(state.messages.m2).toEqual({ text: 'Hello', status: 'done', after: 's1' })
  expect(state.inputs.i3).toEqual({ text: 'darker', status: 'received' })
  expect(state.status).toBe('completed')
  expect(state.reply).toEqual({ reply: 'Hello' })
  // A reconnect may resend events already folded: they change nothing.
  const again = apply(state, { ...events[5] } as ActivityEvent)
  expect(again.messages.m2.text).toBe('Hello')
})

it('replaces state with a snapshot', () => {
  const snap = { ...emptyState(run), seq: 40, order: ['s9'] }
  const state = apply(emptyState(run), { seq: 40, run, at, type: 'snapshot', state: snap })
  expect(state.order).toEqual(['s9'])
  expect(state).not.toBe(snap)
})

it('keeps a received or returned steering message final, whatever order its events arrive in', () => {
  seq = 0
  let state = emptyState(run)
  for (const e of [
    ev({ type: 'run.started', kind: 'turn' }),
    ev({ type: 'input.received', input: 'msg-0001' }),
    ev({ type: 'input.queued', input: 'msg-0001', text: 'softer' }),
    ev({ type: 'input.returned', input: 'msg-0001', text: 'softer' }),
    ev({ type: 'input.queued', input: 'msg-0002', text: 'softer' }),
    ev({ type: 'input.returned', input: 'msg-0002', text: 'softer' }),
    ev({ type: 'input.queued', input: 'msg-0002', text: 'softer' }),
  ])
    state = apply(state, e)
  expect(state.inputs['msg-0001'].status).toBe('received')
  expect(state.inputs['msg-0002']).toEqual({ text: 'softer', status: 'returned' })
})
