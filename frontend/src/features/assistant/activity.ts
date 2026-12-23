import type { Work } from '../../progress'
// Live activity of a run (one assistant turn or one approved job), mirrored from src/kakapo/activity.py.
// The server owns the log; this file folds its events into state. Keep `apply` identical to the Python reducer.
// Protocol: docs/design/LIVE_ACTIVITY.md.

export type StepKind = 'model' | 'load' | 'tool' | 'job' | 'wait' | 'subagent' | 'code'
// unknown: the work ran but its result could not be verified (check the saved state before relying on it)
export type StepStatus = 'running' | 'ok' | 'failed' | 'refused' | 'interrupted' | 'unknown'
export type RunStatus = 'running' | 'completed' | 'cancelled' | 'failed'

interface Base {
  seq: number
  run: string
  at: number // ms since the epoch, server clock
}

export interface Progress {
  work?: Work
  done?: number
  total?: number
  failed?: number
  frac?: number // a worker's measured fraction, 0..1
  current?: string
  stage?: string
}

export type ActivityEvent = Base &
  (
    | { type: 'run.started'; kind?: 'turn' | 'job'; session?: string; title?: string }
    | {
        type: 'step.started'
        step: string
        kind: StepKind
        name: string
        label?: string
        label_zh?: string
        parent?: string
        cancelable?: boolean
        attempt?: number
      }
    | ({ type: 'step.progress'; step: string } & Progress)
    | ({
        type: 'step.ended'
        step: string
        status: Exclude<StepStatus, 'running'>
        elapsed: number
        detail?: string
        code?: string
      } & Progress)
    | { type: 'text.delta'; message: string; text: string; after?: string }
    | { type: 'text.ended'; message: string; discarded?: boolean }
    | { type: 'input.queued'; input: string; text: string }
    | { type: 'input.received'; input: string }
    | { type: 'input.returned'; input: string; text: string }
    | {
        type: 'run.ended'
        status: Exclude<RunStatus, 'running'>
        elapsed: number
        reply?: unknown
        error?: string
        summary: Summary
      }
    | { type: 'snapshot'; state: RunState }
  )

export interface StepState extends Progress {
  step: string
  kind: StepKind
  name: string
  label?: string
  label_zh?: string
  parent?: string
  cancelable?: boolean
  attempt?: number
  status: StepStatus
  started: number
  elapsed?: number
  detail?: string
  code?: string
}

export interface MessageState {
  text: string
  status: 'streaming' | 'done' | 'discarded'
  after?: string | null // the step this text follows, for interleaving
}

export interface InputState {
  text: string
  status: 'queued' | 'received' | 'returned'
}

export interface RunState {
  seq: number
  run: string
  kind: 'turn' | 'job'
  session?: string | null
  title?: string | null
  status: RunStatus
  started: number
  ended: number | null
  steps: Record<string, StepState>
  order: string[]
  messages: Record<string, MessageState>
  inputs: Record<string, InputState>
  reply: unknown
  error: string | null
}

// The compact record kept with a finished turn in the conversation's history.
export interface SummaryStep extends Progress {
  id: string
  kind: StepKind
  name: string
  label?: string
  label_zh?: string
  status: Exclude<StepStatus, 'running'>
  elapsed?: number
  detail?: string
  code?: string
  parent?: string
  attempt?: number
}

export interface Summary {
  elapsed: number
  actions: number
  steps: SummaryStep[]
  truncated?: boolean
}

const PROGRESS = ['done', 'total', 'failed', 'frac', 'current', 'stage', 'work'] as const
const MAX_TEXT = 64_000

export function emptyState(run: string): RunState {
  return {
    seq: 0, run, kind: 'turn', session: null, title: null, status: 'running', started: Date.now(), ended: null,
    steps: {}, order: [], messages: {}, inputs: {}, reply: null, error: null,
  }
}

// Fold one event into state. Events at or below the state's sequence are duplicates from a reconnect.
export function apply(state: RunState, event: ActivityEvent): RunState {
  if (event.type === 'snapshot') return structuredClone(event.state)
  if (event.seq <= state.seq) return state
  state.seq = event.seq
  switch (event.type) {
    case 'run.started':
      Object.assign(state, {
        run: event.run, kind: event.kind ?? 'turn', session: event.session ?? null, title: event.title ?? null,
        status: 'running', started: event.at, ended: null, steps: {}, order: [], messages: {}, inputs: {},
        reply: null, error: null,
      })
      break
    case 'step.started': {
      const { seq: _s, run: _r, type: _t, at, ...step } = event
      state.steps[event.step] = { ...step, status: 'running', started: at }
      state.order.push(event.step)
      break
    }
    case 'step.progress':
    case 'step.ended': {
      const step = state.steps[event.step]
      if (!step) break
      const source = event as unknown as Record<string, unknown>
      const target = step as unknown as Record<string, unknown>
      for (const key of [...PROGRESS, 'status', 'elapsed', 'detail', 'code']) if (key in source) target[key] = source[key]
      break
    }
    case 'text.delta': {
      const message = (state.messages[event.message] ??= { text: '', status: 'streaming', after: event.after ?? null })
      message.text = (message.text + event.text).slice(0, MAX_TEXT)
      break
    }
    case 'text.ended': {
      const message = state.messages[event.message]
      if (message) message.status = event.discarded ? 'discarded' : 'done'
      break
    }
    case 'input.queued':
    case 'input.received':
    case 'input.returned': {
      const entry = (state.inputs[event.input] ??= { text: 'text' in event ? event.text : '', status: 'queued' })
      // received and returned are final: a late or repeated event never undoes them
      if (entry.status === 'queued') entry.status = event.type.split('.')[1] as InputState['status']
      break
    }
    case 'run.ended':
      Object.assign(state, { status: event.status, ended: event.at, reply: event.reply ?? null, error: event.error ?? null })
      break
  }
  return state
}
