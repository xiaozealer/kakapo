import { ChatNavigationError, documentKey, useSessions, type Chat, type Saved } from './sessions'
import { defaultMode, useHistoryLimit, type AssistantMode } from '../models/preferences'
import { computed, nextTick, onScopeDispose, ref, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { registry, type Proposal } from '../../actions/registry'
import { hostCommands, proposalCommand } from '../../actions/host'
import type { Command, ControlUndo } from '../../api/commands'
import { playbackCommand } from '../../actions/playback'
import { useStudio } from '../../stores/studio'
import { activeSpan, waveRange, selectSpan } from './waveRange'
import { carriesHistory } from './history'
import { serverText } from '../../api/shared'
import { useAttachments, type Attachment } from './attachments'
import { continues, goalHolder, mayContinue } from './goals'
import { approveAll, approveRow, heard, undoRow, type ChapterDraft, type Transport } from './chapterDrafts'
import type { ActivityEvent, RunState, Summary } from './activity'
import { followRun, type RunStream } from './useRunStream'
import { composerStatus, finishingStep, summarize, type Lang } from './liveStatus'
import * as queueing from './queue'
import {
  assistant,
  request as assistantRequest,
  AssistantError,
  type ActiveRun,
  type Context,
  type Guide,
  type Reply,
  type Question,
  type Suggestion,
} from './protocol'
import {
  bookChoice,
  dirty,
  page,
  readScope,
  refreshEditor,
  reviewClip,
  saveDraft,
  visitDocument,
  type Choice,
  type Scope,
} from './scope'

type Phase = 'navigate' | 'save' | 'prepare' | 'ask' | 'resume' | 'confirm' | 'undo' | 'poll' | 'cancel'
interface Exchange {
  references?: Attachment[]
  prompt: string
  stopping?: boolean
  undoing?: boolean
  previousUndo?: string
  offered?: Map<string, Pick<Command, 'title' | 'guard'>>
  commandGuard?: string
  commandLabel?: string
  localUndo?: ControlUndo
  heard?: string
  listening?: boolean
  direct?: boolean
  detached?: boolean
  unsaved?: boolean
  scope: Scope
  reply?: Reply
  stale?: boolean
  dismissed?: boolean
  failed?: string
  note?: string
  /** How the prompt was sent, so a failed or stopped turn can be retried the same way. */
  origin?: Origin
  /** The run answering this exchange (its request id), and its live state while it works. */
  run?: string
  live?: RunState
  /** An approved job's run, while it works. */
  jobLive?: RunState
  /** What the turn's run and the job's run did, once they ended. */
  activity?: Summary
  jobActivity?: Summary
  /** Messages the agent read while it worked on this exchange, and their ids (each is shown once). */
  steered?: string[]
  steeredIds?: string[]
  /** Stopped while a step that cannot be cancelled finishes. */
  finishing?: boolean
  /** The model's text streamed into view for this exchange. */
  streamed?: boolean
  /** The user cancelled this exchange's job. */
  cancelled?: boolean
}
type Origin = 'followup' | 'editor' | 'selection' | 'score'
type QueuedMessage = queueing.Queued<Scope, Attachment>
// A request whose connection failed before an answer: the turn itself may have finished in the server.
const lostConnection = (error: unknown) => !(error instanceof AssistantError)
// An approved action's result nobody could verify: what it saved is unknown until the user checks.
function unverified(reply: Reply | undefined) {
  return reply?.outcome === 'unknown' || !!reply?.chapterDrafts?.some((row) => row.state === 'unknown')
}
/** A run of this conversation that no exchange in view started (the panel was reopened or reloaded). */
interface Background {
  run: string
  title?: string
  live?: RunState
  activity?: Summary
  reply?: Reply
}

function summary(value: unknown): Summary | undefined {
  if (!value || typeof value !== 'object') return
  const { elapsed, actions, steps } = value as Summary
  return typeof elapsed === 'number' && typeof actions === 'number' && Array.isArray(steps) ? (value as Summary) : undefined
}

function matches(entry: Exchange, scope: Scope, saving = false) {
  const key = saving ? 'identity' : 'stamp'
  return (
    entry.scope[key] === scope[key] &&
    (!entry.direct || entry.scope.context.playheadLine === scope.context.playheadLine)
  )
}

// A new selection needs its own proposal. Only the conversation can follow
// a click within the same editor, never a command, file or approval.
function historySource(prior: Exchange | undefined, next: Exchange) {
  if (
    !prior?.reply?.turn ||
    prior.dismissed ||
    prior.detached ||
    prior.failed ||
    prior.direct ||
    next.direct ||
    prior.unsaved ||
    next.unsaved ||
    prior.references?.length ||
    next.references?.length
  )
    return
  return carriesHistory(prior.scope.context, next.scope.context) ? prior.reply.turn : undefined
}

// An inspector or context-menu command acts on exactly the displayed line,
// even when playback put the inspector there. Never send a broader scope.
function selectionContext(context: Context) {
  if (!context.book) return context
  const { enhance, playheadLine, ...selection } = context
  return { ...selection, line: selection.line ?? playheadLine }
}

function exchangeContext(entry: Exchange) {
  return entry.direct ? { ...selectionContext(entry.scope.context), direct: true } : entry.scope.context
}

// Only a live host callback can supply a function. A JSON reply never can.
function sameReferences(a: Attachment[] = [], b: Attachment[] = []) {
  return a.length === b.length && a.every((item, i) => item.id === b[i].id)
}

function reversible(value: unknown): value is ControlUndo {
  return (
    !!value &&
    typeof value === 'object' &&
    'title' in value &&
    typeof value.title === 'string' &&
    'undo' in value &&
    typeof value.undo === 'function'
  )
}
export function auditionPlaying(entry: Exchange, url: string) {
  const position = entry.reply?.auditionRequired
  if (position && entry.reply?.audio?.[position - 1]?.url === url) entry.heard = url
}
export function needsAudition(entry: Exchange) {
  const position = entry.reply?.auditionRequired
  if (position === undefined) return false
  const target = entry.reply?.audio?.[position - 1]?.url
  return !target || target !== entry.heard
}

export function useAssistant() {
  // The panel's own listeners on the page: all of them end with it (see the scope's teardown below).
  const listeners = new AbortController()
  const studio = useStudio()
  const historyTurns = useHistoryLimit()
  const { t } = useI18n()
  function offer(entry: Exchange, ctx: Context) {
    entry.offered = new Map(
      Array.from(hostCommands(ctx, studio, t), ([name, { title, guard }]) => [name, { title, guard }]),
    )
    if (!entry.offered.size) return {}
    return {
      controls: [...entry.offered.keys()],
      controlLabels: Object.fromEntries(
        Array.from(entry.offered, ([id, action]) => [id, action.title.slice(0, 160)]),
      ),
    }
  }
  function resolveCommand(ctx: Context, reply: Reply) {
    if (reply.action === 'playback') return playbackCommand(ctx, reply.playback)
    if (!reply.command) return
    return reply.action === 'control'
      ? hostCommands(ctx, studio, t).get(reply.command)
      : proposalCommand(ctx, reply, studio, t)
  }
  async function invoke() {
    const entry = active.value
    if (!entry || !entry.commandLabel || entry.dismissed || busy.value || !entry.reply) return
    const { reply } = entry
    const command =
      current(entry) &&
      !dirty() &&
      !document.querySelector('dialog[open]') &&
      resolveCommand(entry.scope.context, reply)
    if (
      !command ||
      command.disabledReason ||
      command.title !== entry.commandLabel ||
      command.guard !== entry.commandGuard
    ) {
      entry.stale = true
      entry.note = ui(
        'That control changed. Check the editor and ask again.',
        '此操作已变化，请检查编辑器并重试。',
      )
      return
    }
    entry.dismissed = true
    try {
      const result: unknown = command.run()
      if (reversible(result)) {
        // Reversible host changes are synchronous. Only adopt a changed
        // preference stamp for the same underlying selection.
        sync()
        if (!matches(entry, scope.value, true)) {
          entry.stale = true
          return
        }
        entry.scope = scope.value
        delete entry.commandLabel
        entry.localUndo = result
        entry.note = result.title
        entry.dismissed = false
      } else await result
    } catch (error) {
      entry.failed = failure(error)
    }
  }
  function undoControl() {
    const entry = active.value
    if (!entry?.localUndo || entry.dismissed || busy.value || document.querySelector('dialog[open]')) return
    try {
      const restored = current(entry) && !dirty() && entry.localUndo.undo()
      entry.note = restored
        ? ui('Previous settings restored.', '已恢复先前设置。')
        : ui('The target changed. Undo was skipped.', '目标已变化，已跳过撤销。')
    } catch (error) {
      entry.failed = failure(error)
    }
    entry.dismissed = true
    delete entry.localUndo
    sync()
  }
  const ui = (en: string, zh: string) => (studio.lang === 'zh' ? zh : en)
  const open = ref(false)
  const guide = shallowRef<Guide>()
  const choice = ref<Choice>('auto')
  const first = ref<number>()
  const last = ref<number>()
  const draft = ref('')
  const attachments = useAttachments(ui)
  const turns = ref<Exchange[]>([])
  // Per conversation: which tier of the assistant's tools asks first. A new chat starts from Settings › AI.
  const mode = ref<AssistantMode>(defaultMode())
  const active = computed(() => turns.value.at(-1))
  const changedReferences = computed(
    () => !!active.value?.references && !attachments.matches(active.value.references),
  )
  const phase = ref<Phase>()
  const job = computed(() => active.value?.reply?.job)
  const busy = computed(() => !!phase.value || !!job.value || !!active.value?.listening)
  // Only planning calls and explicitly cancelable jobs can be stopped.
  const pending = shallowRef<{ id: string; controller: AbortController; restore?: string }>()
  const canStop = computed(
    () => !!pending.value || !!(job.value && active.value?.reply?.cancelable && !active.value.stopping),
  )
  const lang = computed<Lang>(() => (studio.lang === 'zh' ? 'zh' : 'en'))
  // Live activity (docs/design/LIVE_ACTIVITY.md): one stream per run this panel follows. Only a working
  // run keeps live state; a finished one keeps its compact summary. Without the routes nothing changes.
  const streams = new Map<string, RunStream>()
  // Runs whose stream gave up (no route, unknown run, lost): a job's next poll does not reopen them.
  const quiet = new Set<string>()
  const queue = ref<QueuedMessage[]>([])
  const background = ref<Background[]>([])
  const liveTurn = computed(() => {
    const state = active.value?.live
    return state?.status === 'running' ? state : undefined
  })
  const liveJob = computed(() => {
    const state = job.value ? active.value?.jobLive : undefined
    return state?.status === 'running' ? state : undefined
  })
  const clock = ref(Date.now())
  let offset = 0
  // The server's clock, for the elapsed time of a running step.
  const now = computed(() => clock.value - offset)
  const ticking = computed(
    () =>
      turns.value.some((entry) => entry.live?.status === 'running' || entry.jobLive?.status === 'running') ||
      background.value.some((item) => item.live?.status === 'running'),
  )
  watch(
    ticking,
    (on, _, cleanup) => {
      if (!on) return
      clock.value = Date.now()
      const tick = window.setInterval(() => (clock.value = Date.now()), 250)
      cleanup(() => clearInterval(tick))
    },
    { immediate: true },
  )
  const status = computed(() => {
    if (active.value?.listening) return ui('Loading audio', '正在加载音频')
    if (job.value && !phase.value) return ui('Status unknown', '进度未知')
    if (active.value?.stopping) return ui('Stopping', '正在停止')
    if (active.value?.undoing || phase.value === 'undo') return ui('Undoing', '正在撤销')
    if (job.value)
      return composerStatus(
        liveJob.value,
        active.value?.reply?.cancelable ? ui('Rendering preview', '正在生成试听') : ui('Applying', '正在应用'),
        lang.value,
      )
    if (phase.value === 'navigate') return ui('Opening chat', '正在打开对话')
    if (phase.value === 'save') return ui('Checking selection', '正在检查选区')
    if (phase.value === 'resume') return ui('Reopening preview', '正在重新打开试听')
    if (phase.value === 'confirm') return ui('Starting action', '正在启动操作')
    if (phase.value === 'ask') return composerStatus(liveTurn.value, ui('Planning', '正在规划'), lang.value)
    return ui('Preparing preview', '正在准备预览')
  })
  const elapsed = ref('0:00')
  watch(
    busy,
    (running, _, cleanup) => {
      if (!running) return
      elapsed.value = '0:00'
      const start = performance.now()
      const tick = window.setInterval(() => {
        const seconds = Math.floor((performance.now() - start) / 1000)
        elapsed.value = Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0')
      }, 1000)
      cleanup(() => clearInterval(tick))
    },
    { flush: 'sync' },
  )
  const limit = computed(() => studio.chapter.rows.length)
  const invalid = computed(
    () =>
      choice.value === 'scene' &&
      (!first.value ||
        !last.value ||
        !Number.isInteger(first.value) ||
        !Number.isInteger(last.value) ||
        first.value < 1 ||
        last.value < first.value ||
        last.value > limit.value),
  )
  const base = shallowRef(readScope('auto'))
  const automatic = shallowRef(base.value)
  const suggestions = shallowRef<Suggestion[]>([])
  const inspector = ref(document.body.classList.contains('insp'))
  const panes = new MutationObserver(() => {
    inspector.value = document.body.classList.contains('insp')
    sync()
  })
  panes.observe(document.body, { attributes: true, attributeFilter: ['class'] })
  const scope = computed(() => withRange(base.value))
  const sessions = useSessions(open, scope, busy, draft, () => {
    for (const run of [...streams.keys()]) release(run)
    quiet.clear()
    queue.value = []
    background.value = []
    turns.value = []
    attachments.clear()
    mode.value = defaultMode()
  })
  async function reopen(chat: Chat, visible: () => boolean) {
    const live = () => open.value && sessions.browsing.value && visible()
    if (busy.value || !live()) return
    // Hold automatic restoration through intermediate states (the project
    // loads before Review). The user selected a specific thread, not the latest.
    phase.value = 'navigate'
    try {
      sync()
      const target = documentKey(chat.destination)
      if (target !== documentKey(scope.value.context)) {
        if (chat.destination.voice && !studio.cast.some((v) => v.name === chat.destination.voice))
          throw new ChatNavigationError(ui('This voice is unavailable in the current bank.', '当前声音库中没有此声音。'))
        const next = await visitDocument(chat.destination, live, studio.flush, ui)
        if (!live()) return
        choice.value = next
        sync()
        await nextTick()
      }
      if (!live() || target !== documentKey(scope.value.context)) throw new Error()
      const saved = await assistantRequest<Saved>('/sessions/open', {
        id: chat.id,
        context: scope.value.context,
        activate: true,
      })
      if (!live()) return
      sync()
      if (!saved.current || saved.id !== chat.id || target !== documentKey(scope.value.context))
        throw new Error()
      sessions.restore(saved)
    } finally {
      phase.value = undefined
    }
  }
  function withRange(source: Scope): Scope {
    if (source.context.enhance !== 'scene') return source
    const context = { ...source.context, startLine: first.value, endLine: last.value }
    return {
      ...source,
      context,
      identity: JSON.stringify([source.identity, context]),
      stamp: JSON.stringify([source.stamp, context]),
    }
  }
  function sync() {
    if (waveRange.value && !activeSpan()) selectSpan()
    if (choice.value.startsWith('voice:') && !studio.cast.some((v) => 'voice:' + v.name === choice.value))
      choice.value = 'studio'
    const previousClip = automatic.value.context.clip
    automatic.value = readScope('auto')
    if (choice.value === 'parent' && !(automatic.value.context.project && automatic.value.item))
      choice.value = 'auto'
    const next = choice.value === 'auto' ? automatic.value : readScope(choice.value)
    const old = base.value.context
    if (
      bookChoice(choice.value) &&
      (!next.context.book ||
        (old.book && (next.context.book !== old.book || next.context.chapter !== old.chapter)) ||
        (automatic.value.context.clip && automatic.value.context.clip !== previousClip) ||
        (choice.value === 'script' && automatic.value.context.book))
    ) {
      choice.value = 'auto'
      base.value = automatic.value
    } else base.value = next
  }
  watch(choice, (value) => {
    if (value === 'scene') {
      first.value = automatic.value.context.line
      last.value = undefined
    }
  })
  watch(
    [
      () => studio.library,
      () => studio.chapter,
      () => studio.lang,
      () => studio.cast,
      () => studio.selected,
      page,
      reviewClip,
      waveRange,
      choice,
    ],
    sync,
  )
  function picked() {
    if (refreshing) return
    choice.value = 'auto'
    sync()
  }
  function detachSelection() {
    choice.value = readScope('chapter').context.book ? 'chapter' : 'parent'
    sync()
  }
  window.addEventListener('studio:pick', picked, { signal: listeners.signal })
  window.addEventListener('studio:selection', sync, { signal: listeners.signal })
  function useSelection(script = false) {
    // A selected backing clip normally addresses the linked project. Enhance
    // opens the same assistant on the story, without deselecting that clip.
    const chapter = script && readScope('script')
    if (chapter && chapter.context.book) base.value = chapter
    if (script && active.value?.direct) active.value.detached = true
    choice.value = chapter && chapter.context.book && !automatic.value.context.book ? 'script' : 'auto'
    sync()
  }
  const focus = computed(() => (open.value ? scope.value : automatic.value))
  const specific = computed(
    () =>
      !!(
        focus.value.context.clip ||
        focus.value.context.line ||
        (!open.value && focus.value.context.playheadLine)
      ),
  )
  watch(
    () => {
      if (!(open.value || inspector.value) || !specific.value || focus.value.locked) return
      // The same line offers the same actions across autosaves. Clip actions
      // depend on the actual take and must refresh with the project revision.
      return focus.value.context.book
        ? JSON.stringify([focus.value.identity, focus.value.context.playheadLine])
        : focus.value.stamp
    },
    (stamp, _, cleanup) => {
      suggestions.value = []
      if (!stamp) return
      const control = new AbortController()
      const timer = window.setTimeout(async () => {
        try {
          const data = await assistant.suggestions(selectionContext(focus.value.context), control.signal)
          if (!control.signal.aborted && data && Array.isArray(data.suggestions))
            suggestions.value = data.suggestions.filter((item) => item.label && item.message)
        } catch {
          /* The freeform prompt remains available on its own. */
        }
      }, 100)
      cleanup(() => {
        clearTimeout(timer)
        control.abort()
      })
    },
    { immediate: true },
  )
  // Ignore a late guide when the UI language changes. Suggestions are examples,
  // never submitted or fetched until the user actually opens the assistant.
  watch([open, () => studio.lang], async ([visible, lang], _, cleanup) => {
    if (!visible) return
    const control = new AbortController()
    cleanup(() => control.abort())
    guide.value = undefined
    try {
      const data = await assistant.guide(lang, control.signal)
      if (!control.signal.aborted && Array.isArray(data.capabilities)) guide.value = data
    } catch {
      /* A server can support the conversation without the optional guide. */
    }
  })

  function current(entry: Exchange) {
    return !entry.stale && matches(entry, withRange(readScope(choice.value)))
  }
  let refreshing = false,
    saving = false
  watch([() => scope.value.stamp, () => scope.value.context.playheadLine], () => {
    const entry = active.value
    if (entry && !refreshing && !matches(entry, scope.value, saving)) entry.stale = true
  })
  function changed(e: Event) {
    if (!active.value || !(e.target instanceof Element)) return
    if (e.target.closest('#src, #lines, #insp, #pjname, #ownname')) active.value.stale = true
  }
  document.addEventListener('input', changed, { signal: listeners.signal })

  // A job stays attached to its own card after the drawer closes. Cancelling
  // invalidates only the outstanding GET. Never replay a write on a timeout.
  let timer: number | undefined
  let polling: AbortController | undefined
  let disposed = false
  let confirmed = false
  function stopPolling() {
    clearTimeout(timer)
    polling?.abort()
    polling = undefined
  }
  // Timers this panel starts are its own: none outlives it. A callback never runs once it is gone.
  const timers = new Set<number>()
  function later(callback: () => void, ms = 0) {
    const id = window.setTimeout(() => {
      timers.delete(id)
      if (!disposed) callback()
    }, ms)
    timers.add(id)
  }
  // Teardown belongs to the scope that owns this state (the panel's component, or any effect scope), so it also
  // runs where no component unmounts.
  onScopeDispose(() => {
    disposed = true
    pending.value?.controller.abort()
    stopPolling()
    for (const id of timers) clearTimeout(id)
    timers.clear()
    for (const run of [...streams.keys()]) release(run)
    panes.disconnect()
    listeners.abort()
  })
  // Follow a run's events for an exchange: the turn it answers ('live') or its approved job ('jobLive').
  // With `resume`, continue from the state already shown (after a lost connection) instead of from the start.
  function follow(entry: Exchange, run: string, field: 'live' | 'jobLive', resume = false) {
    if (disposed || streams.has(run) || (quiet.has(run) && !resume)) return
    const record = field === 'live' ? 'activity' : 'jobActivity'
    let stream: RunStream | undefined = undefined
    stream = followRun(run, {
      state: resume && entry[field]?.run === run ? entry[field] : undefined,
      update(state, event) {
        if (stream) offset = stream.offset
        entry[field] = state
        if (event.type === 'run.ended') entry[record] = summary(event.summary) ?? entry[record]
        observe(entry, event, entry[field]!)
        return entry[field]
      },
      end(state) {
        shown(entry, release(run, state), state)
        if (!entry[record] && state.order.length) entry[record] = summarize(state)
        if (field === 'live') {
          if (entry.finishing) {
            entry.finishing = false
            entry.note = ui('Stopped', '已停止')
          }
          finalize(entry, 'live')
        } else if (active.value === entry && entry.reply?.job === run && phase.value === 'poll') {
          // The job ended: fetch its receipt now instead of at the next poll.
          clearTimeout(timer)
          void check()
        }
      },
      stop() {
        if (quiet.size > 256) quiet.clear()
        quiet.add(run)
        release(run)
        finalize(entry, field)
      },
    })
    if (!stream.closed) streams.set(run, stream)
    else release(run)
  }
  // Every way a run's stream ends comes through here: the run's end (with its whole record), the stream giving up,
  // a forced close after the card arrived, a conversation switch and teardown. Messages still on their way to the
  // run are settled the same way each time: from its record when there is one, else they become uncertain (never
  // sent again by themselves; the user can send them again or remove them). Returns the messages the run read.
  function release(run: string, state?: RunState) {
    const stream = streams.get(run)
    streams.delete(run)
    stream?.close()
    const read = queueing.settle(queue.value, run, state)
    ended(run, state)
    return read
  }
  // Waiting for a run's end (completion recovery): resolved with its final state, or nothing if the stream gave up.
  const endings = new Map<string, ((state?: RunState) => void)[]>()
  function ended(run: string, state?: RunState) {
    const waiting = endings.get(run)
    endings.delete(run)
    for (const resolve of waiting ?? []) resolve(state)
    if (state) later(advance) // messages it handed back, or that never reached it, may now go as the next turn
  }
  function ending(entry: Exchange, run: string) {
    const state = entry.live?.run === run ? entry.live : undefined
    if (state && state.status !== 'running') return Promise.resolve(state)
    return new Promise<RunState | undefined>((resolve) => {
      endings.set(run, [...(endings.get(run) ?? []), resolve])
      // Reading the run again never runs anything: resume following it from what is already shown.
      if (!streams.has(run)) follow(entry, run, 'live', true)
    })
  }
  // The POST's connection failed, but the turn may have finished in the server: adopt its card from the run's own
  // end. Recovering only ever reads the run; the request is never sent again. An answer from the server itself (an
  // error status) is authoritative and is not second-guessed.
  async function recover(entry: Exchange, run: string, error: unknown): Promise<Reply | undefined> {
    if (!lostConnection(error) || disposed) return
    const state = await ending(entry, run)
    const reply = state?.status === 'completed' ? state.reply : undefined
    return reply && typeof reply === 'object' ? (reply as Reply) : undefined
  }
  // What a run's own record says about the messages sent to it: read ones show in the exchange, each once.
  function shown(entry: Exchange, read: QueuedMessage[], state: RunState) {
    for (const [input, record] of Object.entries(state.inputs ?? {}))
      if (record.status === 'received')
        said(entry, input, read.find((item) => item.input === input || item.id === input)?.text ?? record.text)
  }
  function said(entry: Exchange, input: string, text: string) {
    const ids = (entry.steeredIds ??= [])
    if (ids.includes(input) || !text) return
    ids.push(input)
    ;(entry.steered ??= []).push(text)
  }
  /** What a message typed now is about: the panel's target and its attachments. */
  function here(): queueing.About<Scope, Attachment> {
    return { identity: place(scope.value), scope: scope.value, references: attachments.snapshot() }
  }
  // The target a message is about. Its conversation needs no check: switching conversations clears the queue.
  const place = (target: Scope) => target.identity
  const aboutTurn = (entry: Exchange): queueing.About<Scope, Attachment> => ({
    identity: place(entry.scope),
    scope: entry.scope,
    references: entry.references,
  })
  // Steering the agent read or handed back, from the run's own record (an event or a snapshot after reconnecting):
  // read messages show in the exchange; returned ones queue again, still about what this turn was about.
  function observe(entry: Exchange, event: ActivityEvent, state: RunState) {
    if (event.type === 'text.delta') entry.streamed = true
    else if (event.type === 'snapshot' || event.type.startsWith('input.'))
      shown(entry, queueing.reconcile(queue.value, state, aboutTurn(entry)), state)
  }
  // Keep only a compact summary once the run ended and the exchange has its outcome (card, failure or stop).
  // With `force`, also stop following a run whose end did not arrive in time.
  function finalize(entry: Exchange, field: 'live' | 'jobLive', force = false) {
    const state = entry[field]
    if (!state) return
    const settled = field === 'live' ? !!(entry.reply || entry.failed || entry.dismissed) : !entry.reply?.job
    if (!settled) return
    if (streams.has(state.run)) {
      if (!force) return
      release(state.run) // its end never came: what was sent to it is settled without its record
    }
    const record = field === 'live' ? 'activity' : 'jobActivity'
    if (!entry[record] && state.order.length) entry[record] = summarize(state)
    delete entry[field]
  }
  function settleLive(entry: Exchange) {
    finalize(entry, 'live')
    finalize(entry, 'jobLive')
    // A reply is authoritative; stop following a run whose end is late.
    if (entry.live || entry.jobLive)
      later(() => {
        finalize(entry, 'live', true)
        finalize(entry, 'jobLive', true)
      }, 5000)
  }
  // Runs of this conversation still working that nothing here follows: show them as they continue.
  function adopt(item: ActiveRun) {
    if (disposed || !item || typeof item.run !== 'string' || !item.run || streams.has(item.run)) return
    // A run an exchange here started, whose connection was lost: follow it again from where it stopped.
    const owner = turns.value.find((entry) => entry.run === item.run || entry.reply?.job === item.run)
    if (owner) return follow(owner, item.run, owner.run === item.run ? 'live' : 'jobLive', true)
    if (background.value.some((entry) => entry.run === item.run)) return
    while (background.value.length >= 4 && !background.value[0].live) background.value.shift()
    if (background.value.length >= 4) return
    background.value.push({ run: item.run, title: typeof item.title === 'string' ? item.title : undefined })
    const entry = background.value.at(-1)!
    let stream: RunStream | undefined = undefined
    stream = followRun(item.run, {
      update(state, event) {
        if (stream) offset = stream.offset
        entry.live = state
        if (event.type === 'run.ended') {
          entry.activity = summary(event.summary)
          if (event.reply && typeof event.reply === 'object') entry.reply = event.reply as Reply
        }
        // Its target is not known here: a message it hands back waits for the user, never goes by itself.
        if (event.type === 'snapshot' || event.type.startsWith('input.')) queueing.reconcile(queue.value, state)
        return entry.live
      },
      end(state) {
        release(item.run, state)
        if (!entry.activity && state.order.length) entry.activity = summarize(state)
        delete entry.live
      },
      stop() {
        release(item.run)
        background.value = background.value.filter((other) => other.run !== item.run)
      },
    })
    if (!stream.closed) streams.set(item.run, stream)
  }
  // Reopening the panel or returning to a conversation: follow its runs that are still working.
  watch(
    [open, () => sessions.id.value],
    ([visible, session], _, cleanup) => {
      if (!visible || !session) return
      const control = new AbortController()
      cleanup(() => control.abort())
      assistant
        .runs(session, control.signal)
        .then((runs) => {
          if (!control.signal.aborted && Array.isArray(runs) && sessions.id.value === session) runs.forEach(adopt)
        })
        .catch(() => undefined)
    },
    { immediate: true },
  )
  // Typed while the assistant works: queued for the next turn, or sent to the running turn now.
  const canSteer = computed(
    () => !!pending.value && !!liveTurn.value && liveTurn.value.kind === 'turn' && active.value?.run === pending.value.id,
  )
  // Each message keeps what it was typed about, and is only ever sent for that (see queue.ts).
  function enqueue(text: string) {
    sync()
    return !!queueing.enqueue(queue.value, text, here())
  }
  /** The last turn's outcome could not be verified: the queue waits for the user. */
  const unverifiedTurn = computed(() => unverified(active.value?.reply))
  /** Messages written about something other than what the panel shows now: they wait for the user. */
  const retargeted = computed(() =>
    queue.value.filter((item) => queueing.retargeted(item, place(scope.value))).map((item) => item.id),
  )
  async function steerNow(id: string) {
    const turn = active.value
    const run = turn?.run
    const target = queue.value.find((entry) => entry.id === id)
    // A message about another target never joins a turn working on this one.
    if (!turn || !run || !canSteer.value || !target || queueing.retargeted(target, place(turn.scope))) return
    const item = queueing.steering(queue.value, id, run)
    if (item) await deliver(turn, item, run)
  }
  // POST the message with its own id. Sending the same id again never adds it twice, so after a lost answer it is
  // asked once more; whatever is still unknown after that stays uncertain until the run's record settles it.
  // The answer may come at any time, even after the run's stream ended or the message went on to another run:
  // it applies only to this attempt, and the queue decides what it may still change.
  async function deliver(turn: Exchange, item: QueuedMessage, run: string, again = true): Promise<void> {
    const attempt = { id: item.id, run }
    try {
      const answer = await assistant.steer(run, item.text, item.id)
      if (typeof answer?.input !== 'string') queueing.uncertain(queue.value, attempt)
      else {
        const status = answer.status === 'received' || answer.status === 'returned' ? answer.status : 'queued'
        const read = queueing.acknowledged(queue.value, attempt, answer.input, status, streams.has(run))
        if (read) said(turn, answer.input, read.text)
      }
    } catch (error) {
      // The run said no: it never had the message, which waits for the next turn instead.
      if (error instanceof AssistantError && error.status === 409) queueing.declined(queue.value, attempt)
      else {
        queueing.uncertain(queue.value, attempt)
        if (again && !disposed && queueing.unsettled(queue.value, attempt)) return deliver(turn, item, run, false)
      }
    }
    advance() // whatever the answer settled (read, handed back, declined) may let the queue go on
  }
  function sendQueued(id: string) {
    const item = queue.value.find((entry) => entry.id === id)
    // An uncertain message goes again only when the user says so; a retargeted one only through retargetQueued.
    if (!item || busy.value || queueing.inFlight(item) || retargeted.value.includes(id)) return
    void send(item.text, 'followup', {}, item)
  }
  /** The user's choice: send a message written about another target to what the panel shows now. */
  function retargetQueued(id: string) {
    const item = queue.value.find((entry) => entry.id === id)
    if (!item || queueing.inFlight(item)) return
    sync()
    item.about = here()
    if (!busy.value) sendQueued(id)
  }
  function editQueued(id: string) {
    const item = queueing.remove(queue.value, id)
    if (item) draft.value = draft.value.trim() ? draft.value + '\n' + item.text : item.text
  }
  // Removing the message at the front (an uncertain one the user gave up, say) lets the rest go on in order.
  function removeQueued(id: string) {
    if (queueing.remove(queue.value, id)) advance()
  }
  function outcome(entry: Exchange | undefined): queueing.Outcome {
    if (!entry || entry.failed || !entry.reply) return 'failed'
    if (entry.dismissed || entry.finishing || entry.cancelled) return 'cancelled'
    const reply = entry.reply
    // Transport completion is not success: an outcome nobody could verify holds what would build on it.
    if (unverified(reply)) return 'uncertain'
    // An approval the user has not answered stays in front: a queued message never supersedes it.
    if (reply.token || reply.planReview?.length || reply.chapterDrafts?.some((item) => item.token) || needsAudition(entry))
      return 'waiting'
    return 'completed'
  }
  // A turn completed with a verified outcome: send the next queued message, for the target it was written about.
  // A failure, a stop, a pending approval, an unknown outcome or a changed target keeps the queue for the user.
  function advance() {
    if (disposed || busy.value) return
    const next = queueing.nextToSend(queue.value, outcome(active.value))
    if (!next) return
    sync()
    if (queueing.retargeted(next, place(scope.value))) return
    later(() => {
      if (!busy.value && queue.value.includes(next) && queueing.waiting(next) && !retargeted.value.includes(next.id))
        void send(next.text, 'followup', {}, next)
    })
  }
  watch(busy, (working) => {
    if (!working) advance()
  })
  function retry(entry: Exchange) {
    if (busy.value || entry !== active.value || !entry.origin || entry.reply || !(entry.failed || entry.dismissed)) return
    if (draft.value.trim() === entry.prompt) draft.value = ''
    void send(entry.prompt, entry.origin)
  }
  async function receive(entry: Exchange, reply: Reply) {
    if (disposed || active.value !== entry) return
    if ((!reply.turn && !reply.job) || typeof reply.title !== 'string') throw new AssistantError(502)
    if (reply.action === 'control') {
      const offered = reply.command && entry.offered?.get(reply.command)
      if (!offered) throw new AssistantError(409)
      entry.commandLabel = offered.title
      entry.commandGuard = offered.guard
    } else if (reply.action === 'playback') {
      // A temporary voice speed belongs to the audition that was visible at request time.
      if (entry.scope.context.playheadLine) entry.direct = true
      entry.commandLabel = playbackCommand(entry.scope.context, reply.playback)?.title
      if (!entry.commandLabel)
        entry.note = ui(
          'Check the position and expand the timeline. Voice previews need a recorded line.',
          '请检查位置并展开时间线。人声试听需要已有录音的台词。',
        )
    } else if (reply.command) {
      const command = resolveCommand(entry.scope.context, reply)
      entry.commandGuard = command?.guard
      if (command?.disabledReason) entry.note = command.disabledReason
      else if (command) entry.commandLabel = command.title
      else
        entry.note = ui(
          'Reopen the saved selection to run this action.',
          '请重新打开已保存的选区以执行此操作。',
        )
    }
    delete entry.offered
    entry.reply = reply
    if (reply.mode) mode.value = reply.mode
    if (!reply.job) entry.stopping = false
    if (!entry.activity && !entry.jobActivity) entry.activity = summary(reply.activity)
    if (reply.job) {
      phase.value = 'poll'
      follow(entry, reply.job, 'jobLive')
      // The run's events report progress; polling stays as the fallback, less often while events arrive.
      timer = window.setTimeout(() => check(), entry.jobLive?.status === 'running' ? 4000 : 1200)
      return
    }
    settleLive(entry)
    const switched = !!reply.createdChapter || !!reply.openChapter ||
      (reply.refresh === 'project' && !!reply.project && reply.project !== entry.scope.context.project)
    const handoff = switched && confirmed && !!(reply.token || reply.undo)
    if (!handoff) sessions.received(entry.scope.context, reply, entry.prompt)
    if (reply.refresh) {
      const canRefresh = () => current(entry) && !dirty() && !document.querySelector('dialog[open]')
      refreshing = true
      try {
        // Never navigate on an unconfirmed suggestion.
        if (
          (!switched || confirmed) &&
          canRefresh() &&
          (await refreshEditor(reply, entry.scope, canRefresh))
        ) {
          if (switched) useSelection()
          await nextTick()
          sync()
          entry.scope = scope.value
          if (handoff && sessions.switching.value) {
            sessions.handoff(reply)
            turns.value = [{ prompt: reply.title, reply, scope: scope.value }]
          }
        } else if (!switched || confirmed) {
          entry.stale = true
          entry.note = ui(
            'The editor changed. Reopen the item to see the saved result.',
            '编辑内容已变化。请重新打开相应项目查看保存的结果。',
          )
        }
      } catch {
        entry.stale = true
        entry.note = ui(
          'Could not refresh the editor. Reopen the item to check the result.',
          '无法刷新编辑器。请重新打开相应项目查看结果。',
        )
      } finally {
        refreshing = false
      }
    }
    if (!current(entry)) entry.stale = true
    phase.value = undefined
    // The same rule as the queue: a goal's next round never builds on an outcome nobody could verify.
    if (continues(reply.goal, mode.value) && !entry.stale && outcome(entry) === 'completed') continueGoal(entry)
  }
  // An active goal in Autonomous mode: the panel sends the next round when the server says it may.
  // A bounded number of rounds per message the user sent; the server also stops on budgets and no progress.
  const MAX_AUTO_ROUNDS = 24
  let autoRounds = 0
  function continueGoal(entry: Exchange, declined = false) {
    if (autoRounds >= MAX_AUTO_ROUNDS) return
    later(() => {
      if (!mayContinue(entry, { current: active.value === entry, busy: busy.value, declined })) return
      autoRounds += 1
      void send(ui('Continue toward the goal.', '继续推进目标。'), 'followup', { goalRound: true })
    })
  }
  // The goal row stays on the newest answered exchange while a round runs, so Pause and Stop work then.
  const goalEntry = computed(() => goalHolder(turns.value))
  async function goalControl(command: 'pause' | 'resume' | 'stop') {
    const entry = goalEntry.value
    const turn = entry?.reply?.goal && entry.reply.turn
    // Pause and Stop land while a round runs: the server keeps them over that round's outcome.
    if (!entry || !turn || (command === 'resume' && busy.value)) return
    try {
      const { goal } = await assistant.goal(turn, exchangeContext(entry), command)
      entry.reply!.goal = goal
      if (command === 'resume') autoRounds = 0
      if (continues(goal, mode.value)) continueGoal(entry)
    } catch (error) {
      entry.failed = failure(error)
    }
  }
  // Chapter subagents' drafts: each row is approved through the same single approval as any card, and keeps its
  // own reply (preview, measurements, warnings, the receipt's outcome and changed records) and its own Undo.
  const draftTransport: Transport = {
    act: (action, token) => assistant.act(action, token),
    poll: (job) => assistant.poll(job, new AbortController().signal),
    pause: (ms) => new Promise((done) => later(done, ms)),
    stopped: () => disposed,
  }
  function draftsReady(source: Exchange) {
    if (busy.value || document.querySelector('dialog[open]')) return false
    if (!current(source) || dirty()) {
      source.note = ui('Check the saved book and ask again.', '请确认书籍已保存，然后重新请求。')
      return false
    }
    return true
  }
  async function draftWork(source: Exchange, rows: ChapterDraft[], work: () => Promise<void>) {
    if (!draftsReady(source)) return
    phase.value = 'confirm'
    confirmed = true
    try {
      await work()
    } finally {
      phase.value = undefined
    }
    // Saved chapter work (applied, undone or unknown): the editor shows the saved book again, once.
    const saved = rows.find(
      (row) => row.reply?.refresh && ['applied', 'undone', 'unknown'].includes(row.state ?? '') && !row.reply.token,
    )
    if (saved?.reply && !disposed && current(source) && !dirty())
      await refreshEditor(saved.reply, source.scope, () => current(source)).catch(() => false)
  }
  const approveDraft = (source: Exchange, draft: ChapterDraft) =>
    draftWork(source, [draft], () => approveRow(draft, draftTransport, failure))
  const approveAllDrafts = (source: Exchange) => {
    const rows = source.reply?.chapterDrafts ?? []
    return draftWork(source, rows, () => approveAll(rows, draftTransport, failure))
  }
  const undoDraft = (source: Exchange, draft: ChapterDraft) =>
    draftWork(source, [draft], () => undoRow(draft, draftTransport, failure))
  // A row's preview: switching auditions addresses the row's own turn, on the chapter it was drafted for.
  async function loadDraftAudition(source: Exchange, draft: ChapterDraft, index: number, signal: AbortSignal) {
    const turn = draft.reply?.turn
    if (!turn || busy.value || !current(source) || dirty())
      throw new Error(ui('Ask for a fresh preview of this selection.', '请重新预览所选内容。'))
    const context: Context = { workspace: 'script', lang: source.scope.context.lang, ...draft.context }
    try {
      return (await assistant.audition(turn, context, index, signal)).audio
    } catch (error) {
      throw new Error(failure(error))
    }
  }
  function failure(error: unknown) {
    if (error instanceof AssistantError && error.message && error.message !== 'Not Found')
      return serverText(error.message)
    return ui(
      'Could not reach AI Kakapo. Check the local server and try again.',
      '无法连接 AI Kakapo。请检查本机服务后重试。',
    )
  }
  function retainUndo(entry: Exchange) {
    if (entry.previousUndo && current(entry) && !dirty()) {
      entry.reply = {
        title: ui('Last applied edit', '上一步已应用的编辑'),
        scope: entry.scope.item,
        used: 'rules',
        detail: ui('You can still undo the earlier edit.', '仍可撤销上一步编辑。'),
        undo: entry.previousUndo,
      }
    }
  }
  async function check(cancel = false) {
    const entry = active.value
    const id = entry?.reply?.job
    if (!entry || !id || phase.value === 'cancel' || (cancel && !entry.reply?.cancelable)) return
    stopPolling()
    const control = (polling = new AbortController())
    if (cancel) entry.stopping = entry.cancelled = true
    phase.value = cancel ? 'cancel' : 'poll'
    entry.failed = undefined
    try {
      const reply = await (cancel ? assistant.cancel(id) : assistant.poll(id, control.signal))
      if (!control.signal.aborted) await receive(entry, reply)
    } catch (error) {
      if (control.signal.aborted) return
      phase.value = undefined
      if (cancel) entry.stopping = false
      if (entry.reply && error instanceof AssistantError && [404, 409, 410].includes(error.status)) {
        delete entry.reply.job
        settleLive(entry)
        entry.reply.title = ui('Action stopped', '操作已停止')
        entry.reply.detail = ''
        if (entry.previousUndo) retainUndo(entry)
        else entry.stale = true
      }
      entry.failed = failure(error)
    }
  }
  async function plan(entry: Exchange, question: Question, restore?: string) {
    // The service can also run on a LAN where randomUUID isn't exposed.
    const id =
      crypto.randomUUID?.() ??
      Array.from(crypto.getRandomValues(new Uint8Array(16)), (v) => v.toString(16).padStart(2, '0')).join(
        '',
      )
    const controller = new AbortController()
    pending.value = { id, controller, restore }
    phase.value = 'ask'
    // Open the run's event stream first: the server waits briefly for the run this request starts.
    entry.run = id
    follow(entry, id, 'live')
    try {
      question.session = sessions.target(question.context)
      if (entry.references?.length) question.attachments = entry.references.map((item) => item.id)
      let answer: Reply
      try {
        answer = await assistant.ask(question, id, controller.signal)
      } catch (error) {
        if (controller.signal.aborted) return
        // The card is adopted once, from whichever path delivered it: here, the run's own end.
        const recovered = await recover(entry, id, error)
        if (!recovered || controller.signal.aborted) throw error
        answer = recovered
      }
      if (controller.signal.aborted) return
      pending.value = undefined
      await receive(entry, answer)
    } catch (error) {
      // A stopped turn must never clear the next turn's state or restore an old prompt.
      if (!controller.signal.aborted) throw error
    } finally {
      if (pending.value?.id === id) pending.value = undefined
    }
  }
  function stopRequest() {
    if (!canStop.value) return
    const request = pending.value
    if (!request) return void check(true)
    const entry = active.value!
    pending.value = undefined
    request.controller.abort()
    // Stopping a goal's round pauses the goal too: nothing continues until the user resumes it.
    if (goalEntry.value?.reply?.goal?.status === 'active') void goalControl('pause')
    entry.dismissed = true
    entry.note = ui('Stopped', '已停止')
    // A step that cannot be cancelled finishes first: say so until the run ends.
    if (finishingStep(entry.live)) {
      entry.finishing = true
      entry.note = ui('Finishing current step…', '正在完成当前步骤…')
    }
    delete entry.offered
    // A message queued while it worked comes back to the composer first; the stopped prompt has Retry.
    const queued = queue.value.find(queueing.waiting)
    if (queued && !draft.value) {
      queueing.remove(queue.value, queued.id)
      draft.value = queued.text
    }
    if (request.restore && !draft.value) draft.value = request.restore
    phase.value = undefined
    finalize(entry, 'live')
    void assistant.stop(request.id).catch(() => {
      entry.note = ui(
        'Stopped waiting. Studio could not confirm cancellation.',
        '已停止等待，工作室无法确认取消。',
      )
    })
  }
  async function send(
    message?: string,
    origin: 'followup' | 'editor' | 'selection' | 'score' = 'followup',
    extra: Pick<Question, 'planDecision' | 'goalRound'> = {},
    queued?: QueuedMessage,
  ) {
    if (busy.value || invalid.value || document.querySelector('dialog[open]')) return
    const composer = origin === 'followup'
    if (composer && !queued && attachments.blocked) return
    sync()
    // Never silently retarget: a queued message is sent only for the target it was written about.
    if (queued && queueing.retargeted(queued, place(scope.value))) return
    if (!(await sessions.ready())) return
    const input = message ?? draft.value
    const text = input.trim()
    if (!text) return
    if (!extra.goalRound) autoRounds = 0
    phase.value = 'save'
    confirmed = false
    const previous = active.value
    // An edit can invalidate a preview without moving the conversation to a new target.
    // A goal round continues from its own turn, also after the user declined that turn's card.
    const same =
      previous &&
      (!previous.dismissed || !!extra.goalRound) &&
      !previous.detached &&
      matches(previous, scope.value, true)
    const direct = origin === 'selection' || (origin === 'followup' && same && previous.direct)
    // An inspector shortcut must not borrow a private, unsent composer draft; a queued message keeps its own.
    const references = queued ? queued.about?.references : composer ? attachments.snapshot() : undefined
    const entry: Exchange = { prompt: text, scope: scope.value, direct, references, origin }
    turns.value.push(entry)
    if (queued) queueing.remove(queue.value, queued.id)
    const turn = active.value!
    // A shortcut can match a separately typed, unsent composer draft.
    if (message === undefined) draft.value = ''
    try {
      saving = true
      try {
        await saveDraft()
        sync()
        await nextTick()
      } finally {
        saving = false
      }
      if (turn.stale || !matches(turn, scope.value, true)) {
        turn.failed = ui(
          'Selection changed before sending. Check the scope and send again.',
          '发送前选区已改变。请核对范围后重新发送。',
        )
        phase.value = undefined
        if (!draft.value) draft.value = input
        return
      }
      turn.scope = { ...scope.value, context: turn.scope.context }
      const unsaved = dirty()
      // Follow-ups in an Edit with AI conversation stay bound to the clicked
      // selection. A fresh editor command must not revise that scoped preview.
      const follow =
        same &&
        (queued
          ? sameReferences(previous.references, references)
          : composer
            ? attachments.matches(previous.references)
            : !previous.references?.length) &&
        matches(previous, scope.value, true) &&
        !previous.failed &&
        !unsaved &&
        origin !== 'selection' &&
        origin !== 'score' &&
        !!previous.direct === !!turn.direct
      const target = turn.direct ? selectionContext(turn.scope.context) : turn.scope.context
      const context = { ...target, dirty: unsaved, ...(turn.direct && { direct: true }) }
      if (unsaved) {
        turn.stale = true
        turn.unsaved = true
      }
      await plan(
        turn,
        {
          message: text,
          context,
          previous: follow ? previous.reply?.turn : undefined,
          historyFrom: composer && !follow ? historySource(previous, turn) : undefined,
          intent: origin === 'score' ? 'score' : undefined,
          ...(origin === 'score' ? {} : offer(turn, context)),
          historyTurns: historyTurns.value,
          historyOnly: !!follow && !current(previous!),
          mode: mode.value,
          ...(follow && extra),
        },
        message === undefined ? input : undefined,
      )
    } catch (error) {
      turn.failed = failure(error)
      if (!draft.value) draft.value = input
      phase.value = undefined
      settleLive(turn)
    }
  }
  function actionScope() {
    sync()
    return open.value ? scope.value : automatic.value
  }

  async function preview(proposal: Proposal) {
    if (busy.value || invalid.value) return
    sync()
    if (!(await sessions.ready())) return
    const item: Exchange = { prompt: proposal.title, scope: scope.value }
    turns.value.push(item)
    const turn = active.value!
    if (proposal.stamp !== turn.scope.stamp || dirty()) {
      turn.failed = ui('The selection changed. Reopen Actions.', '选区已更改，请重新打开操作列表。')
      return
    }
    phase.value = 'prepare'
    confirmed = false
    try {
      await receive(turn, await registry.preview(proposal, sessions.target(proposal.context)))
    } catch (error) {
      turn.failed = failure(error)
      phase.value = undefined
    }
  }
  async function loadAudition(entry: Exchange, index: number, signal: AbortSignal) {
    const key = entry.reply?.turn
    if (!key || active.value !== entry || busy.value || !current(entry) || dirty() || entry.dismissed)
      throw new Error(ui('Ask for a fresh preview of this selection.', '请重新预览所选内容。'))
    entry.listening = true
    try {
      const result = await assistant.audition(key, exchangeContext(entry), index, signal)
      if (!current(entry) || dirty()) throw new AssistantError(409)
      return result.audio
    } catch (error) {
      throw new Error(failure(error))
    } finally {
      entry.listening = false
    }
  }
  function resumeLabel(reply: Reply) {
    return reply.resume === 'undo'
      ? ui('Review last edit', '查看上次编辑')
      : ui('Back to preview', '返回试听')
  }
  // Tell the server the user dismissed a proposal, so the assistant learns it was declined.
  // The approval is retired either way; a network error must not keep the card alive.
  // A plan card: approving sends the user's click as the next message. It approves no edit.
  function approvePlan() {
    const entry = active.value
    if (!entry?.reply?.planReview?.length || busy.value) return
    if (!current(entry) || dirty()) {
      entry.stale = true
      entry.note = ui('The selection changed. Ask for a new plan.', '选区已更改，请重新请求计划。')
      return
    }
    void send(ui('Approve plan', '批准计划'), 'followup', { planDecision: 'approve' })
  }
  async function cancelPlan() {
    const entry = active.value
    const turn = entry?.reply?.planReview?.length && entry.reply.turn
    if (!entry || !turn || busy.value) return
    try {
      await assistant.cancelPlan(turn, exchangeContext(entry))
      delete entry.reply!.planReview
      entry.note = ui('Plan cancelled. Nothing ran.', '计划已取消，未执行任何操作。')
    } catch (error) {
      entry.failed = failure(error)
    }
  }
  function decline(entry: Exchange | undefined) {
    const turn = entry?.reply?.token && entry.reply.turn
    if (!entry || !turn) return
    void assistant
      .dismiss(turn, exchangeContext(entry))
      .then((answer) => {
        // Declining answers the approval a goal was waiting for; it may continue.
        if (!answer.goal || !entry.reply) return
        entry.reply.goal = answer.goal
        if (continues(answer.goal, mode.value)) continueGoal(entry, true)
      })
      .catch(() => undefined)
  }
  // `choice` is the model to try for 'advance', or the alternative to offer for 'switch'.
  async function act(
    kind: 'confirm' | 'undo' | 'resume' | 'plan' | 'advance' | 'switch',
    choice?: string,
  ) {
    const model = choice
    const source = active.value
    const reply = source?.reply
    if (kind === 'confirm' && source && needsAudition(source)) return
    const token = {
      switch: reply?.token && (reply.draftBranches?.length ?? 0) > 1 && choice && reply.turn,
      advance: reply?.canAdvance && reply.turn,
      plan: reply?.canPlan && reply.turn,
      resume: reply?.resume && reply.turn,
      confirm: reply?.token,
      undo: reply?.undo,
    }[kind]
    if (busy.value || !source || !token || source.dismissed || document.querySelector('dialog[open]'))
      return
    if (kind !== 'undo' && changedReferences.value) {
      source.note = ui('References changed. Send a new request.', '参考资料已变化，请重新发送请求。')
      return
    }
    if (!current(source) || dirty()) {
      source.stale = true
      source.note = ui(
        'Check the saved selection and ask for a fresh preview.',
        '请确认所选内容已保存，然后重新预览。',
      )
      return
    }
    phase.value = kind === 'confirm' || kind === 'undo' || kind === 'resume' ? kind : 'prepare'
    confirmed = kind === 'confirm'
    turns.value.push({
      prompt: {
        advance: model ? ui('Try ' + model, '试用 ' + model) : reply?.setupPlugin
          ? ui('Resume after setup', '安装后继续')
          : ui('Preview next step', '预览下一步'),
        switch: ui('Switch to alternative: ', '切换备选方案：') + choice,
        plan: ui('Try as an edit', '尝试编辑'),
        resume: resumeLabel(reply!),
        confirm: reply!.confirm!,
        undo: ui('Undo', '撤销'),
      }[kind],
      undoing: kind === 'undo',
      references: source.references,
      previousUndo: kind === 'advance' || kind === 'confirm' ? reply?.undo : undefined,
      scope: source.scope,
      direct: source.direct,
    })
    const next = active.value!
    try {
      if (kind !== 'confirm' && kind !== 'undo') {
        const context = exchangeContext(source)
        if (kind === 'plan') {
          await plan(
            next,
            {
              message: source.prompt,
              context,
              previous: token,
              intent: 'preview',
              ...offer(next, context),
              historyTurns: historyTurns.value,
              mode: mode.value,
            },
            source.prompt,
          )
        } else if (kind === 'switch') {
          await receive(
            next,
            await assistant.switchDraft(token, context, choice!, sessions.target(context)),
          )
        } else await receive(next, await assistant[kind](token, context, model))
      } else {
        await receive(next, await assistant.act(kind, token))
      }
    } catch (error) {
      next.failed = failure(error)
      retainUndo(next)
      next.note = ui(
        'Check the editor before requesting another change.',
        '再次请求更改前，请先检查编辑器里的结果。',
      )
      phase.value = undefined
    }
  }
  return {
    open,
    sessions,
    reopen,
    inspector,
    guide,
    ui,
    choice,
    automatic,
    suggestions,
    specific,
    first,
    last,
    limit,
    invalid,
    draft,
    turns,
    attachments,
    changedReferences,
    active,
    phase,
    job,
    busy,
    status,
    elapsed,
    canStop,
    stopRequest,
    scope,
    sync,
    useSelection,
    detachSelection,
    actionScope,
    preview,
    send,
    check,
    loadAudition,
    resumeLabel,
    invoke,
    undoControl,
    act,
    decline,
    mode,
    approvePlan,
    cancelPlan,
    goalControl,
    goalEntry,
    approveDraft,
    approveAllDrafts,
    undoDraft,
    loadDraftAudition,
    draftHeard: heard,
    lang,
    now,
    queue,
    background,
    canSteer,
    enqueue,
    retargeted,
    retargetQueued,
    unverifiedTurn,
    steerNow,
    sendQueued,
    editQueued,
    removeQueued,
    retry,
  }
}
