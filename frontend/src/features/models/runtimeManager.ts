// Settings › Runtimes: the runtime libraries Studio manages (runtime/runtime_manager.py, /api/runtimes).
// Pure helpers here; the component only renders them, so the rules are tested without a browser.
import { ref } from 'vue'

export type Channel = 'bundled' | 'stable' | 'latest' | 'experimental' | 'plugin'
export type Localized = { en: string; zh: string }

export interface RuntimeModel {
  folder?: string
  label: string
  roles: string[]
  using: boolean
  pinned?: boolean
  compatible?: boolean | null
  /** A plugin runtime's model: it can be pinned to any installed build (its worker validates it first). */
  pinnable?: boolean
  /** Its weights are here, so its worker can load it to validate a version. */
  ready?: boolean
  /** The Reviewer listens to takes with this model. */
  listens?: boolean
  /** Versions where its listening was checked to work ('app': Studio's own process, through its audio adapter). */
  hears?: string[]
  /** It has Studio's audio adapter: wherever it runs, Studio's own version can listen for it (the bundled fallback). */
  bundled?: boolean
}
export interface Validation {
  ok: boolean
  at?: number
  inference?: string
  tools?: string
  model?: string
  error?: string
  incompatible?: string[]
  /** The Reviewer's audio check on this version: passed, unsupported (no audio input here) or failed. */
  listening?: 'passed' | 'unsupported' | 'failed' | 'bundled'
  /** A rollback to a plugin runtime's own tested environment. */
  default?: boolean
}
export interface RuntimeVersion {
  discovery?: { status: 'ready' | 'unavailable' | 'failed'; families: number; reason?: string }
  /** A plugin runtime's build: which variant lock, for which backend (mlx, cpu, cuda). */
  variant?: string | null
  backend?: string | null
  id: string
  label: string
  channel: Channel
  source: string
  active: boolean
  default: boolean
  version?: string | null
  commit?: string | null
  origin?: string
  title?: string
  installed?: number
  packages: [string, string][]
  validation?: Validation | null
  removable: boolean
  why?: string
  models: RuntimeModel[]
}
export interface Release {
  version: string
  uploaded: string
  installed: boolean
}
export interface Commit {
  commit: string
  date: string
  title: string
  installed: boolean
}
export interface Runtime {
  id: string
  name: string
  package: string
  repository: string
  uses: 'chat' | 'plugins'
  available: boolean
  manage: boolean
  reason?: Localized | null
  active: string | null
  default: string | null
  notice?: { version: string; fallback: string; error: string; at: number } | null
  updates: { checked: number; releases: Release[]; commits: Commit[] } | null
  stable: { id: string; label: string; lock: string; verified: string; installed: boolean }[]
  versions: RuntimeVersion[]
  actions: string[]
  /** The rollback target; `default` for a plugin runtime's own tested environment (nothing chosen). */
  previous?: { id: string; label: string; default?: boolean } | null
  /** The one action offered first (decided by the server; null for a view-only library). */
  recommended?: Recommended | null
}
export interface Recommended {
  action: 'install' | 'use' | 'update' | 'check'
  version?: string
  /** The target is installed already: the action only activates it (validated), it never installs again. */
  installed?: boolean
  label?: string
  from?: string
  upstream_newer?: number
}
export interface Job {
  state: 'idle' | 'running' | 'done' | 'error' | 'stopped'
  kind?: 'install' | 'activate' | 'rollback' | 'pin'
  runtime?: string
  channel?: string
  version?: string
  phase?: string
  log?: string[]
  error?: string
  /** 'listening': the switch would stop the Reviewer listening; folder and label name its model. */
  code?: 'listening'
  folder?: string
  label?: string
  /** The version the model listens on now: pinning it there keeps the Reviewer listening. */
  keep?: string
  result?: { version?: string; label?: string; validation?: Validation; pinned?: string }
}
export interface Program {
  worker?: boolean
  present?: boolean
  models?: string[]
  id: string
  name: string
  version: string
  installed: boolean
  paths: string[]
  bytes: number
}
export interface Listing {
  checks?: Record<string, { latest?: string; error?: string }>
  programs?: Program[]
  platform: string
  runtimes: Runtime[]
  unsupported: {
    folder: string
    label: string
    model_type?: string
    fits: { runtime: string; version: string }[]
  }[]
  /** The model the Reviewer listens with now, if any. */
  listener?: { folder: string; label: string } | null
  job: Job
}
export interface Offer {
  runtime: string
  version: string
  label: string
  installed: boolean
  active: boolean
  channel: string
}
export interface InstallRequest {
  runtime: string
  channel: 'stable' | 'latest' | 'experimental'
  version?: string
  commit?: string
  activate?: boolean
}

declare function api(url: '/api/runtimes'): Promise<Listing>
declare function api(url: '/api/runtimes/job'): Promise<Job>
declare function api(
  url:
    | '/api/runtimes/program'
    | '/api/runtimes/install'
    | '/api/runtimes/activate'
    | '/api/runtimes/rollback'
    | '/api/runtimes/cancel'
    | '/api/runtimes/retry',
  body: object,
): Promise<Job>
declare function api(
  url:
    | '/api/runtimes/check-all'
    | '/api/runtimes/uninstall'
    | '/api/runtimes/check'
    | '/api/runtimes/remove'
    | '/api/runtimes/probe',
  body: object,
): Promise<Listing>
/** Pinning to a version validates the model there first (a job); unpinning answers at once (the listing). */
declare function api(url: '/api/runtimes/pin', body: object): Promise<Job | Listing>
declare function api(url: `/api/runtimes/offers?repo=${string}`): Promise<Offer[]>

export const runtimeCommands = {
  list: () => api('/api/runtimes'),
  checkAll: () => api('/api/runtimes/check-all', {}),
  program: (p: Program) => api('/api/runtimes/program', { runtime: p.id, versions: [p.version] }),
  uninstall: (runtime: string, versions: string[]) => api('/api/runtimes/uninstall', { runtime, versions }),
  job: () => api('/api/runtimes/job'),
  install: (request: InstallRequest) => api('/api/runtimes/install', request),
  activate: (runtime: string, version: string) => api('/api/runtimes/activate', { runtime, version }),
  rollback: (runtime: string) => api('/api/runtimes/rollback', { runtime }),
  cancel: () => api('/api/runtimes/cancel', {}),
  retry: () => api('/api/runtimes/retry', {}),
  check: (runtime: string) => api('/api/runtimes/check', { runtime }),
  pin: (runtime: string, folder: string, version: string | null) =>
    api('/api/runtimes/pin', { runtime, folder, version }),
  remove: (runtime: string, version: string) => api('/api/runtimes/remove', { runtime, version }),
  probe: (runtime: string, version: string) => api('/api/runtimes/probe', { runtime, version }),
  offers: (repo: string) => api(`/api/runtimes/offers?repo=${encodeURIComponent(repo)}`),
}

export const COMMIT = /^[0-9a-f]{40}$/
/** A full commit id the user typed or pasted (spaces trimmed, case folded), or '' when it is not one. */
export function commitId(text: string) {
  const id = text.trim().toLowerCase()
  return COMMIT.test(id) ? id : ''
}

/** Whether the runtime offers an action here: the server lists only those that work. */
export const can = (runtime: Pick<Runtime, 'actions'>, action: string) => runtime.actions.includes(action)

/** Upstream releases not installed yet, newest first (the server already left out pre-releases and yanked ones). */
export function newReleases(runtime: Pick<Runtime, 'updates'>) {
  return (runtime.updates?.releases ?? []).filter((r) => !r.installed)
}

/** The version shown as running: the active one, else none. */
export const activeVersion = (runtime: Pick<Runtime, 'versions' | 'active'>) =>
  runtime.versions.find((v) => v.id === runtime.active)

/** Stable pins that are not installed yet. */
export const missingStable = (runtime: Pick<Runtime, 'stable'>) =>
  runtime.stable.filter((s) => !s.installed)

/** Whether a model may be pinned to, or unpinned onto, a version. The Reviewer's listening model moves only where it
 * was checked to listen, or (`pinning`) to a managed version, whose pin checks its listening first. The server
 * decides; this only hides buttons it would refuse. */
export function canMove(
  m: Pick<RuntimeModel, 'listens' | 'hears' | 'bundled'>,
  target: string | null | undefined,
  pinning = false,
) {
  if (!m.listens || m.bundled) return true
  if (!target) return false
  return (m.hears ?? []).includes(target) || (pinning && target !== 'app')
}

/** Models that use a version now, and models that were checked and fit it. */
export function modelGroups(version: Pick<RuntimeVersion, 'models'>) {
  return {
    using: version.models.filter((m) => m.using && (m.ready !== false || m.pinned)),
    fits: version.models.filter((m) => !m.using && m.ready !== false && (m.compatible || m.pinnable)),
  }
}

/** The text of a running or finished job, in the user's language, saying what that action did and no more: a switch
 * that ran no model says only the environment was checked. */
export function jobText(job: Job, words: Record<string, string>, name: (id: string) => string) {
  const runtime = job.runtime ? name(job.runtime) : ''
  const version = job.result?.label ?? job.result?.version ?? job.version ?? ''
  const fill = (text: string) => text.replace('{runtime}', runtime).replace('{version}', version)
  if (job.state === 'running')
    return fill(words['rtPhase_' + (job.phase ?? 'start')] ?? words.rtPhase_start)
  if (job.state === 'stopped') return fill(words.rtStopped)
  if (job.state === 'error' && job.code === 'listening')
    return words.rtKeepsListening.replaceAll('{model}', job.label ?? '')
  if (job.state !== 'done') return ''
  if (job.kind === 'pin') return fill(words.rtPinDone)
  const v = job.result?.validation
  if (!v) return fill(words.rtInstalled) // installed only: nothing was switched
  if (v.default) return fill(words.rtRolledBackDefault)
  const how =
    job.result?.version === 'app'
      ? words.rtSwitchedStudio
      : v.inference === 'passed'
        ? words.rtSwitchedTested.replace('{model}', v.model ?? '')
        : // a plugin runtime's worker: it loaded a model, or answered without one (never chat wording)
          v.inference === 'model loaded'
          ? words.rtSwitchedWorker.replace('{model}', v.model ?? '')
          : v.inference === 'worker checked'
            ? words.rtSwitchedWorkerChecked
            : words.rtSwitchedChecked
  return fill(job.kind === 'rollback' ? words.rtRolledBack : words.rtSwitched) + ' ' + how
}

/** A version string as comparable parts: release numbers, then dev (-2) < pre-release (-1) < final (0) < post (1).
 * Enough for PyPI's final releases against Studio's own (possibly a dev build); null when it is not a version. */
function versionKey(text: string) {
  const m = /^v?(\d+(?:\.\d+)*)(.*)$/.exec(text.trim())
  if (!m) return null
  const rest = m[2].replace(/\+.*$/, '').toLowerCase()
  const rank = rest === '' ? 0 : /^[.-]?post/.test(rest) ? 1 : /^[.-]?dev/.test(rest) ? -2 : -1
  return { parts: m[1].split('.').map(Number), rank }
}

/** -1, 0 or 1 as `a` is older than, the same as, or newer than `b`; 0 when either is not a version. */
export function compareVersions(a: string, b: string) {
  const x = versionKey(a)
  const y = versionKey(b)
  if (!x || !y) return 0
  for (let i = 0; i < Math.max(x.parts.length, y.parts.length); i++) {
    const d = (x.parts[i] ?? 0) - (y.parts[i] ?? 0)
    if (d) return Math.sign(d)
  }
  return Math.sign(x.rank - y.rank)
}

/** The version in use when an upstream release is older than it (Latest lists PyPI's releases, which can be behind
 * the development build Studio bundles), else ''. */
export function olderThanInUse(runtime: Pick<Runtime, 'versions' | 'active'>, release: string) {
  const using = activeVersion(runtime)?.version
  return using && compareVersions(release, using) < 0 ? using : ''
}

/** What an update check found, and where to see it. */
export function checkText(runtime: Pick<Runtime, 'updates' | 'name'>, words: Record<string, string>) {
  const releases = newReleases(runtime).length
  const commits = (runtime.updates?.commits ?? []).filter((c) => !c.installed).length
  if (!releases && !commits) return words.rtCheckNone.replace('{runtime}', runtime.name)
  return words.rtCheckFound
    .replace('{runtime}', runtime.name)
    .replace('{releases}', String(releases))
    .replace('{commits}', String(commits))
}

/** One line on how a version was validated. */
export function validationText(v: Validation | null | undefined, words: Record<string, string>) {
  if (!v) return words.rtNotValidated
  if (!v.ok) return words.rtValidationFailed.replace('{error}', v.error ?? '')
  if (v.inference === 'model loaded') return words.rtWorkerLoaded.replace('{model}', v.model ?? '')
  if (v.inference === 'worker checked') return words.rtWorkerChecked
  const parts = [
    v.inference === 'passed'
      ? words.rtInferenceOk.replace('{model}', v.model ?? '')
      : words.rtInferenceSkipped,
    v.tools === 'passed' ? words.rtToolsOk : v.tools === 'not applicable' ? words.rtToolsNa : '',
    v.listening === 'passed'
      ? words.rtListeningOk
      : v.listening === 'unsupported'
        ? words.rtListeningNo
        : v.listening === 'failed'
          ? words.rtListeningFailed
          : v.listening === 'bundled'
            ? words.rtListeningBundled
            : '',
  ]
  return parts.filter(Boolean).join(' · ')
}

export const CHANNEL_WORDS: Record<Channel, string> = {
  bundled: 'rtBundled',
  stable: 'rtStable',
  latest: 'rtLatest',
  experimental: 'rtExperimental',
  plugin: 'rtPlugin',
}

/** The primary button and the line under the library's name for its recommended action ('' hint: none). */
export function recommendation(
  runtime: Pick<Runtime, 'recommended' | 'updates'>,
  words: Record<string, string>,
  when: (seconds?: number) => string,
) {
  const rec = runtime.recommended
  if (!rec) return null
  if (rec.action === 'install')
    return { label: words.rtRecInstall.replace('{version}', rec.label ?? ''), hint: words.rtRecInstallHint }
  if (rec.action === 'use')
    return { label: words.rtRecUse.replace('{version}', rec.label ?? ''), hint: words.rtRecUseHint }
  if (rec.action === 'update')
    return {
      label: words.rtRecUpdate.replace('{version}', rec.label ?? ''),
      hint: words.rtRecUpdateHint.replace('{current}', rec.from ?? ''),
    }
  const hint = !runtime.updates
    ? ''
    : rec.upstream_newer
      ? words.rtUpstreamNewer.replace('{n}', String(rec.upstream_newer))
      : words.rtUpToDate.replace('{when}', when(runtime.updates.checked))
  return { label: words.rtCheck, hint }
}

export interface Candidate {
  id: string
  text: string
}
/** What can be installed from one channel, as one selector's options: Stable pins not installed, upstream releases not
 * installed (marked when older than the version in use), or recent commits. */
export function candidates(
  runtime: Pick<Runtime, 'stable' | 'updates' | 'versions' | 'active'>,
  channel: 'stable' | 'latest' | 'experimental',
  words: Record<string, string>,
  suggested?: string,
): Candidate[] {
  if (channel === 'stable') return missingStable(runtime).map((s) => ({ id: s.id, text: s.label }))
  if (channel === 'latest') {
    const releases = newReleases(runtime)
    // Model Library checks upstream independently of the last Settings refresh.
    if (
      suggested &&
      !runtime.updates?.releases.some((r) => r.version === suggested) &&
      !runtime.versions.some((v) => v.version === suggested || v.id === 'latest-' + suggested)
    ) {
      releases.unshift({ version: suggested, uploaded: '', installed: false })
    }
    return releases.map((r) => {
      const older = olderThanInUse(runtime, r.version)
      const note = older ? ' · ' + words.rtOlder.replace('{version}', older) : ''
      const date = r.uploaded ? ` (${r.uploaded.slice(0, 10)})` : ''
      return { id: r.version, text: r.version + date + note }
    })
  }
  return (runtime.updates?.commits ?? [])
    .filter((c) => !c.installed)
    .map((c) => ({
      id: c.commit,
      text: `${c.commit.slice(0, 12)} ${c.date.slice(0, 10)} ${c.title}`.trim(),
    }))
}

/** The install request for one selected candidate. */
export function installRequest(
  runtime: string,
  channel: 'stable' | 'latest' | 'experimental',
  id: string,
  activate: boolean,
): InstallRequest {
  return channel === 'experimental'
    ? { runtime, channel, commit: id, activate }
    : { runtime, channel, version: id, activate }
}

/** Set by Find a Model's runtime offer: Runtimes opens that library's Advanced area with the version chosen. */
export const runtimeFocus = ref<{
  runtime: string
  version: string
  label: string
  installed: boolean
} | null>(null)

/** How the recommended action runs: activate what is installed (validated first), else install and then activate. */
export function recommendedRequest(runtime: string, rec: Recommended) {
  if (!rec.version || rec.action === 'check') return null
  return rec.installed
    ? ({ kind: 'activate', runtime, version: rec.version } as const)
    : ({
        kind: 'install',
        request: { runtime, channel: 'stable', version: rec.version, activate: true } as InstallRequest,
      } as const)
}

/** The summary line under a library's name: the version in use, else whether anything is installed (said once). */
export function summaryState(
  runtime: Pick<Runtime, 'manage' | 'versions' | 'active'>,
  words: Record<string, string>,
) {
  const labels = [...new Set(runtime.versions.map((v) => v.label))] // Studio's and a plugin's can be the same version
  if (!runtime.manage)
    return labels.length
      ? words.rtInstalledHere.replace('{versions}', labels.join(', '))
      : words.rtNothingRuns
  if (activeVersion(runtime)) return ''
  const pinned = runtime.versions.filter((v) => v.models.some((m) => m.pinned))
  if (pinned.length) return words.rtPinnedOnly.replace('{versions}', pinned.map((v) => v.label).join(', '))
  return labels.length
    ? words.rtInstalledIdle.replace('{versions}', labels.join(', '))
    : words.rtNothingRuns
}
