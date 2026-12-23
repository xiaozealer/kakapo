import { describe, expect, it } from 'vitest'
import { emptyState, type RunState } from './activity'
import {
  acknowledged,
  declined,
  enqueue,
  messageId,
  nextToSend,
  reconcile,
  remove,
  retargeted,
  settle,
  steering,
  uncertain,
  unsettled,
  type Queued,
} from './queue'

const about = (identity: string) => ({ identity })

function record(run: string, inputs: RunState['inputs'], status: RunState['status'] = 'running'): RunState {
  return { ...emptyState(run), status, inputs }
}

describe('queued messages', () => {
  it('queues trimmed text with its own id and what it was about, and skips empty text', () => {
    const list: Queued[] = []
    const entry = enqueue(list, '  darker  ', about('clip-a'))!
    enqueue(list, '   ')
    expect(list.map((e) => [e.text, e.status])).toEqual([['darker', 'queued']])
    expect(entry.id).toMatch(/^[A-Za-z0-9_-]{8,64}$/)
    expect(entry.about).toEqual({ identity: 'clip-a' })
    expect(messageId()).not.toBe(messageId())
  })

  it('steers: sending, sent, then received leaves the queue', () => {
    const list: Queued[] = []
    const entry = enqueue(list, 'make it rain')!
    steering(list, entry.id, 'run1')
    expect(entry.status).toBe('sending')
    expect(remove(list, entry.id)).toBeUndefined() // in flight: cannot be removed
    acknowledged(list, { id: entry.id, run: 'run1' }, entry.id, 'queued', true)
    expect(entry).toMatchObject({ status: 'sent', run: 'run1' })
    expect(
      reconcile(list, record('run1', { [entry.id]: { text: 'make it rain', status: 'received' } })),
    ).toEqual([entry])
    expect(list).toEqual([])
  })

  it('finds a message by its id, never by its words: the same words twice are two messages', () => {
    const list: Queued[] = []
    const one = enqueue(list, 'softer')!
    const two = enqueue(list, 'softer')!
    steering(list, one.id, 'run1')
    steering(list, two.id, 'run1')
    // The run's events can arrive before /steer answers: the id is already known.
    const read = reconcile(list, record('run1', { [two.id]: { text: 'softer', status: 'received' } }))
    expect(read).toEqual([two])
    expect(list).toEqual([one])
    expect(acknowledged(list, { id: two.id, run: 'run1' }, two.id, 'queued', true)).toBeUndefined() // the late answer changes nothing
    // Another run's record of the same id is not about this message.
    reconcile(list, record('run2', { [one.id]: { text: 'softer', status: 'received' } }))
    expect(list).toEqual([one])
  })

  it('follows the id a server answered with', () => {
    const list: Queued[] = []
    const entry = enqueue(list, 'brighter')!
    steering(list, entry.id, 'run1')
    acknowledged(list, { id: entry.id, run: 'run1' }, 'i7', 'queued', true)
    expect(entry).toMatchObject({ status: 'sent', input: 'i7' })
    expect(reconcile(list, record('run1', { i7: { text: 'brighter', status: 'received' } }))).toEqual([
      entry,
    ])
  })

  it('takes what an answer to a repeated send says became of the message', () => {
    const list: Queued[] = []
    const read = enqueue(list, 'a')!
    const back = enqueue(list, 'b')!
    steering(list, read.id, 'run1')
    steering(list, back.id, 'run1')
    uncertain(list, { id: read.id, run: 'run1' })
    expect(acknowledged(list, { id: read.id, run: 'run1' }, read.id, 'received', true)).toBe(read)
    acknowledged(list, { id: back.id, run: 'run1' }, back.id, 'returned', true)
    expect(list).toEqual([back])
    expect(back).toMatchObject({ status: 'returned' })
    expect(back.run).toBeUndefined()
  })

  it('returns an unread message to the queue; one from an earlier view of the run is kept once, by id', () => {
    const list: Queued[] = []
    const entry = enqueue(list, 'softer')!
    steering(list, entry.id, 'run1')
    acknowledged(list, { id: entry.id, run: 'run1' }, entry.id, 'queued', true)
    const ended = record(
      'run1',
      {
        [entry.id]: { text: 'softer', status: 'returned' },
        'earlier-01': { text: 'louder', status: 'returned' },
      },
      'completed',
    )
    reconcile(list, ended, about('clip-a'))
    reconcile(list, ended, about('clip-a'))
    expect(list.map((e) => [e.id, e.text, e.status])).toEqual([
      [entry.id, 'softer', 'returned'],
      ['earlier-01', 'louder', 'returned'],
    ])
    expect(list[1].about).toEqual({ identity: 'clip-a' })
    expect(entry.input).toBeUndefined()
  })

  it('a received or returned message never goes back to sent, whatever arrives later', () => {
    const list: Queued[] = []
    const entry = enqueue(list, 'x')!
    steering(list, entry.id, 'run1')
    acknowledged(list, { id: entry.id, run: 'run1' }, entry.id, 'returned', true)
    reconcile(list, record('run1', { [entry.id]: { text: 'x', status: 'queued' } }))
    expect(entry.status).toBe('returned')
  })

  it('declines back to queued only when the run said no', () => {
    const list: Queued[] = []
    const entry = enqueue(list, 'again')!
    steering(list, entry.id, 'run1')
    declined(list, { id: entry.id, run: 'run1' })
    expect(entry).toMatchObject({ status: 'queued' })
    expect(entry.run).toBeUndefined()
  })

  it('a failed request leaves the message uncertain: never sent again by itself', () => {
    const list: Queued[] = []
    const entry = enqueue(list, 'trim it')!
    enqueue(list, 'then louder')
    steering(list, entry.id, 'run1')
    uncertain(list, { id: entry.id, run: 'run1' })
    expect(entry.status).toBe('uncertain')
    expect(nextToSend(list, 'completed')).toBeUndefined() // nor does anything behind it overtake it
    expect(remove(list, entry.id)).toBe(entry) // the user may give it up
  })

  it('settles messages in flight when their run ends, from the run’s whole record only', () => {
    const list: Queued[] = []
    const lost = enqueue(list, 'a')!
    const read = enqueue(list, 'b')!
    const never = enqueue(list, 'c')!
    const idle = enqueue(list, 'd')!
    for (const entry of [lost, read, never]) steering(list, entry.id, 'run1')
    uncertain(list, { id: lost.id, run: 'run1' })
    acknowledged(list, { id: read.id, run: 'run1' }, read.id, 'queued', true)
    // The run's whole record: it read b, and a and c never reached it (it accepts nothing once it ended).
    const taken = settle(
      list,
      'run1',
      record('run1', { [read.id]: { text: 'b', status: 'received' } }, 'completed'),
    )
    expect(taken).toEqual([read])
    expect(list.map((e) => [e.text, e.status])).toEqual([
      ['a', 'queued'],
      ['c', 'queued'],
      ['d', 'queued'],
    ])
    expect(idle.status).toBe('queued')
  })

  it('without the run’s record (the stream gave up), a message that may have arrived stays uncertain', () => {
    const list: Queued[] = []
    const sent = enqueue(list, 'a')!
    const sending = enqueue(list, 'b')!
    steering(list, sent.id, 'run1')
    acknowledged(list, { id: sent.id, run: 'run1' }, sent.id, 'queued', true)
    steering(list, sending.id, 'run1')
    settle(list, 'run1')
    expect([sent.status, sending.status]).toEqual(['uncertain', 'uncertain'])
    expect(nextToSend(list, 'completed')).toBeUndefined()
  })

  it('sends the next message only after a turn that completed, keeping the order', () => {
    const list: Queued[] = []
    const first = enqueue(list, 'one')!
    enqueue(list, 'two')
    expect(nextToSend(list, 'completed')).toBe(first)
    expect(nextToSend(list, 'failed')).toBeUndefined()
    expect(nextToSend(list, 'cancelled')).toBeUndefined()
    expect(nextToSend(list, 'waiting')).toBeUndefined()
    expect(nextToSend(list, 'uncertain')).toBeUndefined()
    // While the first is still on its way to a run, the second does not overtake it.
    steering(list, first.id, 'r')
    expect(nextToSend(list, 'completed')).toBeUndefined()
  })

  it('sent is only reachable while the run is followed: a late acceptance stays uncertain', () => {
    const list: Queued[] = []
    const entry = enqueue(list, 'softer')!
    steering(list, entry.id, 'run1')
    acknowledged(list, { id: entry.id, run: 'run1' }, entry.id, 'queued', false)
    expect(entry.status).toBe('uncertain')
    expect(remove(list, entry.id)).toBe(entry) // still the user's to resolve
  })

  it('an answer belongs to its attempt: a late one from an earlier run never touches the message on a newer run', () => {
    const list: Queued[] = []
    const entry = enqueue(list, 'softer')!
    steering(list, entry.id, 'run1')
    settle(
      list,
      'run1',
      record('run1', { [entry.id]: { text: 'softer', status: 'returned' } }, 'completed'),
    )
    expect(entry.status).toBe('returned')
    steering(list, entry.id, 'run2')
    const earlier = { id: entry.id, run: 'run1' }
    for (const status of ['queued', 'received', 'returned'] as const)
      expect(acknowledged(list, earlier, entry.id, status, true)).toBeUndefined()
    expect(declined(list, earlier)).toBeUndefined()
    expect(uncertain(list, earlier)).toBeUndefined()
    expect(unsettled(list, earlier)).toBe(false)
    expect(entry).toMatchObject({ status: 'sending', run: 'run2' })
    acknowledged(list, { id: entry.id, run: 'run2' }, entry.id, 'queued', true)
    expect(entry).toMatchObject({ status: 'sent', run: 'run2' })
  })

  it('an answer for a message no longer in the queue (removed, or another conversation’s) changes nothing', () => {
    const list: Queued[] = []
    const entry = enqueue(list, 'softer')!
    steering(list, entry.id, 'run1')
    settle(list, 'run1')
    remove(list, entry.id)
    const other = enqueue(list, 'louder')!
    for (const status of ['queued', 'received', 'returned'] as const)
      expect(acknowledged(list, { id: entry.id, run: 'run1' }, entry.id, status, true)).toBeUndefined()
    expect(list).toEqual([other])
    expect(other.status).toBe('queued')
  })

  // The answer to /steer and the end of the run's stream can arrive in either order: the outcome is the same.
  describe('the same outcome whatever the order of the answer and the stream’s end', () => {
    type Step = 'answer' | 'end'
    type Word = 'queued' | 'received' | 'returned'
    const orders: Step[][] = [
      ['answer', 'end'],
      ['end', 'answer'],
    ]
    // `ended` is the run's whole record when its end arrived, or nothing when the stream ended without it.
    function play(order: Step[], answer: Word, ended?: Word) {
      const list: Queued[] = []
      const entry = enqueue(list, 'softer')!
      enqueue(list, 'louder')
      steering(list, entry.id, 'run1')
      const state = ended && record('run1', { [entry.id]: { text: 'softer', status: ended } }, 'completed')
      let followed = true
      const read: string[] = []
      for (const step of order) {
        const taken =
          step === 'answer'
            ? [acknowledged(list, { id: entry.id, run: 'run1' }, entry.id, answer, followed)]
            : settle(list, 'run1', state)
        if (step === 'end') followed = false
        for (const item of taken) if (item) read.push(item.text)
      }
      return {
        queue: list.map((item) => [item.text, item.status]),
        read,
        next: nextToSend(list, 'completed')?.text,
      }
    }
    const outcomes = {
      uncertain: {
        queue: [
          ['softer', 'uncertain'],
          ['louder', 'queued'],
        ],
        read: [],
        next: undefined,
      },
      read: { queue: [['louder', 'queued']], read: ['softer'], next: 'louder' },
      returned: {
        queue: [
          ['softer', 'returned'],
          ['louder', 'queued'],
        ],
        read: [],
        next: 'softer',
      },
    }
    const cases: [Word, Word | undefined, keyof typeof outcomes][] = [
      // The stream ended without the run's record: only a final answer settles the message.
      ['queued', undefined, 'uncertain'],
      ['received', undefined, 'read'],
      ['returned', undefined, 'returned'],
      // The run's whole record arrived: it decides, and an answer on either side of it never contradicts it.
      ['queued', 'received', 'read'],
      ['queued', 'returned', 'returned'],
      ['received', 'received', 'read'],
      ['returned', 'returned', 'returned'],
    ]
    for (const [answer, ended, outcome] of cases)
      it(`answer ${answer}, stream ended ${ended ? `with the record saying ${ended}` : 'without the record'}`, () => {
        for (const order of orders) expect(play(order, answer, ended)).toEqual(outcomes[outcome])
      })
  })

  it('knows when a message was written about something other than what the panel shows', () => {
    const list: Queued[] = []
    const entry = enqueue(list, 'trim it', about('clip-a'))!
    expect(retargeted(entry, 'clip-a')).toBe(false)
    expect(retargeted(entry, 'clip-b')).toBe(true)
    // A message whose target is not known (returned from an earlier view) is never assumed to be about this one.
    expect(retargeted(enqueue(list, 'louder')!, 'clip-a')).toBe(true)
  })

  it('removes a waiting message', () => {
    const list: Queued[] = []
    const entry = enqueue(list, 'x')!
    expect(remove(list, entry.id)).toBe(entry)
    expect(list).toEqual([])
  })
})
