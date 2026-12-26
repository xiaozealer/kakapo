import { ref } from 'vue'
import type { Hardware } from './catalog'
import { serverText, type Localized } from '../../api/shared'

export interface ExternalState {
  state: 'ready' | 'needs_runtime' | 'missing' | 'changed'
  problem?: Localized | null
  tested: boolean
  transcription?: boolean
}
export interface Snapshot {
  repo: string
  revision: string
  folder: string
  complete: boolean
}
export interface Inspection {
  token: string | null
  status: 'ready' | 'incomplete' | 'unsupported'
  problem: Localized | null
  missing: string[]
  folder: string
  revisions: { folder: string; revision: string; complete: boolean }[]
  name: string
  task: 'speech' | 'listening' | 'chat' | null
  family: string | null
  runtime_name: string | null
  runtime_ready: boolean
  languages: string[]
  needs_language: boolean
  bytes: number
  hardware: Hardware | null
  existing: string | null
}
interface JobResult {
  id?: string
  audio?: string
  text?: string
}
interface Job {
  state: 'running' | 'done' | 'failed' | 'stopped'
  error?: string
  result?: JobResult
  frac?: number
}
type Start = { job: string | null; id?: string }
declare function api(url: '/api/models/local/inspect', body: { folder: string }): Promise<Inspection>
declare function api(
  url: '/api/models/local/add',
  body: { token: string; name: string; language?: string },
): Promise<Start>
declare function api(
  url: `/api/models/local/${string}/${'test' | 'recheck' | 'locate'}`,
  body: { folder?: string },
): Promise<Start>
declare function api(url: `/api/plugins/jobs/${string}`): Promise<Job>
declare function api(url: `/api/plugins/jobs/${string}/cancel`, body: object): Promise<unknown>
declare function api(
  url: `/api/models/local/${string}/transcription`,
  body: { active: boolean },
): Promise<{ active: boolean }>
declare function plugCall(method: 'DELETE', url: string): Promise<unknown>
const base = (id: string) => `/api/models/local/${encodeURIComponent(id)}` as const
export const inspectFolder = (folder: string) => api('/api/models/local/inspect', { folder })
export const addExternal = (token: string, name: string, language?: string) =>
  api('/api/models/local/add', { token, name, language })
export const checkExternal = (id: string, action: 'test' | 'recheck' | 'locate', folder?: string) =>
  api(`${base(id)}/${action}`, { folder })
export const chooseTranscription = (id: string, active: boolean) =>
  api(`${base(id)}/transcription`, { active })
export const detach = (id: string) => plugCall('DELETE', base(id))

// Keep following the operation if the panel closes so the library still refreshes on completion.
export function useLocalJob() {
  const current = ref<`/api/plugins/jobs/${string}` | ''>('')
  const fraction = ref<number>()
  const error = ref('')
  function fail(reason: unknown) {
    error.value = serverText(reason instanceof Error ? reason.message : String(reason))
  }
  async function follow(start: Start): Promise<JobResult | undefined> {
    if (!start.job) return { id: start.id }
    const url = `/api/plugins/jobs/${encodeURIComponent(start.job)}` as const
    current.value = url
    fraction.value = undefined
    try {
      for (;;) {
        const job = await api(url)
        if (job.state === 'done') return { id: start.id, ...job.result }
        if (job.state === 'stopped') return
        if (job.state === 'failed') throw new Error(job.error || 'Model check failed.')
        fraction.value = job.frac
        await new Promise((resolve) => setTimeout(resolve, 500))
      }
    } finally {
      current.value = ''
    }
  }
  async function cancel() {
    if (!current.value) return
    try {
      await api(`${current.value}/cancel`, {})
    } catch (reason) {
      fail(reason)
    }
  }
  return { current, fraction, error, fail, follow, cancel }
}
