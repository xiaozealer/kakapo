import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import { serverText } from '../../api/shared'
import type { Context } from './protocol'
import { dirty } from './scope'
import type { VoiceReferenceResult } from './voiceReference'

const endpoint = '/api/assistant/attachments'
const limit = 64
export const accept =
  '.wav,.flac,.aif,.aiff,.caf,.mp3,.aac,.m4a,.m4b,.ogg,.oga,.opus,.mov,.mp4,.mkv,.webm,.txt,.md,.srt,.vtt'
export type Translate = (en: string, zh: string) => string
export interface Attachment {
  id: string
  name: string
  kind: string
  duration_s?: number
}
interface Slot {
  number: number
  name: string
  ready?: Attachment
  error?: string
}

export async function listVoices(signal: AbortSignal) {
  const response = await fetch(endpoint + '/voices', { cache: 'no-store', signal })
  if (!response.ok) throw new Error()
  const { voices } = await response.json()
  if (!Array.isArray(voices) || !voices.every((v) => typeof v === 'string')) throw new Error()
  return voices as string[]
}

export function useAttachments(ui: Translate) {
  const items = ref<Slot[]>([])
  const error = ref('')
  const dragging = ref(false)
  const blocked = computed(() => items.value.some((x) => !x.ready) || !!error.value)
  let serial = 0
  let queue = Promise.resolve()

  function snapshot() {
    return items.value.flatMap((x) => (x.ready ? [x.ready] : []))
  }
  function matches(sent: Attachment[] = []) {
    return sent.length === items.value.length && sent.every((a, i) => items.value[i].ready?.id === a.id)
  }

  // Release only the transient copy. Studio also expires abandoned IDs.
  function release(id: string) {
    void fetch(endpoint + '/' + encodeURIComponent(id), { method: 'DELETE', keepalive: true }).catch(
      () => {},
    )
  }
  function remove(item: Slot) {
    const idx = items.value.indexOf(item)
    if (idx < 0) return
    items.value.splice(idx, 1)
    if (item.ready) release(item.ready.id)
  }
  function clear() {
    items.value.slice().forEach(remove)
    error.value = ''
  }
  onBeforeUnmount(clear)

  function enoughSpace(count: number) {
    if (items.value.length + count > limit) {
      error.value = ui(
        `Attach up to ${limit} references at a time. Nothing from this batch was added.`,
        `最多可附加 ${limit} 份参考资料。本次选择未添加。`,
      )
      return false
    }
    error.value = ''
    return true
  }

  // Reserve the displayed order before any I/O. Decode large inputs one at a
  // time. A removed or cleared upload must never reappear in a later chat.
  function add(name: string, path: string, body: FormData | object) {
    const slot = reactive<Slot>({ name, number: ++serial })
    items.value.push(slot)
    queue = queue.then(async () => {
      if (!items.value.includes(slot)) return
      try {
        const response = await fetch(endpoint + path, {
          method: 'POST',
          cache: 'no-store',
          ...(body instanceof FormData
            ? { body }
            : { body: JSON.stringify(body), headers: { 'Content-Type': 'application/json' } }),
        })
        const result = await response.json().catch(() => null)
        if (!response.ok && typeof result?.detail === 'string') {
          slot.error = serverText(result.detail)
          return
        }
        if (!response.ok || !result?.id || !result?.name) throw new Error()
        if (items.value.includes(slot)) slot.ready = result
        else release(result.id)
      } catch {
        slot.error = ui('Could not attach. Remove it and try again.', '无法添加，请移除后重试。')
      }
    })
  }
  function files(list: FileList | null) {
    if (!list?.length || !enoughSpace(list.length)) return
    for (const file of Array.from(list)) {
      const body = new FormData()
      body.append('file', file)
      add(file.name, '', body)
    }
  }
  function pin(context: Context, label: string) {
    if (!enoughSpace(1)) return
    const { project, clip, rangeStart, rangeEnd, book, chapter, line, voice } = context
    if (voice) return add(voice, '/reference', { voice })
    if (dirty()) {
      error.value = ui(
        'Save the current edit before attaching this selection.',
        '请先保存当前编辑，再添加选区。',
      )
      return
    }
    if (project && clip) add(label, '/reference', { project, clip, rangeStart, rangeEnd })
    else if (book && chapter && line) add(label, '/reference', { book, chapter, line })
  }
  // The voice reference picker's trimmed selection: Studio checks its source
  // again and pins the artifact the picker made.
  function select(result: VoiceReferenceResult, project: string | null) {
    if (!enoughSpace(1)) return
    const name = result.name.trim().slice(0, 200) || ui('Voice reference', '声音参考')
    const { key, source, start_s, end_s } = result
    add(name, '/selection', {
      key,
      name,
      source,
      start_s,
      end_s,
      ...(result.text ? { transcript: result.text } : {}),
      ...(project ? { project } : {}),
    })
  }
  function drag(event: DragEvent, busy: boolean) {
    const data = event.dataTransfer
    if (!data?.types.includes('Files')) return
    event.preventDefault()
    event.stopPropagation()
    data.dropEffect = busy ? 'none' : 'copy'
    dragging.value = !busy && event.type !== 'drop'
    if (!busy && event.type === 'drop') files(data.files)
  }
  function leave(event: DragEvent) {
    if (
      !(event.relatedTarget instanceof Node) ||
      !(event.currentTarget as Element).contains(event.relatedTarget)
    )
      dragging.value = false
  }

  return reactive({
    items,
    blocked,
    error,
    dragging,
    drag,
    leave,
    files,
    pin,
    select,
    remove,
    clear,
    snapshot,
    matches,
  })
}
