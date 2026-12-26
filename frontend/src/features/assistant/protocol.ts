// The editor sends stable identifiers only. Draft text, the transcript and voice
// samples stay in their owning views. Scope and continuation tokens are distinct.
import type { Usage } from './budgets'
import type { ChapterDraft } from './chapterDrafts'
import type { Goal } from './goals'
import type { Summary } from './activity'
export const maxMessageChars = 65_536

export interface Context {
  workspace: 'studio' | 'script' | 'timeline' | 'review' | 'exports' | 'voices'
  lang: 'en' | 'zh'
  project?: string
  clip?: string
  rangeStart?: number
  rangeEnd?: number
  book?: string
  chapter?: number
  line?: number
  playheadLine?: number
  castPool?: string[]
  reviewSession?: number
  voice?: string
  direct?: boolean
  dirty?: boolean
  enhance?: 'auto' | 'scene' | 'chapter' | 'book'
  startLine?: number
  endLine?: number
}
export interface Guide {
  model?: string
  capabilities: {
    title: string
    example: string
    workspace: string
    requires?: 'clip' | 'project' | 'book' | ''
  }[]
}
export interface Suggestion {
  label: string
  message: string
  /** The bound tool that can do it (server-side registry). */
  tool?: string
}
export interface ReplyLink {
  query?: string
  plugin?: string
  label: string
  target: string
  filename?: string
  text?: string
}

// Subtitle downloads are always created from local plain text. No link, path,
// MIME type, HTML or script from an assistant reply controls browser navigation.
export function subtitleFile(link: ReplyLink): link is ReplyLink & { filename: string; text: string } {
  if (link.target !== 'subtitle' || typeof link.filename !== 'string' || typeof link.text !== 'string')
    return false
  if (!/^[\p{L}\p{N}_ -]{1,60}\.(?:srt|vtt)$/u.test(link.filename)) return false
  return link.filename.endsWith('.vtt')
    ? /^WEBVTT\n\n1\n\d{2,}:\d\d:\d\d\.\d{3} --> /.test(link.text)
    : /^1\n\d{2,}:\d\d:\d\d,\d{3} --> /.test(link.text)
}

export interface AudioTake {
  label: string
  url: string
}
export interface ChapterMix {
  chapter: number
  duration: number
  changes: number
  cues: { at: number; label: string; change?: string; group?: number }[]
  sample?: { start: number; end: number }
}
type Auditions =
  | { kind: 'line'; items: { chapter: number; line: number; label: string }[]; selected: number }
  | { kind: 'mix'; items: ChapterMix[]; selected: number }

export type MixChange =
  | { field: 'gain_db' | 'pan'; from?: number; to: number }
  | { field: 'mute' | 'solo'; from?: boolean; to: boolean }

export interface EditSubject {
  controls?: MixChange[]
  kind: 'project' | 'track' | 'clip' | 'book' | 'chapter' | 'line'
  id: string
  label: string
  change: 'updated' | 'added' | 'removed' | 'reordered'
  chapter?: number
  start_s?: number
  end_s?: number
  from_position?: number
  position?: number
  /** The card claims anything inside this record: Studio had no exact list of changes. */
  within?: boolean
}

export interface DraftBranch {
  name: string
  edits: number
  active: boolean
}

export interface Reply {
  session?: string
  historyError?: boolean
  // A pending job becomes a conversational turn only when the action finishes.
  turn?: string
  title: string
  intro?: string
  detail: string
  details?: string[]
  subjects?: EditSubject[]
  checked?: string[]
  scope: string
  used: 'model' | 'rules'
  model?: string
  action?: string
  command?: string
  commandArgs?: unknown
  chapters?: number[]
  queueRevision?: string
  playback?: unknown
  createdChapter?: number
  openChapter?: number
  warning?: string
  audio?: AudioTake[]
  auditions?: Auditions
  auditionRequired?: number
  /** Alternatives of a pending timeline draft, when there is more than one. Only the active one has an approval. */
  draftBranches?: DraftBranch[]
  links?: ReplyLink[]
  /** Short answers to the assistant's question. Clicking one sends it as the next message. */
  choices?: string[]
  /** The assistant's own stage list for a multi-step request. Display only. */
  stages?: { title: string; status: 'pending' | 'in_progress' | 'done' }[]
  usage?: Usage[]
  canPlan?: boolean
  /** The conversation's autonomy mode after this turn. */
  mode?: AssistantMode
  /** A plan the assistant proposed for review: Approve plan, Revise or Cancel. Approving approves no edit. */
  planReview?: { title: string; detail: string }[]
  /** The conversation's goal after this turn: an objective that continues across rounds. */
  goal?: Goal
  /** Drafts built by chapter subagents, one approval each. The assistant never receives these approvals. */
  chapterDrafts?: ChapterDraft[]
  remaining?: string[]
  canReviseStep?: boolean
  canAdvance?: boolean
  setupPlugin?: string
  modelAlternatives?: { name: string; label: string }[]
  resume?: 'preview' | 'undo'
  confirm?: string
  token?: string
  undo?: string
  /** The records an approved action changed, from Studio's receipt. */
  changed?: EditSubject[]
  /** The receipt's outcome: rendered for a private preview, applied, or unknown when Studio cannot tell. */
  outcome?: 'rendered' | 'applied' | 'unknown'
  refresh?: 'book' | 'project' | 'models' | 'voices' | 'exports' | 'generation'
  project?: string
  clip?: string
  job?: string
  cancelable?: boolean
  /** What the run that produced this card did, compactly: steps, outcomes and durations. */
  activity?: Summary
}

/** A run still working for a conversation, to follow again after the panel reopens. */
export interface ActiveRun {
  run: string
  kind: 'turn' | 'job'
  title?: string
}

export class AssistantError extends Error {
  constructor(
    readonly status: number,
    detail?: string,
    /** A finished approved action's receipt: refused, failed or unknown, and the records it changed. */
    readonly outcome?: 'refused' | 'failed' | 'unknown',
    readonly changed?: EditSubject[],
  ) {
    super(detail)
  }
}

export async function request<T>(
  suffix: string,
  body?: object,
  signal?: AbortSignal,
  prefix = '/api/assistant',
): Promise<T> {
  const response = await fetch(prefix + suffix, {
    signal,
    cache: 'no-store',
    ...(body && {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  })
  const data = await response.json().catch(() => null)
  if (!response.ok || !data) {
    const outcome = ['refused', 'failed', 'unknown'].includes(data?.outcome) ? data.outcome : undefined
    throw new AssistantError(
      response.status,
      typeof data?.detail === 'string' ? data.detail : '',
      outcome,
      outcome && Array.isArray(data?.changed) ? data.changed : undefined,
    )
  }
  return data
}
export interface Question {
  session?: string
  attachments?: string[]
  message: string
  context: Context
  previous?: string
  historyFrom?: string
  intent?: 'preview' | 'score'
  controls?: string[]
  controlLabels?: Record<string, string>
  historyTurns: import('../models/preferences').HistoryLimit
  historyOnly?: boolean
  mode?: AssistantMode
  planDecision?: 'approve'
  /** The next round of an active goal in Autonomous mode, sent by the panel when the server allows it. */
  goalRound?: boolean
}
/** Which tier of the assistant's tools asks first. Reads always run; applying always asks. */
export type AssistantMode = import('../models/preferences').AssistantMode
export const assistant = {
  suggestions(context: Context, signal: AbortSignal) {
    const { project, clip, book, chapter, line, lang, rangeStart, rangeEnd } = context
    const selection: Record<string, string> | undefined =
      project && clip
        ? {
            project,
            clip,
            lang,
            // The server binds the selection's tools: a chip is offered only when a tool can do it.
            ...(rangeStart != null && rangeEnd != null && { rangeStart: String(rangeStart), rangeEnd: String(rangeEnd) }),
          }
        : book && chapter && line
          ? { book, chapter: String(chapter), line: String(line), lang }
          : undefined
    if (!selection) return
    return request<{ kind: string; suggestions: Suggestion[] }>(
      '/suggestions?' + new URLSearchParams(selection),
      undefined,
      signal,
    )
  },
  guide: (lang: Context['lang'], signal: AbortSignal) => request<Guide>('?lang=' + lang, undefined, signal),
  ask: (question: Question, requestId: string, signal: AbortSignal) =>
    request<Reply>('', { ...question, requestId }, signal),
  stop: (requestId: string) => request<unknown>('/stop', { requestId }),
  dismiss: (turn: string, context: Context) =>
    request<{ dismissed: boolean; goal?: Goal }>('/dismiss', { turn, context }),
  goal: (turn: string, context: Context, command: 'pause' | 'resume' | 'stop') =>
    request<{ goal: Goal }>('/goal', { turn, context, command }),
  switchDraft: (turn: string, context: Context, branch: string, session?: string) =>
    request<Reply>('/draft/switch', { turn, context, branch, session }),
  cancelPlan: (turn: string, context: Context) =>
    request<{ cancelled: boolean }>('/plan/cancel', { turn, context }),
  advance: (turn: string, context: Context, model?: string) => request<Reply>('/advance', { turn, context, model }),
  resume: (turn: string, context: Context) => request<Reply>('/resume', { turn, context }),
  audition: (turn: string, context: Context, index: number, signal: AbortSignal) =>
    request<{ audio: AudioTake[] }>('/audition', { turn, context, index }, signal),
  act: (action: 'confirm' | 'undo', token: string) => request<Reply>('/' + action, { token }),
  poll: (job: string, signal: AbortSignal) =>
    request<Reply>('/jobs/' + encodeURIComponent(job), undefined, signal),
  cancel: (job: string) => request<Reply>('/jobs/' + encodeURIComponent(job) + '/cancel', {}),
  // Live activity (docs/design/LIVE_ACTIVITY.md). Events are read with EventSource (useRunStream.ts).
  runs: (session: string, signal?: AbortSignal) =>
    request<ActiveRun[]>('/runs?' + new URLSearchParams({ session }), undefined, signal),
  // `id`: the message's own id. Sending it again never adds it twice; the answer says what became of it.
  steer: (run: string, message: string, id?: string) =>
    request<{ input: string; status?: 'queued' | 'received' | 'returned' }>(
      '/runs/' + encodeURIComponent(run) + '/steer',
      { message, ...(id && { id }) },
    ),
}

// Media returned by the local service must never trigger a remote fetch.
export function localAudio(url: string) {
  try {
    if (typeof url !== 'string' || !url.trim()) return false
    const media = new URL(url, location.href)
    return media.origin === location.origin && media.protocol === location.protocol
  } catch {
    return false
  }
}
