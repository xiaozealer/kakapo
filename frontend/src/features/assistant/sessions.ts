import { computed, ref, shallowRef, watch, type Ref } from 'vue'
import { request, type Context, type Reply } from './protocol'
import type { Scope } from './scope'
import type { Summary } from './activity'

export class ChatNavigationError extends Error {}
export type Destination = Pick<Context, 'workspace' | 'project' | 'book' | 'chapter' | 'voice'>
export interface Chat {
  destination: Destination
  id: string
  title: string
  scope: string
  updated: number
  pinned: boolean
  group: string
}
export interface Saved {
  id: string
  title: string
  scope: string
  current: boolean
  entries: Array<{
    user: string
    model?: string
    title?: string
    intro?: string
    detail?: string
    details?: string[]
    warning?: string
    preview?: boolean
    /** What the assistant did for this answer, saved with the exchange. */
    activity?: Summary
  }>
}

export function documentKey({ workspace, project, book, chapter, voice }: Destination) {
  return JSON.stringify([workspace, project, book, chapter, voice])
}

// Only the server's text transcript survives a document change. Never cache live
// turns, file handles, approval tickets or undo callbacks in the thread picker.
export function useSessions(
  open: Ref<boolean>,
  scope: Ref<Scope>,
  busy: Ref<boolean>,
  draft: Ref<string>,
  reset: () => void,
) {
  const key = computed(() => documentKey(scope.value.context))
  const owner = ref(key.value)
  const switching = computed(() => owner.value !== key.value)
  const saved = shallowRef<Saved>()
  const id = ref<string>()
  const title = ref('')
  const error = ref(false)
  const browsing = ref(false)
  const drafts = new Map<string, string>()
  const hasDraft = computed(() => !!id.value && drafts.has(owner.value))
  const blank = new Set<string>()
  let generation = 0
  let loaded = false
  let pending: Promise<void> | undefined

  function draftKey() {
    return id.value ?? owner.value
  }
  function park() {
    if (draft.value) drafts.set(draftKey(), draft.value)
    else if (id.value || (loaded && !pending)) drafts.delete(draftKey())
  }
  function resetThread() {
    generation++
    pending = undefined
    reset()
    id.value = undefined
    title.value = draft.value = ''
    saved.value = undefined
    error.value = browsing.value = false
  }
  function clear(discard = false) {
    if (id.value && !discard) park()
    resetThread()
    loaded = true
    blank.add(owner.value)
    drafts.delete(owner.value)
    if (!discard) {
      // Persist an explicit blank selection, without creating a transcript.
      const token = generation
      pending = request('/sessions/open', { context: scope.value.context, activate: true })
        .then(() => {})
        .catch(() => {
          if (token === generation) error.value = true
        })
        .finally(() => {
          if (token === generation) pending = undefined
        })
    }
  }
  function resumeDraft() {
    const text = drafts.get(owner.value)
    if (!text || !id.value) return
    clear()
    draft.value = text
  }
  function handoff(reply: Reply) {
    park()
    resetThread()
    owner.value = key.value
    loaded = true
    id.value = reply.session
    title.value = reply.title
    blank.delete(owner.value)
  }
  function attach(chat: Saved) {
    saved.value = chat
    title.value = chat.title
    id.value = chat.id
    blank.delete(owner.value)
    if (!draft.value) draft.value = drafts.get(chat.id) ?? ''
  }
  function restore(chat: Saved) {
    if (id.value === chat.id) {
      browsing.value = false
      return
    }
    park()
    resetThread()
    owner.value = key.value
    loaded = true
    attach(chat)
  }
  function forget(session: string) {
    drafts.delete(session)
    if (session === id.value) {
      clear(true)
      browsing.value = true
    }
  }

  // An in-flight job finishes against its original selection. Switch before
  // accepting the next request, even if the drawer was closed during the job.
  watch(
    [key, open, busy],
    ([current, visible, working]) => {
      if (working) return
      if (owner.value !== current) {
        park()
        resetThread()
        owner.value = current
        loaded = blank.has(current)
        if (loaded) draft.value = drafts.get(current) ?? ''
      }
      if (!visible || loaded || browsing.value) return
      loaded = true
      const token = ++generation
      pending = request<Saved>('/sessions/open', { context: scope.value.context })
        .then((chat) => {
          if (token !== generation) return
          if (chat.current && chat.id) attach(chat)
          else if (!draft.value) draft.value = drafts.get(current) ?? ''
        })
        .catch(() => {
          if (token === generation) error.value = true
        })
        .finally(() => {
          if (token === generation) pending = undefined
        })
    },
    { flush: 'sync' },
  )

  async function ready() {
    const token = generation
    const identity = scope.value.identity
    if (pending) await pending
    return (
      identity === scope.value.identity &&
      token === generation &&
      !busy.value &&
      !switching.value &&
      !browsing.value
    )
  }
  function target(context: Context) {
    if (owner.value !== documentKey(context)) throw new Error('Workspace changed')
    loaded = true
    blank.delete(owner.value)
    return id.value ?? 'new'
  }
  function received(context: Context, reply: Reply, prompt: string) {
    if (reply.job || documentKey(context) !== owner.value) return
    if (!title.value) title.value = prompt.trim().slice(0, 80) || reply.title
    drafts.delete(draftKey())
    id.value = reply.session
    error.value = !!reply.historyError
  }
  return {
    browsing,
    saved,
    id,
    title,
    error,
    switching,
    clear,
    restore,
    forget,
    ready,
    target,
    received,
    handoff,
    hasDraft,
    resumeDraft,
  }
}
