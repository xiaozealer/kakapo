import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ActivityEvent } from './activity'
import { followRun, runEventsUrl, type SourceLike } from './useRunStream'

class FakeSource implements SourceLike {
  static all: FakeSource[] = []
  onmessage: ((event: { data: string }) => void) | null = null
  onerror: ((event: unknown) => void) | null = null
  readyState = 0
  closed = false
  constructor(readonly url: string) {
    FakeSource.all.push(this)
  }
  close() {
    this.closed = true
    this.readyState = 2
  }
  send(event: Record<string, unknown>) {
    this.readyState = 1
    this.onmessage?.({ data: JSON.stringify({ run: 'r1', at: Date.now(), ...event }) })
  }
  fail(closed: boolean) {
    this.readyState = closed ? 2 : 0
    this.onerror?.({})
  }
}
const source = (url: string) => new FakeSource(url)
const last = () => FakeSource.all.at(-1)!

beforeEach(() => {
  FakeSource.all = []
  vi.useFakeTimers()
})
afterEach(() => vi.useRealTimers())

describe('followRun', () => {
  it('folds events, ignores resent ones and closes on run.ended', () => {
    const seen: string[] = []
    const end = vi.fn()
    const stream = followRun('r1', { source, update: (_, e) => void seen.push(e.type), end })
    expect(last().url).toBe('/api/assistant/runs/r1/events')
    last().send({ seq: 1, type: 'run.started', kind: 'turn' })
    last().send({ seq: 2, type: 'text.delta', message: 'm1', text: 'Hel' })
    last().send({ seq: 2, type: 'text.delta', message: 'm1', text: 'Hel' })
    last().send({ seq: 3, type: 'text.delta', message: 'm1', text: 'lo' })
    expect(stream.state.messages.m1.text).toBe('Hello')
    expect(seen).toEqual(['run.started', 'text.delta', 'text.delta'])
    last().send({
      seq: 4,
      type: 'run.ended',
      status: 'completed',
      elapsed: 1,
      summary: { elapsed: 1, actions: 0, steps: [] },
    })
    expect(end).toHaveBeenCalledOnce()
    expect(stream.closed).toBe(true)
    expect(last().closed).toBe(true)
  })

  it('resumes after the last sequence when a broken stream closes, without folding twice', () => {
    const stream = followRun('r1', { source, delay: () => 10 })
    last().send({ seq: 1, type: 'run.started' })
    last().send({ seq: 2, type: 'step.started', step: 's1', kind: 'tool', name: 'excerpt' })
    last().fail(true)
    vi.advanceTimersByTime(10)
    expect(FakeSource.all).toHaveLength(2)
    expect(last().url).toBe(runEventsUrl('r1', 2))
    last().send({ seq: 2, type: 'step.started', step: 's1', kind: 'tool', name: 'excerpt' })
    last().send({ seq: 3, type: 'step.ended', step: 's1', status: 'ok', elapsed: 0.2 })
    expect(stream.state.order).toEqual(['s1'])
    expect(stream.state.steps.s1.status).toBe('ok')
  })

  it('takes a snapshot when the log moved on', () => {
    const stream = followRun('r1', { source })
    last().send({ seq: 1, type: 'run.started' })
    const state = { ...stream.state, seq: 50, order: ['s9'], steps: {} }
    last().send({ seq: 50, type: 'snapshot', state })
    expect(stream.state.seq).toBe(50)
    expect(stream.state.order).toEqual(['s9'])
    last().send({
      seq: 51,
      type: 'run.ended',
      status: 'cancelled',
      elapsed: 2,
      summary: { elapsed: 2, actions: 0, steps: [] },
    })
    expect(stream.closed).toBe(true)
  })

  it('ends when a snapshot shows the run already ended', () => {
    const end = vi.fn()
    const stream = followRun('r1', { source, end })
    const state = { ...stream.state, seq: 9, status: 'completed' as const }
    last().send({ seq: 9, type: 'snapshot', state })
    expect(end).toHaveBeenCalledOnce()
  })

  it('stops quietly when the run or route is unknown, after a bounded probe', () => {
    const stop = vi.fn()
    followRun('r1', { source, stop, probes: 1, delay: () => 5 })
    last().fail(true) // 204 or 404: the browser does not retry
    vi.advanceTimersByTime(5)
    expect(FakeSource.all).toHaveLength(2)
    last().fail(true)
    vi.advanceTimersByTime(1000)
    expect(FakeSource.all).toHaveLength(2)
    expect(stop).toHaveBeenCalledWith('unavailable', expect.anything())
  })

  it('gives up after bounded browser retries and resets the count on progress', () => {
    const stop = vi.fn()
    followRun('r1', { source, stop, retries: 2 })
    last().send({ seq: 1, type: 'run.started' })
    last().fail(false)
    last().fail(false)
    last().send({ seq: 2, type: 'text.delta', message: 'm', text: 'x' })
    last().fail(false)
    last().fail(false)
    expect(stop).not.toHaveBeenCalled()
    last().fail(false)
    expect(stop).toHaveBeenCalledWith('lost', expect.anything())
    expect(last().closed).toBe(true)
  })

  it('ignores malformed data and other runs, and closes on request', () => {
    const stream = followRun('r1', { source })
    last().onmessage?.({ data: 'not json' })
    last().onmessage?.({ data: JSON.stringify({ type: 'run.started' }) })
    last().send({ seq: 1, type: 'run.started', run: 'other' } as Partial<ActivityEvent>)
    expect(stream.state.seq).toBe(0)
    stream.close()
    expect(last().closed).toBe(true)
    last().send({ seq: 1, type: 'run.started' })
    expect(stream.state.seq).toBe(0)
  })
})
