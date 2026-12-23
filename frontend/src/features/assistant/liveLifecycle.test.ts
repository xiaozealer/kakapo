// The assistant's turn lifecycle through the real useAssistant, queue, session and stream logic, with a fake
// selection, provider transport and event source: queued messages keep their target, steering is delivered once by
// id, a completed card is adopted exactly once from either path, and unverified outcomes hold what builds on them.
// No app, browser, server or model. The first five checks come from an independent review (they are kept as they
// were written); the rest are adjacent cases of the same invariants.
import { it, expect, vi, afterEach } from 'vitest'
import { effectScope, nextTick } from 'vue'
import { useAssistant } from './useAssistant'
import { assistant, AssistantError } from './protocol'
import { emptyState } from './activity'
const data = vi.hoisted(() => ({ clip: 'a' }))
vi.mock('../../actions/registry', () => ({ registry: {} }))
vi.mock('../../actions/host', () => ({ hostCommands: () => new Map() }))
vi.mock('../../actions/playback', () => ({ playbackCommand: () => null }))
vi.mock('../../stores/studio', () => ({ useStudio: () => ({ lang: 'en', chapter: { rows: [] } }) }))
vi.mock('../../api/shared', () => ({ serverText: (s: string) => s }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (s: string) => s }) }))
vi.mock('../models/preferences', () => ({
  defaultMode: () => 'ask',
  useHistoryLimit: () => ({ value: 8 }),
}))
vi.mock('./scope', async () => {
  const { ref } = await import('vue')
  return {
    readScope: () => ({
      context: { workspace: 'timeline', project: 'p', clip: data.clip, lang: 'en' },
      identity: data.clip,
      stamp: data.clip,
    }),
    page: ref(0),
    reviewClip: ref(null),
    bookChoice: () => false,
    dirty: () => false,
    saveDraft: async () => {},
  }
})
vi.mock('./attachments', () => ({
  useAttachments: () => ({ snapshot: () => undefined, matches: () => true }),
}))
vi.mock('./waveRange', async () => ({ waveRange: (await import('vue')).ref(null) }))
let dispose: () => void
afterEach(() => {
  dispose?.()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})
async function start() {
  data.clip = 'a'
  const noop = () => {}
  vi.stubGlobal(
    'window',
    Object.assign({ addEventListener: noop, removeEventListener: noop }, { setTimeout, setInterval }),
  )
  vi.stubGlobal('document', {
    body: { classList: { contains: () => false } },
    querySelector: () => null,
    addEventListener: noop,
  })
  vi.stubGlobal(
    'MutationObserver',
    class {
      observe() {}
      disconnect() {}
    },
  )
  let source: any
  vi.stubGlobal(
    'EventSource',
    class {
      constructor() {
        source = this
      }
      close() {}
    },
  )
  vi.spyOn(console, 'warn').mockImplementation(noop)
  const scope = effectScope()
  dispose = () => scope.stop()
  const ui = scope.run(() => useAssistant())!
  const answer = { turn: 't1', title: 'Done', detail: 'done', used: 'model', session: 'a'.repeat(32) }
  let resolve: any, reject: any
  const first = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  const ask = vi
    .spyOn(assistant, 'ask')
    .mockImplementationOnce(() => first as any)
    .mockResolvedValue(answer as any)
  vi.spyOn(assistant, 'steer').mockResolvedValue({ input: 'i1' })
  const send = ui.send('read this clip')
  await vi.waitFor(() => expect(ask).toHaveBeenCalledTimes(1))
  const run = ui.active.value!.run!
  const emit = (event: any) => source.onmessage({ data: JSON.stringify({ at: Date.now(), run, ...event }) })
  emit({ type: 'run.started', seq: 1, kind: 'turn' })
  const finish = async () => {
    resolve(answer)
    await send
    await nextTick()
    await new Promise((res) => setTimeout(res, 20))
  }
  return { ui, ask, emit, run, finish, answer, resolve, reject, send }
}
it('a queued instruction cannot silently move from clip A to clip B', async () => {
  const { ui, ask, finish, emit } = await start()
  ui.enqueue('trim it')
  data.clip = 'b'
  ui.sync()
  await nextTick()
  emit({ type: 'run.ended', status: 'completed', seq: 2 })
  await finish()
  expect(ask.mock.calls.map(([q]) => q.context.clip)).not.toContain('b')
})
it('a received steering message in a reconnect snapshot is not sent twice', async () => {
  const { ui, ask, finish, run, emit } = await start()
  ui.enqueue('trim it')
  await ui.steerNow(ui.queue.value[0].id)
  expect(ui.queue.value[0].status).toBe('sent')
  emit({
    type: 'snapshot',
    seq: 5000,
    state: { ...emptyState(run), seq: 5000, inputs: { i1: { text: 'trim it', status: 'received' } } },
  })
  emit({ type: 'run.ended', seq: 5001, status: 'completed' })
  await finish()
  expect(ask.mock.calls.map(([q]) => q.message)).toEqual(['read this clip'])
})
it('a valid completed SSE card survives failure of the POST transport', async () => {
  const { ui, send, emit, reject, answer } = await start()
  emit({ type: 'run.ended', seq: 2, status: 'completed', reply: answer })
  reject(new TypeError('network error'))
  await send
  expect(ui.active.value?.reply?.turn).toBe('t1')
})
it('a queued follow-up waits when the prior action outcome is unknown', async () => {
  const { ui, ask, finish, answer, emit } = await start()
  Object.assign(answer, { token: 'approve', confirm: 'Apply' })
  ui.enqueue('continue')
  emit({ type: 'run.ended', seq: 2, status: 'completed', reply: answer })
  await finish()
  expect(ask).toHaveBeenCalledTimes(1)
  const action = vi.spyOn(assistant, 'act').mockResolvedValue({
    turn: 't2',
    title: 'Unverified',
    outcome: 'unknown',
    warning: 'Check saved state',
  } as any)
  await ui.act('confirm')
  await nextTick()
  await new Promise((res) => setTimeout(res, 20))
  expect(action).toHaveBeenCalledTimes(1)
  expect(ask.mock.calls.map(([q]) => q.message)).toEqual(['read this clip'])
})
it('a control case auto-sends a queued message when scope and outcome are safe', async () => {
  const { ui, ask, finish, answer, emit } = await start()
  ui.enqueue('continue')
  emit({ type: 'run.ended', seq: 2, status: 'completed', reply: answer })
  await finish()
  expect(ask.mock.calls.map(([q]) => q.message)).toEqual(['read this clip', 'continue'])
})

it('the user can send a held message to the current selection, explicitly', async () => {
  const { ui, ask, finish, emit } = await start()
  ui.enqueue('trim it')
  data.clip = 'b'
  ui.sync()
  emit({ type: 'run.ended', status: 'completed', seq: 2 })
  await finish()
  expect(ui.retargeted.value).toEqual([ui.queue.value[0].id])
  ui.retargetQueued(ui.queue.value[0].id)
  await vi.waitFor(() => expect(ask).toHaveBeenCalledTimes(2))
  expect(ask.mock.calls[1][0]).toMatchObject({ message: 'trim it', context: { clip: 'b' } })
})
it('a held message is sent for its own target once the panel shows it again', async () => {
  const { ui, ask, finish, emit } = await start()
  ui.enqueue('trim it')
  data.clip = 'b'
  ui.sync()
  emit({ type: 'run.ended', status: 'completed', seq: 2 })
  await finish()
  expect(ask).toHaveBeenCalledTimes(1)
  data.clip = 'a'
  ui.sync()
  expect(ui.retargeted.value).toEqual([])
  ui.sendQueued(ui.queue.value[0].id)
  await vi.waitFor(() => expect(ask).toHaveBeenCalledTimes(2))
  expect(ask.mock.calls[1][0]).toMatchObject({ message: 'trim it', context: { clip: 'a' } })
})
it('steering goes with the message’s own id, and a lost answer is asked again with the same id', async () => {
  const { ui, emit, finish } = await start()
  ui.enqueue('softer')
  const id = ui.queue.value[0].id
  const steer = vi
    .spyOn(assistant, 'steer')
    .mockRejectedValueOnce(new TypeError('network error'))
    .mockResolvedValueOnce({ input: id, status: 'received' })
  await ui.steerNow(id)
  expect(steer.mock.calls.map((call) => call[2])).toEqual([id, id])
  expect(ui.queue.value).toEqual([])
  expect(ui.active.value!.steered).toEqual(['softer'])
  // The run's own event about the same message later changes nothing: it is shown once.
  emit({ type: 'input.queued', seq: 2, input: id, text: 'softer' })
  emit({ type: 'input.received', seq: 3, input: id })
  expect(ui.active.value!.steered).toEqual(['softer'])
  emit({ type: 'run.ended', seq: 4, status: 'completed' })
  await finish()
})
it('a message whose delivery stays unknown is never sent again by itself while the run’s record is missing', async () => {
  const { ui, ask, finish, emit } = await start()
  ui.enqueue('softer')
  const id = ui.queue.value[0].id
  vi.spyOn(assistant, 'steer').mockRejectedValue(new TypeError('network error'))
  await ui.steerNow(id)
  expect(ui.queue.value[0].status).toBe('uncertain')
  // The turn's card arrives, but the run's end (its record of messages) does not.
  await finish()
  expect(ask).toHaveBeenCalledTimes(1)
  expect(ui.queue.value[0].status).toBe('uncertain')
  // Its end says the message never reached it (a run accepts nothing after it ends): now it is safe to send.
  emit({ type: 'run.ended', seq: 2, status: 'completed' })
  await vi.waitFor(() => expect(ask).toHaveBeenCalledTimes(2))
  expect(ask.mock.calls[1][0].message).toBe('softer')
})
it('a run that said no keeps the message for the next turn', async () => {
  const { ui, ask, finish, emit } = await start()
  ui.enqueue('softer')
  vi.spyOn(assistant, 'steer').mockRejectedValue(new AssistantError(409, 'This request is not running.'))
  await ui.steerNow(ui.queue.value[0].id)
  expect(ui.queue.value[0].status).toBe('queued')
  emit({ type: 'run.ended', seq: 2, status: 'completed' })
  await finish()
  await vi.waitFor(() => expect(ask).toHaveBeenCalledTimes(2))
  expect(ask.mock.calls[1][0].message).toBe('softer')
})
it('the same words queued twice are two messages: the one the agent read leaves, the other is sent', async () => {
  const { ui, ask, finish, emit, run } = await start()
  ui.enqueue('softer')
  ui.enqueue('softer')
  const [first] = ui.queue.value
  vi.spyOn(assistant, 'steer').mockImplementation(async (_run, _text, id) => ({
    input: id!,
    status: 'queued',
  }))
  await ui.steerNow(first.id)
  emit({
    type: 'snapshot',
    seq: 9,
    state: { ...emptyState(run), seq: 9, inputs: { [first.id]: { text: 'softer', status: 'received' } } },
  })
  expect(ui.queue.value.map((item) => item.status)).toEqual(['queued'])
  emit({ type: 'run.ended', seq: 10, status: 'completed' })
  await finish()
  await vi.waitFor(() => expect(ask).toHaveBeenCalledTimes(2))
  expect(ask.mock.calls.map(([q]) => q.message)).toEqual(['read this clip', 'softer'])
})
it('the card is adopted once when the answer arrives first and the run’s end follows', async () => {
  const { ui, finish, emit, answer } = await start()
  await finish()
  expect(ui.active.value!.reply).toEqual(answer)
  emit({ type: 'run.ended', seq: 2, status: 'completed', reply: { ...answer, title: 'Other' } })
  expect(ui.active.value!.reply!.title).toBe('Done')
})
it('a lost answer is adopted from the run’s end when that comes later, without asking again', async () => {
  const { ui, ask, send, emit, reject, answer } = await start()
  reject(new TypeError('network error'))
  await nextTick()
  expect(ui.active.value!.failed).toBeUndefined()
  emit({ type: 'run.ended', seq: 2, status: 'completed', reply: answer })
  await send
  expect(ui.active.value!.reply!.turn).toBe('t1')
  expect(ask).toHaveBeenCalledTimes(1)
})
it('an answer from the server itself is not second-guessed by the run’s end', async () => {
  const { ui, send, emit, reject, answer } = await start()
  emit({ type: 'run.ended', seq: 2, status: 'completed', reply: answer })
  reject(new AssistantError(500, 'The assistant stopped.'))
  await send
  expect(ui.active.value!.reply).toBeUndefined()
  expect(ui.active.value!.failed).toBe('The assistant stopped.')
})
it('a lost answer for a run that failed is reported as failed', async () => {
  const { ui, send, emit, reject } = await start()
  emit({ type: 'run.ended', seq: 2, status: 'failed', error: 'stopped' })
  reject(new TypeError('network error'))
  await send
  expect(ui.active.value!.reply).toBeUndefined()
  expect(ui.active.value!.failed).toBeTruthy()
})
const goal = { objective: 'Finish the chapter', status: 'active', rounds: 1, continue: true }
it('a goal does not continue by itself on an outcome nobody could verify', async () => {
  const { ask, finish, answer } = await start()
  Object.assign(answer, { mode: 'autonomous', goal, outcome: 'unknown' })
  await finish()
  expect(ask.mock.calls.map(([q]) => q.message)).toEqual(['read this clip'])
})
it('a goal continues by itself after a round whose outcome is known, until a round completes it', async () => {
  const { ui, ask, finish, answer } = await start()
  Object.assign(answer, { mode: 'autonomous', goal })
  // The round the panel starts by itself is answered with the goal done: exactly one continuation.
  ask.mockResolvedValue({ ...answer, goal: { ...goal, rounds: 2, status: 'done', continue: false } } as any)
  await finish()
  await vi.waitFor(() => expect(ui.active.value?.reply?.goal?.status).toBe('done'))
  await vi.waitFor(() => expect(ui.busy.value).toBe(false))
  expect(ask.mock.calls.map(([q]) => q.message)).toEqual(['read this clip', 'Continue toward the goal.'])
})
it('tearing the panel down cancels a goal round it had scheduled', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  try {
    const { ui, ask, resolve, send, answer } = await start()
    Object.assign(answer, { mode: 'autonomous', goal })
    resolve(answer)
    await send
    expect(ui.active.value!.reply!.goal!.continue).toBe(true) // its next round is scheduled
    dispose()
    await vi.runAllTimersAsync()
    expect(ask).toHaveBeenCalledTimes(1)
  } finally {
    vi.useRealTimers()
  }
})
it('a message the run accepted is settled when its stream is closed without the run’s end', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  try {
    const { ui, ask, resolve, send, answer } = await start()
    ui.enqueue('softer')
    ui.enqueue('then louder')
    const [first, second] = ui.queue.value
    vi.spyOn(assistant, 'steer').mockResolvedValue({ input: first.id, status: 'queued' })
    await ui.steerNow(first.id)
    expect(first.status).toBe('sent')
    resolve(answer)
    await send
    // The card is authoritative; the run's end never arrives and its stream is closed after a while.
    await vi.advanceTimersByTimeAsync(5000)
    expect(ui.active.value!.live).toBeUndefined()
    // Whether the run read it is not known: it is never sent again by itself, and nothing overtakes it.
    expect(ui.queue.value.map((item) => item.status)).toEqual(['uncertain', 'queued'])
    expect(ask).toHaveBeenCalledTimes(1)
    // The user decides: giving it up lets the next message go, for its own target.
    ui.removeQueued(first.id)
    await vi.runAllTimersAsync()
    await vi.waitFor(() => expect(ask).toHaveBeenCalledTimes(2))
    expect(ask.mock.calls[1][0].message).toBe(second.text)
  } finally {
    vi.useRealTimers()
  }
})
it('the user can send an uncertain message again, as a new message', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  try {
    const { ui, ask, resolve, send, answer } = await start()
    ui.enqueue('softer')
    const [item] = ui.queue.value
    vi.spyOn(assistant, 'steer').mockResolvedValue({ input: item.id, status: 'queued' })
    await ui.steerNow(item.id)
    resolve(answer)
    await send
    await vi.advanceTimersByTimeAsync(5000)
    expect(item.status).toBe('uncertain')
    ui.sendQueued(item.id)
    await vi.waitFor(() => expect(ask).toHaveBeenCalledTimes(2))
    expect(ask.mock.calls[1][0]).toMatchObject({ message: 'softer', context: { clip: 'a' } })
  } finally {
    vi.useRealTimers()
  }
})
// A /steer answer can arrive after the run's stream ended. Each is driven by a controlled promise.
function delayedSteer(answer: () => { input: string; status: 'queued' | 'received' | 'returned' }) {
  let arrive!: () => void
  const arrived = new Promise<void>((done) => (arrive = done))
  vi.spyOn(assistant, 'steer').mockImplementation(async () => {
    await arrived
    return answer()
  })
  return arrive
}
it('a late answer that the run handed the message back lets it go as the next turn, for its own target', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  try {
    const { ui, ask, resolve, send, answer } = await start()
    ui.enqueue('softer')
    const [item] = ui.queue.value
    const arrive = delayedSteer(() => ({ input: item.id, status: 'returned' }))
    const steering = ui.steerNow(item.id)
    resolve(answer)
    await send
    await vi.advanceTimersByTimeAsync(5000)
    expect(item.status).toBe('uncertain')
    data.clip = 'b'
    ui.sync()
    arrive()
    await steering
    await vi.runAllTimersAsync()
    expect(ask).toHaveBeenCalledTimes(1) // the panel shows another clip: it waits for the user
    expect(ui.queue.value.map((entry) => entry.status)).toEqual(['returned'])
    data.clip = 'a'
    ui.sync()
    ui.sendQueued(item.id)
    await vi.waitFor(() => expect(ask).toHaveBeenCalledTimes(2))
    expect(ask.mock.calls[1][0]).toMatchObject({ message: 'softer', context: { clip: 'a' } })
  } finally {
    vi.useRealTimers()
  }
})
it('a late answer that the run read the message lets the next one go', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  try {
    const { ui, ask, resolve, send, answer } = await start()
    ui.enqueue('softer')
    ui.enqueue('then louder')
    const [first] = ui.queue.value
    const arrive = delayedSteer(() => ({ input: first.id, status: 'received' }))
    const steering = ui.steerNow(first.id)
    resolve(answer)
    await send
    await vi.advanceTimersByTimeAsync(5000)
    expect(ui.queue.value.map((entry) => entry.status)).toEqual(['uncertain', 'queued'])
    arrive()
    await steering
    await vi.runAllTimersAsync()
    await vi.waitFor(() => expect(ask).toHaveBeenCalledTimes(2))
    expect(ask.mock.calls[1][0].message).toBe('then louder')
    expect(ui.turns.value[0].steered).toEqual(['softer'])
  } finally {
    vi.useRealTimers()
  }
})
it('a retry that is accepted only after the stream ended leaves the message uncertain, never sent again', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  try {
    const { ui, ask, resolve, send, answer } = await start()
    ui.enqueue('softer')
    const [item] = ui.queue.value
    let arrive!: () => void
    const arrived = new Promise<void>((done) => (arrive = done))
    const steer = vi
      .spyOn(assistant, 'steer')
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockImplementationOnce(async () => {
        await arrived
        return { input: item.id, status: 'queued' }
      })
    const steering = ui.steerNow(item.id)
    await vi.waitFor(() => expect(steer).toHaveBeenCalledTimes(2))
    expect(steer.mock.calls[1][2]).toBe(item.id) // the same id: never a second message
    resolve(answer)
    await send
    await vi.advanceTimersByTimeAsync(5000)
    arrive()
    await steering
    await vi.runAllTimersAsync()
    expect(item.status).toBe('uncertain')
    expect(ask).toHaveBeenCalledTimes(1)
  } finally {
    vi.useRealTimers()
  }
})
