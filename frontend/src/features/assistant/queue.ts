// Messages the user typed while the assistant was working (docs/design/LIVE_ACTIVITY.md, Steering delivery).
//
// Each message has its own id from the moment it is typed. The id is also its id on the server when it is sent to
// a running turn, so what became of it is always looked up by id, never by its words: the same words typed twice
// are two messages.
//
// queued    → waits above the composer; sent as the next turn when the current one completes
// sending   → "Send now" posted it to the running turn (/steer); no answer yet
// sent      → the run accepted it; the agent takes it at its next decision. Only while this panel follows the
//             run: its record is what settles the message later. When the run's stream ends without that record,
//             or the acceptance arrives after it ended, the message is uncertain instead
// uncertain → whether it arrived is not known. Never sent again by itself: the run's events, or the same id sent
//             again (which never adds it twice), settle it; if nothing can, the user decides
// returned  → the run ended without reading it: back in the queue, marked, sent like any queued message
// received  → the agent read it: it leaves the queue and shows in the conversation
//
// Each answer to /steer belongs to one attempt: a message and the run it was sent to. An answer that arrives late,
// after the message was settled or sent to another run, changes nothing. Only the final answers (received,
// returned) settle a message whose run is no longer followed.
//
// A message also keeps what it was typed about (`about`): the selection and attachments it was written for
// (switching conversations clears the queue). It is only ever sent for that target. When the panel shows something else by the time it would
// be sent, it waits for the user (send it to the current selection instead, edit or remove it).
import type { InputState, RunState } from './activity'

export type QueueStatus = 'queued' | 'sending' | 'sent' | 'uncertain' | 'returned'

/** What a message was written about. `identity` names the target (selection, workspace, project, chapter). */
export interface About<Scope = unknown, Reference = unknown> {
  identity: string
  scope?: Scope
  references?: Reference[]
}

export interface Queued<Scope = unknown, Reference = unknown> {
  /** The message's own id, chosen when it was typed: also its id on the server once it is sent. */
  id: string
  text: string
  status: QueueStatus
  /** The id the run answered with, when it differs from `id` (a server that names messages itself). */
  input?: string
  run?: string
  about?: About<Scope, Reference>
}

/** How the last turn ended, for what may follow it by itself. */
export type Outcome = 'completed' | 'failed' | 'cancelled' | 'waiting' | 'uncertain'

// 8–64 characters of [A-Za-z0-9_-], as the server accepts (activity.INPUT_ID). The service can also run on a LAN
// where randomUUID isn't exposed.
export function messageId() {
  return (
    crypto.randomUUID?.() ??
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (v) => v.toString(16).padStart(2, '0')).join('')
  )
}

export const MAX_QUEUED = 20

/** One attempt to deliver a message: its id and the run it was sent to. */
export interface Attempt {
  id: string
  run: string
}

export function enqueue<S, R>(list: Queued<S, R>[], text: string, about?: About<S, R>) {
  const trimmed = text.trim()
  if (!trimmed || list.length >= MAX_QUEUED) return
  const entry: Queued<S, R> = { id: messageId(), text: trimmed, status: 'queued', about }
  list.push(entry)
  return entry
}

export function remove<T extends Queued>(list: T[], id: string) {
  const index = list.findIndex((entry) => entry.id === id)
  if (index < 0 || inFlight(list[index])) return
  return list.splice(index, 1)[0]
}

export const inFlight = (entry: Queued) => entry.status === 'sending' || entry.status === 'sent'
/** Waiting to be sent as a turn of its own: it never reached a run, or a run handed it back unread. */
export const waiting = (entry: Queued) => entry.status === 'queued' || entry.status === 'returned'
/** Its id on the run it was sent to. */
const key = (entry: Queued) => entry.input ?? entry.id

/** Whether the message was written about something other than `identity` (what the panel shows now). */
export const retargeted = (entry: Queued, identity: string) =>
  !entry.about || entry.about.identity !== identity

// "Send now": the message goes to the running turn.
export function steering<T extends Queued>(list: T[], id: string, run: string) {
  const entry = list.find((item) => item.id === id)
  if (!entry || !waiting(entry)) return
  entry.status = 'sending'
  entry.run = run
  return entry
}

// The message of this attempt, while the attempt's answer can still change it (no answer settled it yet).
function pending<T extends Queued>(list: T[], attempt: Attempt) {
  const index = list.findIndex((item) => item.id === attempt.id && item.run === attempt.run)
  const status = list[index]?.status
  return status === 'sending' || status === 'uncertain' ? index : -1
}

/** Whether an answer to this attempt can still change its message (it is still in the queue, unsettled). */
export const unsettled = <T extends Queued>(list: T[], attempt: Attempt) => pending(list, attempt) >= 0

/**
 * The run's answer to /steer: the message's id there and what became of it. `observed` says whether this panel
 * still follows the run: accepted but unread, the message is `sent` only then, since the run's record settles it.
 * Returns the entry if it was read.
 */
export function acknowledged<T extends Queued>(
  list: T[],
  attempt: Attempt,
  input: string,
  status: InputState['status'],
  observed: boolean,
) {
  const index = pending(list, attempt)
  if (index < 0) return
  if (input !== list[index].id) list[index].input = input
  return settleOne(list, index, status, observed)
}

/** The run said no (it is no longer running): the message never reached it and waits for the next turn. */
export function declined<T extends Queued>(list: T[], attempt: Attempt) {
  const entry = list[pending(list, attempt)]
  if (!entry) return
  entry.status = 'queued'
  delete entry.run
  delete entry.input
  return entry
}

/** The request failed: whether the run has the message is not known. It is never sent again by itself. */
export function uncertain<T extends Queued>(list: T[], attempt: Attempt) {
  const entry = list[pending(list, attempt)]
  if (!entry || entry.status !== 'sending') return
  entry.status = 'uncertain'
  return entry
}

// The one transition to a run's word about a message. Received and returned are final whenever they arrive;
// accepted-but-unread is `sent` only while the run is followed, otherwise nothing would ever settle it.
function settleOne<T extends Queued>(
  list: T[],
  index: number,
  status: InputState['status'],
  observed: boolean,
): T | undefined {
  const entry = list[index]
  if (status === 'received') return list.splice(index, 1)[0]
  if (status === 'returned') {
    entry.status = 'returned'
    delete entry.run
    delete entry.input
  } else entry.status = observed ? 'sent' : 'uncertain'
  return undefined
}

/**
 * Bring the queue in line with a run's own record of its messages (an event or a snapshot): the run is the
 * authority. Messages it read leave the queue and are returned, so the conversation can show them. A message the
 * run handed back that this panel never had (it was sent from an earlier view) joins the queue as returned, with
 * `about` from `owner` if the panel knows what that run was about.
 */
export function reconcile<S, R>(list: Queued<S, R>[], state: RunState, owner?: About<S, R>) {
  const read: Queued<S, R>[] = []
  for (const [input, record] of Object.entries(state.inputs ?? {})) {
    const index = list.findIndex((entry) => key(entry) === input && (!entry.run || entry.run === state.run))
    if (index >= 0) {
      const entry = list[index]
      if (entry.status === 'queued' || entry.status === 'returned') continue // not sent to this run
      if (record.status === 'queued' && entry.status === 'sent') continue
      const taken = settleOne(list, index, record.status, true) // the record itself is the run being followed
      if (taken) read.push(taken)
    } else if (record.status === 'returned' && record.text.trim() && list.length < MAX_QUEUED) {
      list.push({ id: input, text: record.text.trim(), status: 'returned', about: owner })
    }
  }
  return read
}

/**
 * The run ended and `state` is its whole record. Anything still in flight to it is settled from that record. A
 * message the record does not have never reached the run (it accepts nothing after it ends): it is queued again.
 * Without the whole record (the stream gave up), messages that may have arrived become uncertain, never queued.
 */
export function settle<S, R>(list: Queued<S, R>[], run: string, state?: RunState) {
  const read = state ? reconcile(list, state) : []
  for (const entry of list) {
    if (entry.run !== run || !(inFlight(entry) || entry.status === 'uncertain')) continue
    if (!state) entry.status = 'uncertain'
    else if (entry.status === 'sending' || entry.status === 'uncertain') {
      entry.status = 'queued'
      delete entry.run
      delete entry.input
    } else entry.status = 'uncertain' // accepted, yet missing from the run's record: let the user decide
  }
  return read
}

// What to send when a turn ends: the first waiting message, only after a turn that completed with a verified
// outcome. A failure, a stop, an approval the user has not answered or an outcome nobody could verify keeps the
// queue as it is. Messages stay in order: when the first one is held, nothing behind it overtakes it.
export function nextToSend<T extends Queued>(list: T[], outcome: Outcome) {
  if (outcome !== 'completed') return
  const first = list[0]
  return first && waiting(first) ? first : undefined
}
