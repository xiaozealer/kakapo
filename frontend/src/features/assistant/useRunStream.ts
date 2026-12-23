// Follow one run's live activity over Server-Sent Events (docs/design/LIVE_ACTIVITY.md).
// Reading never executes anything, so reconnecting is always safe: the browser resumes with Last-Event-ID,
// and a new connection after a closed one resumes with ?after=<last seq>. Duplicates fold away in `apply`.
// A run the server does not know (204), a missing route (404) or repeated errors end the stream quietly:
// the panel then behaves exactly as it did before live activity existed.
import { apply, emptyState, type ActivityEvent, type RunState } from './activity'

export interface SourceLike {
  onmessage: ((event: { data: string }) => void) | null
  onerror: ((event: unknown) => void) | null
  readonly readyState: number
  close(): void
}
export type SourceFactory = (url: string) => SourceLike

export type StopReason = 'unavailable' | 'lost'

export interface FollowOptions {
  /** Initial state, for example a reactive object the view already reads. */
  state?: RunState
  /** Called after each event that changed the state. Return the object to keep folding into (a reactive proxy). */
  update?(state: RunState, event: ActivityEvent): RunState | void
  /** The run ended: run.ended, or a snapshot of an ended run. Called once. */
  end?(state: RunState): void
  /** The stream gave up without an end: unknown run or route ('unavailable'), or a lost connection ('lost'). */
  stop?(reason: StopReason, state: RunState): void
  source?: SourceFactory
  /** Reconnections after a stream that delivered events breaks. */
  retries?: number
  /** Reconnections when nothing was ever delivered (204, 404, no backend). */
  probes?: number
  delay?: (attempt: number) => number
  base?: string
}

export interface RunStream {
  readonly run: string
  readonly state: RunState
  readonly closed: boolean
  /** Estimated server clock offset: client Date.now() minus server `at`, in ms. */
  readonly offset: number
  close(): void
}

const CLOSED = 2
const defaultSource: SourceFactory = (url) => new EventSource(url) as unknown as SourceLike

export function runEventsUrl(run: string, after = 0, base = '/api/assistant') {
  return base + '/runs/' + encodeURIComponent(run) + '/events' + (after > 0 ? '?after=' + after : '')
}

function valid(event: unknown): event is ActivityEvent {
  if (!event || typeof event !== 'object') return false
  const { type, seq } = event as { type?: unknown; seq?: unknown }
  return typeof type === 'string' && typeof seq === 'number' && Number.isFinite(seq)
}

export function followRun(run: string, options: FollowOptions = {}): RunStream {
  const factory = options.source ?? defaultSource
  const retries = options.retries ?? 5
  const probes = options.probes ?? 1
  const delay = options.delay ?? ((attempt: number) => Math.min(8000, 500 * 2 ** (attempt - 1)))
  let state = options.state ?? emptyState(run)
  let source: SourceLike | undefined
  let closed = false
  let delivered = false
  let failures = 0
  let timer: ReturnType<typeof setTimeout> | undefined
  let offset = Infinity

  function shut() {
    closed = true
    clearTimeout(timer)
    if (source) {
      source.onmessage = source.onerror = null
      source.close()
    }
  }
  function giveUp() {
    if (closed) return
    shut()
    options.stop?.(delivered ? 'lost' : 'unavailable', state)
  }
  function reconnect() {
    failures++
    if (failures > (delivered ? retries : probes)) return giveUp()
    timer = setTimeout(connect, delay(failures))
  }
  function receive(message: { data: string }) {
    if (closed) return
    let event: unknown
    try {
      event = JSON.parse(message.data)
    } catch {
      return
    }
    if (!valid(event) || (event.run && event.run !== run)) return
    delivered = true
    failures = 0
    if (typeof event.at === 'number') offset = Math.min(offset, Date.now() - event.at)
    const before = state.seq
    if (event.type !== 'snapshot' && event.seq <= before) return // already folded: a resend after reconnecting
    const next = apply(state, event)
    state = options.update?.(next, event) ?? next
    if (state.status !== 'running') {
      shut()
      options.end?.(state)
    }
  }
  function connect() {
    if (closed) return
    let next: SourceLike
    try {
      next = factory(runEventsUrl(run, state.seq, options.base))
    } catch {
      return giveUp()
    }
    source = next
    next.onmessage = receive
    next.onerror = () => {
      if (closed || source !== next) return
      if (next.readyState === CLOSED) {
        // The browser will not retry this one (204, an HTTP error, a wrong content type).
        next.onmessage = next.onerror = null
        next.close()
        reconnect()
      } else if (++failures > (delivered ? retries : probes)) giveUp() // the browser is retrying with Last-Event-ID
    }
  }
  connect()
  return {
    run,
    get state() {
      return state
    },
    get closed() {
      return closed
    },
    get offset() {
      return Number.isFinite(offset) ? offset : 0
    },
    close: shut,
  }
}
