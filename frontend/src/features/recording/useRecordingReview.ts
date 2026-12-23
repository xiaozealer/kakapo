import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { choose, excerpts, inspect, session, type Row, type Scope } from './recordingReview'

export interface ReviewProps {
  projectId: string
  revision?: string
  clipId?: string
}

export function entries(rows: Row[]) {
  return rows.flatMap((row) => {
    const issues = row.review?.issues || []
    const indices = issues.length ? issues.map((_, i) => i) : [-1]
    return indices.map((index) => ({
      key: row.id + '/' + index,
      row,
      index,
      issue: issues[index] || undefined,
    }))
  })
}
export type Entry = ReturnType<typeof entries>[number]

function preferred(list: Entry[], id?: string) {
  const matching = id ? list.filter((e) => e.row.id === id) : []
  const pool = matching.length ? matching : list
  return (
    pool.find((e) => e.issue?.gain_db) ||
    pool.find((e) => e.issue) ||
    pool.find((e) => e.row.state === 'checked') ||
    pool[0]
  )?.key
}

// Every scan and each short audition owns its own request. A late response
// must never replace a newer project's findings, authorize a save or play.
export function useRecordingReview(props: ReviewProps) {
  const rows = shallowRef<Row[]>([])
  const selected = ref<string>()
  const kept = ref(new Set<string>())
  const busy = ref<'scan' | 'identify' | 'apply' | 'undo' | ''>('')
  const list = computed(() => entries(rows.value))
  const open = computed(() => list.value.filter((e) => e.issue && !kept.value.has(e.key)))
  const current = computed(() => list.value.find((e) => e.key === selected.value))
  const position = ref(0)
  const scope = ref<Scope>('speaker')
  const selection = (entry: Entry) => ({ index: entry.index, example: position.value, scope: scope.value })
  const urls = shallowRef<string[]>([])
  const heard = ref(false)
  const error = ref('')
  const result = ref<{ take: string; rms?: number }>()
  let scan: AbortController | undefined
  let load: AbortController | undefined
  let audio: HTMLAudioElement | undefined
  let active = true

  function release() {
    load?.abort()
    audio?.pause()
    audio = undefined
    heard.value = false
    urls.value.forEach((url) => URL.revokeObjectURL(url))
    urls.value = []
    error.value = ''
  }

  function stop() {
    scan?.abort()
    scan = undefined
    busy.value = ''
    release()
  }

  function pause() {
    if (busy.value === 'scan') stop()
    else audio?.pause()
  }

  function select(entry: Entry) {
    selected.value = entry.key
    position.value = 0
    scope.value = 'speaker'
  }

  async function check(target?: Row) {
    stop()
    const control = (scan = new AbortController())
    session.pause()
    const wanted = target?.id || current.value?.row.id || props.clipId
    selected.value = undefined
    position.value = 0
    scope.value = 'speaker'
    if (target) {
      busy.value = 'identify'
      const checked = await inspect(target, control.signal, true)
      if (control.signal.aborted) return
      rows.value = rows.value.map((r) => (r.id === target.id ? checked : r))
      kept.value = new Set([...kept.value].filter((k) => !k.startsWith(target.id + '/')))
    } else {
      busy.value = 'scan'
      kept.value.clear()
      rows.value = session.rows(props.projectId)
      for (const row of rows.value) {
        if (row.state !== 'waiting') continue
        const checked = await inspect(row, control.signal)
        if (control.signal.aborted) return
        rows.value = rows.value.map((r) => (r.id === row.id ? checked : r))
      }
    }
    selected.value = preferred(list.value, wanted)
    busy.value = ''
  }

  async function preview() {
    release()
    const e = current.value
    if (!e?.issue || kept.value.has(e.key) || busy.value) return
    const control = (load = new AbortController())
    try {
      const blobs = await excerpts(e.row, selection(e), control.signal)
      if (!control.signal.aborted) urls.value = blobs.map((b) => URL.createObjectURL(b))
    } catch (err) {
      if (!control.signal.aborted) error.value = (err as Error).message
    }
  }

  function listening(el: HTMLAudioElement, corrected: boolean) {
    if (audio !== el) audio?.pause()
    session.pause()
    audio = el
    if (corrected) heard.value = true
  }

  async function commit(action: 'apply' | 'undo') {
    const e = current.value
    if (busy.value || !e || (action === 'apply' && !heard.value)) return
    release()
    const pid = props.projectId
    const pending = scan
    busy.value = action
    try {
      const saved = await choose(e.row, selection(e), action)
      if (active && pending === scan) result.value = { take: saved.take, rms: saved.measured?.rms_db }
      // Once the user saves, let the server finish even if this panel closes.
      // Only reload the timeline if the same project is still active.
      await session.reload(pid)
    } catch (err) {
      if (active && pending === scan) error.value = (err as Error).message
    } finally {
      if (pending === scan) busy.value = ''
    }
  }

  watch([() => props.projectId, () => props.revision], () => check(), { immediate: true })
  watch(
    () => props.clipId,
    (id) => {
      if (!busy.value) {
        selected.value = preferred(list.value, id)
        position.value = 0
        scope.value = 'speaker'
      }
    },
  )
  watch([current, position, scope, () => current.value && kept.value.has(current.value.key)], preview)
  onBeforeUnmount(() => {
    active = false
    stop()
  })
  return {
    rows,
    list,
    selected,
    current,
    position,
    scope,
    open,
    kept,
    busy,
    heard,
    urls,
    error,
    result,
    check,
    select,
    commit,
    stop,
    pause,
    listening,
  }
}
