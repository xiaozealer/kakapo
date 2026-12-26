import { localImportRequest } from './reveal'
import type { ExternalState, Snapshot } from './localModels'
import { local, serverText, tr, type Localized } from '../../api/shared'
import { downloadRequest, runtimeName } from './runtimes'
import { progressParts, type SetupProgress } from './setupProgress'
export interface Plugin {
  version?: string
  task?: string
  short?: string | null
  external?: ExternalState
  id: string
  name: string
  source: string
  in_use?: boolean
  runtime?: string | null
  default?: boolean
  about?: Localized
  speech?: string | null
  chat?: { in_use?: boolean; folder?: string }
  licence?: {
    weights?: string
    url?: string
    verified?: boolean
    commercial_use?: string
    has_text?: boolean
  }
  stems?: string[]
  operations?: string[]
  named_only?: string[] // its operations used only when named ([[op]] auto = false)
  runs_with?: string | null // the runtime plugin that runs it here, when not its own worker
  tasks?: unknown[]
  state?: {
    runs_here?: boolean
    installed?: boolean
    ready?: boolean
    remote?: { set_up: boolean }
    local_server?: { set_up: boolean; host: string }
    weights?: { present: boolean }[]
    environment?: { ready?: boolean; makes?: boolean }
    download_mb?: number
    next?: Localized
  }
  variant?: {
    backend?: string
    download_mb: number
    memory_gb: number
    measured?: boolean
    experimental?: boolean // still being tested on this system
  }
}
// How a model's memory compares with what this computer has for models. Always an estimate for this computer.
export interface Hardware {
  fit: 'fits' | 'tight' | 'too_large' | null
  fit_label: { en: string; zh: string }
  memory_gb: number | null
  room_gb: number | null
  measured: boolean
}
interface Result {
  hardware?: Hardware | null
  plugin: string
  repo: string
  name: string
  url: string
  owner: string
  licence: string
  downloads: number
  gated: boolean
  runs: boolean
  added: boolean
  formats?: string[]
  capabilities?: { tasks: { state: string }[] }
  why?: Localized
  notes?: Localized[]
  family?: string
  can_inspect_local?: boolean
}
declare const INFO: {
  speech: string
  voices: { name: string }[]
  facts?: { presets?: { id: string; label: string }[] }
} | null
declare function voiceName(name: string): string
interface LocalChoice {
  current: string
  follows?: boolean
  options: {
    id: string
    label: string
    audio?: boolean
    loaded?: boolean
    weight_bytes?: number | null
    runtime?: string
    needs_setup?: boolean
  }[]
}
export type Role = 'assistant' | 'llm' | 'reviewer'
export interface Models {
  llm: LocalChoice
  reviewer: LocalChoice
  assistant: {
    follows: boolean
    current: string
    options: { id: string; label: string; kind: 'folder' | 'plugin' | 'endpoint'; needs_setup?: boolean }[]
  }
  translation?: { local: boolean } // the Director's local model may draft translations (opt-in)
}
// Work that waits for a set-up: whether it still makes sense, and how it goes on.
export interface Resume {
  still: () => boolean
  run: () => void
}
export interface Narrator {
  plugin: string
  speech: string
  name: string
  about: Localized
  way: 'download' | 'server'
  ready: boolean
  setting_up: boolean
  download_mb: number
  memory_gb: number | null
  measured: boolean
  fit: Hardware['fit']
  fit_label: Hardware['fit_label']
  makes_voices: boolean
  experimental?: boolean
  licence: { name: string; url: string | null; commercial_use: string; note: string | null }
}
export interface Narrators {
  memory: { where: 'mac' | 'gpu' | 'cpu'; name: string; total_gb: number; room_gb: number }
  current: string
  options: Narrator[]
}
export interface RegistryEntry {
  id: string
  name: string
  description: string
  repository: string
  version: string
  kind: 'workflow' | 'worker'
  operations: string[]
  backends: string[]
  code_licence: string
  sha256: string
}
declare function api(url: '/api/plugins/marketplace', body: object): Promise<{ plugins: RegistryEntry[] }>
declare function api(url: '/api/narrators'): Promise<Narrators>
declare function loadPlugins(): Promise<void>
declare function refreshPluginConsumers(): Promise<void>
declare function loadSetup(): Promise<void>
declare function refreshSpeech(): Promise<void>
declare function loadModels(): Promise<void>
export function modelSize(bytes: number) {
  return bytes >= 1e9 ? (bytes / 1e9).toFixed(2) + ' GB' : Math.ceil(bytes / 1e6) + ' MB'
}
export interface ChatSnapshot {
  repo: string
  revision: string
  licence: string
  size: number
  installed: boolean
  folder?: string
  chat: boolean
  runtime: string
  runtimes?: string[]
  hardware?: Hardware | null
}
export interface Transfer {
  size?: number
  downloaded?: number
  state: 'idle' | 'running' | 'done' | 'stopped' | 'error'
  repo?: string
  folder?: string
  error?: string
  phase?: string // "setup" while the chosen runtime is being set up, "validate" while its files are checked
  progress?: SetupProgress
  runtime?: string // that runtime's ID
}
declare function api(url: '/api/models/test', body: { path: string }): Promise<{ tools: boolean }>
declare function api(
  url: '/api/models' | '/api/model',
  body?: Partial<Record<'assistant' | 'llm' | 'reviewer' | 'speech', string>> & {
    local_translation?: boolean
  },
): Promise<Models>
declare function api(url: `/api/chat-hub/search?q=${string}`): Promise<string[]>
export interface LocalModels {
  snapshots?: Snapshot[]
  problem?: string | null
  offline: boolean
  audio: { id: string; name: string; repo: string; paths: string[] }[]
  chat: { repo: string; folder: string; runtime: string }[]
}
declare function api(url: '/api/models/local'): Promise<LocalModels>
declare function api(
  url: `/api/plugins/${string}/local-server`,
  body: { port: number | null },
): Promise<void>
declare function api(url: '/api/chat-hub/local', body: { folder: string }): Promise<{ folder: string }>
declare function api(url: `/api/chat-hub/inspect?repo=${string}`): Promise<ChatSnapshot>
declare function api(
  url: '/api/chat-hub/status' | '/api/chat-hub/download' | '/api/chat-hub/stop' | '/api/chat-hub/setup',
  body?: object,
): Promise<Transfer>
declare function api(
  url: string,
  body: { plugin: string; text: string; voice: string },
): Promise<{ url: string }>
declare function renderPlugins(): void
declare function pollProgress(): Promise<void>
declare const PLUG: {
  data: null | {
    plugins: Plugin[]
    findable?: string[]
    problems?: { id: string; problem: string; folder: string }[]
  }
  jobs: Record<
    string,
    {
      state: string
      stage?: string
      frac?: number
      progress?: SetupProgress
      error?: string
      reconnecting?: boolean
    }
  >
  err?: string
  disk?: { environments?: unknown[]; exact: boolean; on_disk: number; shown: number }
}
declare const SETUP: {
  data?: {
    backend: string
    gpus?: { vram_gb: number }[]
    llm?: { path?: string; problem?: string; assistant?: string }
  }
}
declare function plugCall(method: 'GET', url: string, signal?: AbortSignal): Promise<Hardware>
declare const HUB: {
  search?: number
  hardware?: Record<string, Hardware> | null
  compatible: boolean
  session: number
  chooseTask: boolean
  task: string
  matches: string[] | null
  rows: Result[]
  busy: boolean
}
declare function GROUPS(): Record<string, string>
declare function stemName(stem: string): string
declare function OP_WORDS(): Record<string, string>
declare function plugListed(p: Plugin): boolean
declare function plugOrder(a: Plugin, b: Plugin): number
declare function plugGroup(p: Plugin): string
declare function plugBusy(): boolean
declare function plugAdds(tasks?: unknown[]): string
declare function plugDiskLine(p: Plugin): string
declare function plugAddOpen(): void
declare function plugAddFromListing(id: string, sha256: string): void
declare function plugGo(id: string): void
declare function plugSetup(id: string, folder: string): Promise<void>
declare function plugStop(id: string): void
declare function plugLicence(id: string): void
declare function plugRemove(id: string): void
declare function findModel(task: string, resume?: undefined, draft?: string, submit?: boolean): void
declare function chooseNarrator(resume?: Resume): void
declare function setupNarrator(id: string, resume?: Resume): Promise<void>
declare function openSetup(task: null, section: 'library', plugin?: string): Promise<void>
declare function findModel(
  task: string,
  resume: Resume | undefined,
  draft: undefined,
  submit: false,
  compatible: true,
): void
declare function hubTask(task: string): void
declare function hubAdd(index: number): void
declare function gb(mb: number): string
declare function cap(s: string): string
declare function tj(s: string[]): string

export const commands = {
  marketplace: () => api('/api/plugins/marketplace', {}),
  addPlugin: () => plugAddOpen(),
  async refreshInstalled() {
    await loadPlugins()
    await refreshPluginConsumers()
  },
  reviewPlugin: (id: string, sha256: string) => plugAddFromListing(id, sha256),
  hubFit: (task: string, repo: string, signal: AbortSignal) =>
    plugCall(
      'GET',
      `/api/hub/fit?task=${encodeURIComponent(task)}&repo=${encodeURIComponent(repo)}`,
      signal,
    ),
  narrators: () => api('/api/narrators'),
  chooseNarrator: () => chooseNarrator(),
  setupNarrator: (id: string, resume?: Resume) => setupNarrator(id, resume),
  async showLocalFiles(repo = '') {
    await openSetup(null, 'library')
    localImportRequest.value = { repo }
  },
  showPlugin: (id: string) => openSetup(null, 'library', id),
  moreNarrators: (resume?: Resume) => findModel('speech', resume, undefined, false, true),
  localModels: () => api('/api/models/local'),
  // Checks that the server answers, then saves its port. The caller refreshes the lists.
  localServer: (id: string, port: number | null) =>
    api(`/api/plugins/${encodeURIComponent(id)}/local-server`, { port }),
  localChat: (folder: string) => api('/api/chat-hub/local', { folder }),
  localAudio: (id: string, folder: string) => plugSetup(id, folder),
  setup: (id: string) => plugGo(id),
  stop: (id: string) => plugStop(id),
  licence: (id: string) => plugLicence(id),
  remove: (id: string) => plugRemove(id),
  models: () => api('/api/models'),
  testModel: (path: string) => api('/api/models/test', { path }),
  // Speech and Model library read different snapshots of plugin availability.
  async afterUninstall(speech: boolean) {
    if (speech) await refreshSpeech()
    await loadSetup()
    await Promise.all([loadModels(), loadPlugins()])
  },
  refreshPluginModels: () => Promise.all([loadModels(), loadPlugins()]),
  chatSearch: (q: string) => api(`/api/chat-hub/search?q=${encodeURIComponent(q)}`),
  chatInspect: (repo: string) => api(`/api/chat-hub/inspect?repo=${encodeURIComponent(repo)}`),
  chatStart: (model: ChatSnapshot, runtime?: string) =>
    api('/api/chat-hub/download', downloadRequest(model, runtime)),
  chatStatus: () => api('/api/chat-hub/status'),
  chatSetup: (runtime: string) => api('/api/chat-hub/setup', { runtime }),
  chatStop: () => api('/api/chat-hub/stop', {}),
  localTranslation: (on: boolean) => api('/api/model', { local_translation: on }),
  async chooseRole(role: 'assistant' | 'llm' | 'reviewer', value: string) {
    const saved = await api('/api/model', { [role]: value })
    await Promise.all([loadSetup(), loadModels()])
    await loadPlugins()
    return saved
  },
  // Throws when the switch is refused, so the row can keep the reason on screen.
  async narrate(speech: string) {
    await api('/api/model', { speech })
    await refreshSpeech()
    void loadModels()
    renderPlugins()
  },
  preview: (plugin: string, text: string, voice: string) =>
    api('/api/model/preview', { plugin, text, voice }).finally(() => {
      void pollProgress()
    }),
  task: (task: string) => hubTask(task),
  find: (task: string) => findModel(task),
  searchAudio: (task: string, query: string) => findModel(task, undefined, query, true),
  add: (index: number) => hubAdd(index),
}
function previewVoices() {
  const presets = INFO?.facts?.presets
  if (presets?.length) return presets.map(({ id, label }) => ({ name: id, label }))
  return INFO?.voices.map(({ name }) => ({ name, label: voiceName(name) })) ?? []
}
// Model providers own weights or expose a model through a runtime or service.
// Effect-only workers and declarative workflows have no model to manage.
function modelProvider(p: Plugin) {
  if (p.task === 'book_workflow') return false
  return !!(
    p.external ||
    p.runtime ||
    p.runs_with ||
    p.short ||
    p.speech ||
    p.chat ||
    p.task === 'llm' ||
    p.state?.local_server ||
    p.state?.remote ||
    p.variant?.download_mb ||
    p.state?.weights?.length
  )
}
function row(p: Plugin) {
  const job = PLUG.jobs[p.id],
    provider = modelProvider(p),
    st = p.state ?? {},
    v = p.variant,
    lic = p.licence ?? {}
  const { model, added, installed, running, progress, measured, action, removable, fetches, showNext } =
    modelStatus(p, job, INFO?.speech)
  // Without a card, or with a CPU build, a model takes the computer's own memory.
  const card = v?.backend === 'cpu' ? undefined : SETUP.data?.gpus?.[0]
  const cuda = SETUP.data?.backend === 'cuda' && !!card
  const restricted = cuda && !!v && v.memory_gb > card.vram_gb
  const labels: Record<string, string> = {
    yes: tr('commercial use allowed'),
    conditional: tr('commercial use under conditions'),
    no: tr('non-commercial use only'),
  }
  const licence = model
    ? serverText(lic.weights || tr('no licence stated'))
    : [
        lic.weights || tr('no licence stated'),
        labels[lic.commercial_use || ''],
        lic.verified ? '' : tr('unverified'),
      ]
        .filter(Boolean)
        .join(' · ')
  const words = OP_WORDS()
  let details = cap(tj((p.operations || []).map((o) => words[o.split('/')[0]] || o)))
  if (model && v && v.download_mb > 0) {
    const mem = tr(v.measured ? '{gb} GB of GPU memory (VRAM)' : 'about {gb} GB of GPU memory (VRAM)', {
      gb: v.memory_gb,
    })
    details = cuda
      ? [
          tr('{size} download', { size: gb(v.download_mb) }),
          restricted ? tr("{mem}: more than this GPU's {vram} GB", { mem, vram: card.vram_gb }) : mem,
        ].join(' · ')
      : tr('{size} download · about {gb} GB memory', { size: gb(v.download_mb), gb: v.memory_gb })
  }
  let note = ''
  if (running && job?.reconnecting) note = tr('Reconnecting to download progress…')
  else if (running)
    note = [cap(serverText(job?.stage || '')) + '…', ...progressParts(measured, tr)].join(' · ')
  else if (job?.state === 'failed') note = serverText(job.error || '')
  else if (job?.state === 'stopped')
    note = tr(
      fetches
        ? 'Stopped. Download again to go on from where it stopped.'
        : 'Stopped. Set it up again to go on.',
    )
  else if (showNext) note = local(st.next)
  return {
    id: p.id,
    name: p.name || p.id,
    source: p.source,
    version: p.version,
    workflow: p.task === 'book_workflow',
    provider,
    inLibrary: provider && plugListed(p),
    ready: !!st.ready,
    speech: p.speech,
    folder: p.chat?.folder,
    stems: (p.stems ?? []).map((s) => stemName(s)),
    operations: p.operations ?? [],
    namedOnly: p.named_only ?? [],
    // a runtime plugin's id, publisher first: kakapo.mlx-audio runs as mlx-audio
    runtime: p.runs_with ? runtimeName(p.runs_with.slice(p.runs_with.indexOf('.') + 1)) : '',
    voices: action === 'current' && p.speech ? previewVoices() : [],
    task: plugGroup(p),
    primary: p.default,
    experimental: !!v?.experimental,
    about: local(p.about),
    added,
    model,
    details,
    restricted,
    licence,
    hasText: (!model || added) && lic.has_text,
    url: lic.url,
    adds: p.tasks?.length ? plugAdds(p.tasks) : '',
    disk: st.ready ? plugDiskLine(p) : '',
    running,
    installed,
    runsHere: !!st.runs_here,
    server: st.local_server,
    external: p.external,
    failed: job?.state === 'failed',
    note,
    progress,
    action,
    removable,
    fetches,
  }
}
export type ModelRow = ReturnType<typeof row>
export function catalog() {
  const data = PLUG.data,
    all = data?.plugins ?? [],
    visible = all.filter(plugListed).sort(plugOrder).map(row),
    plugins = visible.filter((p) => p.provider)
  // The Plugins page also shows services awaiting configuration, below the local choices.
  const remote = all.filter((p) => !plugListed(p)).sort(plugOrder).map(row)
  const groups = Object.entries(GROUPS())
    .map(([task, label]) => {
      const rows = plugins.filter((r) => r.task === task)
      const chat = SETUP.data?.llm,
        name = chat?.path?.split('/').pop(),
        // A second model can hold the assistant's conversation while this one keeps its other steps.
        helper = chat?.assistant,
        using = rows.some((r) => r.action === 'current') ? '' : tr('In use: {name}', { name: name ?? '' }),
        talks = helper ? tr('AI Kakapo: {name}', { name: helper }) : ''
      const info =
        task !== 'llm' || !name
          ? ''
          : chat?.problem
            ? serverText(chat.problem)
            : [using, talks].filter(Boolean).join(' · ')
      return { task, label, rows, info, problem: !!chat?.problem, more: data?.findable?.includes(task) }
    })
    .filter((g) => g.rows.length)
  const d = PLUG.disk
  const disk = d?.environments?.length
    ? tr('All model environments use {size} on disk.', {
        size: gb((d.exact ? d.on_disk : d.shown) / 1e6),
      })
    : ''
  return {
    groups,
    available: !!data,
    plugins: [...visible, ...remote].filter((p) => p.source !== 'external'),
    audioTasks: (data?.findable ?? [])
      .filter((id) => id !== 'llm')
      .map((id) => ({ id, label: GROUPS()[id] ?? id })),
    busy: plugBusy(),
    disk,
    err: PLUG.err,
    problems: data?.problems || [],
  }
}
export function hub() {
  const groups = GROUPS()
  const plugins = (PLUG.data?.plugins ?? []).filter(
    (p) => modelProvider(p) && plugListed(p) && plugGroup(p) === HUB.task,
  )
  const byId = new Map(plugins.map((p) => [p.id, p]))
  const results = new Set(HUB.rows.map((r) => r.plugin))
  return {
    task: HUB.task,
    session: HUB.session,
    search: HUB.search ?? 0,
    hardware: HUB.hardware ?? null, // by plugin id, null until a search has answered
    compatible: HUB.compatible, // the search starts with compatible builds only
    tasks: HUB.chooseTask ? (PLUG.data?.findable ?? []).map((id) => ({ id, label: groups[id] ?? id })) : [],
    rows: plugins
      .filter((p) => !results.has(p.id) && (!HUB.matches || HUB.matches.includes(p.id)))
      .sort(plugOrder)
      .map(row),
    busy: plugBusy(),
    adding: HUB.busy,
    results: HUB.rows.map((x, index) => {
      const d = x.downloads,
        n = d >= 1e6 ? (d / 1e6).toFixed(1) + 'M' : d >= 1e3 ? Math.round(d / 1e3) + 'k' : String(d)
      const p = byId.get(x.plugin)
      return {
        ...x,
        index,
        localRow: p ? row(p) : null,
        compatibility: x.capabilities?.tasks?.[0]?.state,
        meta: [
          x.owner,
          d > 0 ? tr('{n} downloads', { n }) : '',
          x.licence || tr('no licence stated'),
          x.formats?.join(', '),
          x.runs && x.family ? tr('runs as {family}', { family: x.family }) : '',
        ]
          .filter(Boolean)
          .join(' · '),
        reason: local(x.why),
        hints: x.notes?.map(local),
      }
    }),
  }
}
